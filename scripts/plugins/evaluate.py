"""Static evaluation of a plugin's files, before the owner approves it.

Nothing from the plugin is imported or executed: Python files are parsed with
`ast` and walked. The report (`<home>/plugins/_eval/<id>.json`):

    {id, version, risk, findings[], declared, detected, files, sha256, ts}

- `findings`: {file, line, kind, severity, detail}. `high` is a way around
  `ctx` (sockets, HTTP libraries, subprocess, os.system, ctypes, eval/exec,
  dynamic imports, native binaries, compiled bytecode, unparseable code);
  `medium` is direct file access with `open()`, a broad permission, or a ctx
  call the manifest does not declare;
- `declared`: the manifest's permissions;
- `detected`: what the code was seen to use, as permission-like names, with
  `via` = "ctx" (gated) or "direct" (bypasses the gate);
- `files`: [{path, size, sha256}], `sha256`: the hash of the whole tree, which
  the loader re-checks before running the code;
- `risk`: high | medium | low, the worst finding.
"""

from __future__ import annotations

import ast
import hashlib
import urllib.parse
from pathlib import Path

from . import registry
from .manifest import is_declared, parse_perm

HIGH, MEDIUM, LOW = "high", "medium", "low"
MAX_FINDINGS = 300

# module (or prefix) -> (capability, detail)
DIRECT_MODULES = {
    "socket": ("net", "raw sockets"),
    "ssl": ("net", "TLS sockets"),
    "urllib": ("net", "urllib"),
    "http": ("net", "http.client / http.server"),
    "requests": ("net", "requests"),
    "httpx": ("net", "httpx"),
    "aiohttp": ("net", "aiohttp"),
    "ftplib": ("net", "ftplib"),
    "smtplib": ("net", "smtplib"),
    "telnetlib": ("net", "telnetlib"),
    "asyncio": ("net", "asyncio (sockets, subprocesses)"),
    "subprocess": ("subprocess", "subprocess"),
    "multiprocessing": ("subprocess", "multiprocessing"),
    "pty": ("subprocess", "pty"),
    "ctypes": ("native", "ctypes (native code)"),
    "cffi": ("native", "cffi (native code)"),
    "importlib": ("dynamic", "importlib (dynamic imports)"),
    "pickle": ("dynamic", "pickle (code on load)"),
    "marshal": ("dynamic", "marshal (code objects)"),
    "shutil": ("fs", "shutil (file operations)"),
    "sqlite3": ("fs", "sqlite3 (direct database access)"),
}
OS_CALLS = {"system", "popen", "execv", "execve", "execl", "execle", "execlp", "execlpe",
            "execvp", "execvpe", "spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv",
            "spawnve", "spawnvp", "spawnvpe", "fork", "forkpty", "posix_spawn",
            "posix_spawnp", "startfile", "kill", "remove", "unlink", "rmdir", "removedirs",
            "rename", "replace", "chmod", "chown"}
DYNAMIC_BUILTINS = {"eval", "exec", "compile", "__import__"}
NATIVE_SUFFIXES = {".so", ".pyd", ".dll", ".dylib", ".exe", ".bin"}
BYTECODE_SUFFIXES = {".pyc", ".pyo"}
BROAD = {"net", "subprocess", "fs.write", "fs.read", "token.read", "message.send"}
# ctx call -> permission it needs (scope from the first literal argument)
CTX_CALLS = {("net", "get"): "net", ("net", "post"): "net",
             ("fs", "read"): "fs.read", ("fs", "write"): "fs.write",
             ("messages", "send"): "message.send", ("nodes", "add"): "node.write",
             ("tasks", "add"): "task.write", ("tasks", "list"): "task.write",
             ("tasks", "complete"): "task.write"}
CTX_TOP = {"run": "subprocess", "token": "token.read"}


# ------------------------------------------------------------------ hashing
def _file_sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def files_of(root: Path) -> list[dict]:
    """Every regular file under root (symlinks are listed, never followed)."""
    root = Path(root)
    out = []
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if "__pycache__" in p.parts:
            continue
        if p.is_symlink():
            out.append({"path": rel, "size": 0, "sha256": "", "symlink": True})
        elif p.is_file():
            out.append({"path": rel, "size": p.stat().st_size, "sha256": _file_sha(p)})
    return out


def tree_sha256(root: Path, files: list[dict] | None = None) -> str:
    h = hashlib.sha256()
    for f in files if files is not None else files_of(root):
        h.update(f"{f['path']}\0{f['sha256']}\0{int(bool(f.get('symlink')))}\n".encode("utf-8"))
    return h.hexdigest()


