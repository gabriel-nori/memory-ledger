"""The plugin manifest: `plugin.yaml` (or `plugin.json`) at the plugin's root.

    id: slack-digest            # [a-z0-9-], unique
    name: Slack digest
    version: 0.1.0              # semver
    api: 1                      # the ctx contract version
    entry: main.py              # module with register(ctx); optional
    permissions:
      - net:api.slack.com
      - task.write
    hooks: []                   # phase 3
    ui: []                      # phase 4
    triggers: []                # phase 5

Optional: `description` (text), `config` (a mapping of defaults the owner can
override; reaches the plugin as `ctx.config`).

YAML here is a small, deterministic subset parsed with the stdlib (block
mappings and lists, `[]`/`{}`/`[a, b]` flow, quoted and plain scalars,
comments). The repo has no YAML library on a bare Python, and a manifest that
parsed on the server but not in a hook would be worse than a strict one.
Anything richer belongs in `plugin.json`.

An invalid manifest refuses the installation (ManifestError).
"""

from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath
from typing import Any

from . import API_VERSION, ManifestError

ID_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?")
SEMVER_RE = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
                       r"(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?")
MANIFEST_NAMES = ("plugin.yaml", "plugin.yml", "plugin.json")
MANIFEST_MAX = 256_000

# permission -> whether it takes a scope
PERMISSIONS = {
    "net": True,            # scope: host
    "fs.read": True,        # scope: path (a prefix)
    "fs.write": True,       # scope: path (a prefix)
    "subprocess": True,     # scope: command
    "token.read": True,     # scope: token name
    "message.send": True,   # scope: channel
    "node.write": False,
    "task.write": False,
}
KNOWN_KEYS = {"id", "name", "version", "api", "entry", "permissions", "hooks", "ui",
              "triggers", "description", "config"}


def id_ok(plugin_id: Any) -> bool:
    return isinstance(plugin_id, str) and bool(ID_RE.fullmatch(plugin_id))


# ------------------------------------------------------------------ permissions
def parse_perm(text: str) -> tuple[str, str | None]:
    """`net:api.slack.com` -> ("net", "api.slack.com"); `task.write` -> ("task.write", None).
    Raises ManifestError on an unknown name or a scope where none is taken."""
    if not isinstance(text, str) or not text.strip():
        raise ManifestError(f"permission {text!r} is not a name")
    perm, sep, scope = text.strip().partition(":")
    if perm not in PERMISSIONS:
        raise ManifestError(f"unknown permission {perm!r} (known: {', '.join(PERMISSIONS)})")
    if not sep:
        return perm, None
    scope = scope.strip()
    if not scope:
        raise ManifestError(f"permission {text!r}: empty scope")
    if not PERMISSIONS[perm]:
        raise ManifestError(f"permission {perm!r} takes no scope")
    return perm, normalize_scope(perm, scope)


def normalize_scope(perm: str, scope: str | None) -> str | None:
    """The canonical form of a scope: hosts lower-cased, paths absolute with
    `/` separators and no trailing slash."""
    if scope is None or scope == "":
        return None
    scope = str(scope).strip()
    if perm == "net":
        return scope.lower().rstrip(".")
    if perm in ("fs.read", "fs.write"):
        return normalize_path(scope)
    return scope


def normalize_path(path: str) -> str:
    import os
    p = os.path.normpath(os.path.expanduser(str(path))).replace("\\", "/")
    return p.rstrip("/") or "/"


def format_perm(perm: str, scope: str | None = None) -> str:
    return perm + (f":{scope}" if scope else "")


def scope_covers(perm: str, granted: str | None, asked: str | None) -> bool:
    """Does a decision/declaration with scope `granted` cover a call with scope
    `asked`? No scope covers every scope. Paths cover what is under them;
    everything else matches exactly."""
    if granted is None:
        return True
    if asked is None:
        return False
    if perm in ("fs.read", "fs.write"):
        g = normalize_path(granted)
        a = normalize_path(asked)
        return a == g or a.startswith(g.rstrip("/") + "/")
    if perm == "net":
        return granted.lower() == asked.lower()
    return granted == asked


def specificity(perm: str, scope: str | None) -> int:
    """How specific a scope is (higher wins): none < a path prefix < exact."""
    if scope is None:
        return 0
    if perm in ("fs.read", "fs.write"):
        return 1 + scope.count("/")
    return 1000


# ------------------------------------------------------------------ YAML subset
class _Line:
    __slots__ = ("indent", "text", "no")

    def __init__(self, indent: int, text: str, no: int):
        self.indent, self.text, self.no = indent, text, no


def _strip_comment(line: str) -> str:
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i]
    return line


def _scalar(text: str, no: int) -> Any:
    t = text.strip()
    if t == "":
        return None
    if t[0] in "'\"":
        if len(t) < 2 or t[-1] != t[0]:
            raise ManifestError(f"line {no}: unterminated string")
        body = t[1:-1]
        if t[0] == '"':
            try:
                return json.loads(t)
            except ValueError:
                raise ManifestError(f"line {no}: bad double-quoted string") from None
        return body.replace("''", "'")
    if t.startswith("[") or t.startswith("{"):
        return _flow(t, no)
    low = t.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if low in ("null", "~"):
        return None
    if re.fullmatch(r"[-+]?\d+", t):
        return int(t)
    if re.fullmatch(r"[-+]?(\d+\.\d*|\.\d+)([eE][-+]?\d+)?", t) and t.count(".") == 1:
        return float(t)
    if t[0] in "&*!|>%@`":
        raise ManifestError(f"line {no}: {t[0]!r} is not supported here (use plugin.json)")
    return t


def _split_flow(body: str, no: int) -> list[str]:
    parts, depth, quote, cur = [], 0, None, ""
    for ch in body:
        if quote:
            cur += ch
            if ch == quote:
                quote = None
            continue
        if ch in "'\"":
            quote = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    if quote or depth:
        raise ManifestError(f"line {no}: unbalanced flow collection")
    if cur.strip():
        parts.append(cur)
    return [p.strip() for p in parts]


def _flow(t: str, no: int) -> Any:
    close = "]" if t[0] == "[" else "}"
    if not t.endswith(close):
        raise ManifestError(f"line {no}: unterminated {t[0]}")
    items = _split_flow(t[1:-1], no)
    if close == "]":
        return [_scalar(x, no) for x in items]
    out = {}
    for item in items:
        k, sep, v = item.partition(":")
        if not sep:
            raise ManifestError(f"line {no}: {item!r} is not key: value")
        out[str(_scalar(k, no))] = _scalar(v, no)
    return out


def _key_value(text: str, no: int) -> tuple[str, str] | None:
    """`key: value` -> (key, value); None when the text is not a mapping entry."""
    m = re.match(r"""^("(?:[^"\\]|\\.)*"|'[^']*'|[^'"\s:#][^:#]*?)\s*:(?:\s+(.*)|$)""", text)
    if not m:
        return None
    key = m.group(1)
    if key[0] in "'\"":
        key = str(_scalar(key, no))
    return key.strip(), (m.group(2) or "")


def parse_yaml(text: str) -> Any:
    lines = []
    for no, raw in enumerate(text.splitlines(), 1):
        if "\t" in raw[: len(raw) - len(raw.lstrip())]:
            raise ManifestError(f"line {no}: tabs are not allowed for indentation")
        body = _strip_comment(raw).rstrip()
        if not body.strip() or body.strip() in ("---", "..."):
            continue
        lines.append(_Line(len(body) - len(body.lstrip(" ")), body.strip(), no))
    if not lines:
        return None
    value, pos = _block(lines, 0, lines[0].indent)
    if pos != len(lines):
        raise ManifestError(f"line {lines[pos].no}: unexpected indentation")
    return value


def _block(lines: list, pos: int, indent: int) -> tuple[Any, int]:
    if lines[pos].text.startswith("- ") or lines[pos].text == "-":
        return _seq(lines, pos, indent)
    if _key_value(lines[pos].text, lines[pos].no) is None:
        if pos + 1 < len(lines) and lines[pos + 1].indent >= indent:
            raise ManifestError(f"line {lines[pos].no}: expected key: value")
        return _scalar(lines[pos].text, lines[pos].no), pos + 1
    return _map(lines, pos, indent)


def _child(lines: list, pos: int, indent: int, value_text: str, no: int) -> tuple[Any, int]:
    if value_text.strip():
        return _scalar(value_text, no), pos
    if pos < len(lines) and lines[pos].indent > indent:
        return _block(lines, pos, lines[pos].indent)
    # `key:` followed by a list at the same indent is valid YAML
    if pos < len(lines) and lines[pos].indent == indent and lines[pos].text.startswith("-"):
        return _seq(lines, pos, indent)
    return None, pos


def _map(lines: list, pos: int, indent: int) -> tuple[dict, int]:
    out: dict = {}
    while pos < len(lines) and lines[pos].indent == indent:
        ln = lines[pos]
        if ln.text.startswith("- "):
            break
        kv = _key_value(ln.text, ln.no)
        if kv is None:
            raise ManifestError(f"line {ln.no}: expected key: value")
        key, val = kv
        if key in out:
            raise ManifestError(f"line {ln.no}: duplicate key {key!r}")
        out[key], pos = _child(lines, pos + 1, indent, val, ln.no)
    if pos < len(lines) and lines[pos].indent > indent:
        raise ManifestError(f"line {lines[pos].no}: unexpected indentation")
    return out, pos