# ------------------------------------------------------------------ AST walk
def _literal(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr) and node.values and isinstance(node.values[0], ast.Constant):
        return str(node.values[0].value)   # an f-string's literal head: enough for a host
    return None


def _scope_of(perm: str, arg: ast.AST | None) -> str | None:
    lit = _literal(arg)
    if lit is None:
        return None
    if perm == "net":
        host = urllib.parse.urlsplit(lit).hostname
        return host.lower() if host else None
    return lit


def _chain(node: ast.AST) -> list[str]:
    """`ctx.net.get` -> ["ctx", "net", "get"]; [] for anything not a plain chain."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return parts[::-1]
    return []


class _Walker(ast.NodeVisitor):
    def __init__(self, rel: str):
        self.rel = rel
        self.findings: list[dict] = []
        self.detected: list[dict] = []
        self.os_names: set[str] = {"os"}

    def add(self, node, kind, severity, detail):
        self.findings.append({"file": self.rel, "line": getattr(node, "lineno", 0),
                              "kind": kind, "severity": severity, "detail": detail})

    def seen(self, perm, scope, via, node):
        self.detected.append({"perm": perm, "scope": scope, "via": via,
                              "file": self.rel, "line": getattr(node, "lineno", 0)})

    def _module(self, node, name: str):
        top = name.split(".")[0]
        if top in DIRECT_MODULES:
            cap, detail = DIRECT_MODULES[top]
            sev = MEDIUM if cap == "fs" else HIGH
            self.add(node, f"import:{top}", sev, f"imports {name} — {detail}, outside ctx")
            self.seen(cap, None, "direct", node)

    def visit_Import(self, node):
        for a in node.names:
            self._module(node, a.name)
            if a.name == "os":
                self.os_names.add(a.asname or "os")
        self.generic_visit(node)

    def visit_ImportFrom(self, node):
        if node.level == 0 and node.module:
            self._module(node, node.module)
            if node.module == "os":
                for a in node.names:
                    if a.name in OS_CALLS:
                        self.add(node, f"os.{a.name}", HIGH if a.name in _PROC else MEDIUM,
                                 f"imports os.{a.name}, outside ctx")
        self.generic_visit(node)

    def visit_Call(self, node):
        f = node.func
        chain = _chain(f)
        if isinstance(f, ast.Name):
            if f.id in DYNAMIC_BUILTINS:
                self.add(node, f"builtin:{f.id}", HIGH, f"{f.id}() runs code the report cannot see")
                self.seen("dynamic", None, "direct", node)
            elif f.id == "open":
                self.add(node, "builtin:open", MEDIUM, "open() reads/writes files outside ctx.fs")
                self.seen("fs", _literal(node.args[0] if node.args else None), "direct", node)
            elif f.id in ("getattr", "setattr") and len(node.args) > 1 and _literal(node.args[1]) is None:
                self.add(node, f"builtin:{f.id}", LOW, f"{f.id}() with a computed name")
        if len(chain) == 2 and chain[0] in self.os_names and chain[1] in OS_CALLS:
            sev = HIGH if chain[1] in _PROC else MEDIUM
            self.add(node, f"os.{chain[1]}", sev, f"os.{chain[1]}() outside ctx")
            self.seen("subprocess" if chain[1] in _PROC else "fs", None, "direct", node)
        if len(chain) >= 2 and chain[-1] in ("read_text", "write_text", "read_bytes",
                                             "write_bytes", "unlink", "rmdir", "rename"):
            if chain[0] != "ctx":
                self.add(node, f"path.{chain[-1]}", LOW,
                         f".{chain[-1]}() — file access outside ctx.fs if it is a Path")
        # ctx usage: ctx.<area>.<verb>(...) and ctx.run / ctx.token
        if len(chain) == 3 and (chain[1], chain[2]) in CTX_CALLS:
            perm = CTX_CALLS[(chain[1], chain[2])]
            scope = _scope_of(perm, node.args[0] if node.args else None) \
                if perm not in ("node.write", "task.write") else None
            self.seen(perm, scope, "ctx", node)
        elif len(chain) == 2 and chain[1] in CTX_TOP and chain[0] not in self.os_names \
                and chain[0] not in DIRECT_MODULES:
            perm = CTX_TOP[chain[1]]
            self.seen(perm, _literal(node.args[0] if node.args else None), "ctx", node)
        self.generic_visit(node)


_PROC = {"system", "popen", "execv", "execve", "execl", "execle", "execlp", "execlpe",
         "execvp", "execvpe", "spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv",
         "spawnve", "spawnvp", "spawnvpe", "fork", "forkpty", "posix_spawn", "posix_spawnp",
         "startfile", "kill"}


def analyze_file(path: Path, rel: str) -> tuple[list[dict], list[dict]]:
    try:
        src = path.read_bytes().decode("utf-8-sig")
        tree = ast.parse(src, rel)
    except (UnicodeDecodeError, SyntaxError, ValueError) as e:
        return [{"file": rel, "line": getattr(e, "lineno", 0) or 0, "kind": "unparseable",
                 "severity": HIGH, "detail": f"cannot be analysed: {e}"}], []
    w = _Walker(rel)
    w.visit(tree)
    return w.findings, w.detected


# ------------------------------------------------------------------ the report
def evaluate(root: Path, manifest: dict) -> dict:
    root = Path(root)
    files = files_of(root)
    findings: list[dict] = []
    detected: list[dict] = []
    for f in files:
        rel = f["path"]
        suffix = Path(rel).suffix.lower()
        if f.get("symlink"):
            findings.append({"file": rel, "line": 0, "kind": "symlink", "severity": HIGH,
                             "detail": "a symbolic link"})
        elif suffix == ".py":
            fi, de = analyze_file(root / rel, rel)
            findings += fi
            detected += de
        elif suffix in BYTECODE_SUFFIXES:
            findings.append({"file": rel, "line": 0, "kind": "bytecode", "severity": HIGH,
                             "detail": "compiled Python: cannot be analysed"})
        elif suffix in NATIVE_SUFFIXES:
            findings.append({"file": rel, "line": 0, "kind": "native", "severity": HIGH,
                             "detail": "a native binary: runs outside any check"})
    for p in manifest.get("permissions", []):
        perm, scope = parse_perm(p)
        if scope is None and perm in BROAD:
            findings.append({"file": manifest.get("manifest_file", "plugin.yaml"), "line": 0,
                             "kind": "broad-permission", "severity": MEDIUM,
                             "detail": f"{perm} with no scope covers every "
                                       f"{'host' if perm == 'net' else 'target'}"})
    for d in detected:
        if d["via"] != "ctx":
            continue
        if not is_declared(manifest, d["perm"], d["scope"]):
            what = d["perm"] + (f":{d['scope']}" if d["scope"] else "")
            findings.append({"file": d["file"], "line": d["line"], "kind": "undeclared",
                             "severity": MEDIUM,
                             "detail": f"uses {what} through ctx but the manifest does not "
                                       f"declare it: every such call will be blocked"})
    sev_rank = {HIGH: 2, MEDIUM: 1, LOW: 0}
    findings.sort(key=lambda x: (-sev_rank[x["severity"]], x["file"], x["line"]))
    risk = HIGH if any(x["severity"] == HIGH for x in findings) else \
        MEDIUM if any(x["severity"] == MEDIUM for x in findings) else LOW
    uniq = sorted({(d["perm"], d["scope"] or "", d["via"]) for d in detected})
    return {
        "id": manifest.get("id"), "version": manifest.get("version"),
        "name": manifest.get("name"), "risk": risk,
        "findings": findings[:MAX_FINDINGS], "findings_total": len(findings),
        "declared": list(manifest.get("permissions", [])),
        "detected": [{"perm": p, "scope": s or None, "via": v} for p, s, v in uniq],
        "files": files, "sha256": tree_sha256(root, files), "ts": registry.now(),
    }


def write_report(report: dict) -> Path:
    p = registry.eval_path(report["id"])
    registry.write_json(p, report)
    return p


def read_report(plugin_id: str) -> dict | None:
    r = registry.read_json(registry.eval_path(plugin_id), None)
    return r if isinstance(r, dict) else None


def format_report(report: dict, max_findings: int = 40) -> str:
    """The report as the owner reads it before approving."""
    lines = [f"Plugin {report.get('name')} ({report.get('id')} {report.get('version')})",
             f"Risk: {report['risk'].upper()}",
             f"Files: {len(report['files'])}  sha256: {report['sha256'][:16]}…",
             "Declared permissions: " + (", ".join(report["declared"]) or "none")]
    seen = [f"{d['perm']}{':' + d['scope'] if d['scope'] else ''} ({d['via']})"
            for d in report["detected"]]
    lines.append("Detected in the code: " + (", ".join(seen) or "nothing"))
    if report["findings"]:
        lines.append("Findings:")
        for f in report["findings"][:max_findings]:
            lines.append(f"  [{f['severity']}] {f['file']}:{f['line']} {f['detail']}")
        more = report.get("findings_total", len(report["findings"])) - max_findings
        if more > 0:
            lines.append(f"  … and {more} more (see the JSON report)")
    lines.append("Note: a plugin runs inside the brain's process. Permissions govern only "
                 "what goes through ctx; the findings above are what could go around it.")
    return "\n".join(lines)