def _seq(lines: list, pos: int, indent: int) -> tuple[list, int]:
    out: list = []
    while pos < len(lines) and lines[pos].indent == indent and (
            lines[pos].text.startswith("- ") or lines[pos].text == "-"):
        ln = lines[pos]
        rest = ln.text[1:].lstrip(" ")
        if not rest:
            val, pos = _child(lines, pos + 1, indent, "", ln.no)
            out.append(val)
            continue
        if _key_value(rest, ln.no) is not None and not rest.startswith(("[", "{", "'", '"')):
            # "- key: v" opens a mapping whose keys sit at the column of `key`
            inner = indent + (len(ln.text) - len(rest))
            sub = [_Line(inner, rest, ln.no)] + lines[pos + 1:]
            val, used = _map(sub, 0, inner)
            out.append(val)
            pos += used
            continue
        out.append(_scalar(rest, ln.no))
        pos += 1
    if pos < len(lines) and lines[pos].indent > indent:
        raise ManifestError(f"line {lines[pos].no}: unexpected indentation")
    return out, pos


# ------------------------------------------------------------------ load + validate
def find(plugin_dir: Path) -> Path | None:
    for name in MANIFEST_NAMES:
        p = Path(plugin_dir) / name
        if p.is_file() and not p.is_symlink():
            return p
    return None


def parse_file(path: Path) -> Any:
    raw = path.read_bytes()
    if len(raw) > MANIFEST_MAX:
        raise ManifestError(f"{path.name} is larger than {MANIFEST_MAX} bytes")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ManifestError(f"{path.name} is not UTF-8") from None
    if path.suffix == ".json":
        try:
            return json.loads(text)
        except ValueError as e:
            raise ManifestError(f"{path.name}: not valid JSON: {e}") from None
    try:
        return parse_yaml(text)
    except ManifestError as e:
        raise ManifestError(f"{path.name}: {e}") from None


def _entry_ok(entry: str) -> bool:
    p = PurePosixPath(entry)
    return (entry.endswith(".py") and not p.is_absolute() and ".." not in p.parts
            and "\\" not in entry and ":" not in entry and all(p.parts)
            and not any(part.startswith(".") for part in p.parts))


def validate(data: Any, plugin_dir: Path | None = None) -> dict:
    """The normalized manifest, or ManifestError listing every problem."""
    errors: list[str] = []
    if not isinstance(data, dict):
        raise ManifestError("the manifest must be a mapping")
    pid = data.get("id")
    if not id_ok(pid):
        errors.append("id: required, [a-z0-9-], at most 64 chars, no leading/trailing -")
    name = data.get("name", pid)
    if not isinstance(name, str) or not name.strip() or len(name) > 120:
        errors.append("name: a non-empty string of at most 120 chars")
    version = data.get("version")
    if not isinstance(version, str) or not SEMVER_RE.fullmatch(version):
        errors.append("version: required, semver (e.g. 0.1.0) as a string")
    api = data.get("api")
    if isinstance(api, bool) or not isinstance(api, int):
        errors.append("api: required, an integer")
    elif api != API_VERSION:
        errors.append(f"api: {api} is not supported (this engine speaks api {API_VERSION})")
    entry = data.get("entry")
    if entry is not None:
        if not isinstance(entry, str) or not _entry_ok(entry):
            errors.append("entry: a relative .py path inside the plugin")
        elif plugin_dir is not None:
            ep = Path(plugin_dir) / entry
            if not ep.is_file() or ep.is_symlink():
                errors.append(f"entry: {entry} is not a file in the plugin")
    perms_raw = data.get("permissions", [])
    perms: list[str] = []
    if perms_raw is None:
        perms_raw = []
    if not isinstance(perms_raw, list):
        errors.append("permissions: a list")
    else:
        for p in perms_raw:
            try:
                key = format_perm(*parse_perm(p))
            except ManifestError as e:
                errors.append(f"permissions: {e}")
                continue
            if key not in perms:
                perms.append(key)
    lists = {}
    for key in ("hooks", "ui", "triggers"):
        v = data.get(key, [])
        if v is None:
            v = []
        if not isinstance(v, list):
            errors.append(f"{key}: a list")
        lists[key] = v if isinstance(v, list) else []
    desc = data.get("description", "")
    if desc is None:
        desc = ""
    if not isinstance(desc, str):
        errors.append("description: a string")
    config = data.get("config", {})
    if config is None:
        config = {}
    if not isinstance(config, dict):
        errors.append("config: a mapping")
    if errors:
        raise ManifestError("invalid manifest: " + "; ".join(errors))
    out = {"id": pid, "name": name.strip(), "version": version, "api": api,
           "entry": entry, "permissions": perms, **lists,
           "description": desc, "config": config}
    extra = sorted(set(data) - KNOWN_KEYS)
    if extra:
        out["unknown_keys"] = extra
    return out


def load(plugin_dir: Path) -> dict:
    p = find(plugin_dir)
    if p is None:
        raise ManifestError(f"no manifest ({' or '.join(MANIFEST_NAMES)}) in {plugin_dir}")
    m = validate(parse_file(p), plugin_dir)
    m["manifest_file"] = p.name
    return m


def declared(manifest: dict) -> list[tuple[str, str | None]]:
    return [parse_perm(p) for p in manifest.get("permissions", [])]


def is_declared(manifest: dict, perm: str, scope: str | None) -> bool:
    scope = normalize_scope(perm, scope)
    return any(p == perm and scope_covers(perm, s, scope) for p, s in declared(manifest))
