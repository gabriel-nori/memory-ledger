"""Install intake: open a source, find every plugin in it, check each against
the contract, and install only the ones the owner picks.

A source is a git repository (https URL, `git+…`, `….git`), a URL to a `.zip`,
or an uploaded `.zip`. Never a path on the server. One source may hold several
plugins (a repository of plugins): `open_session` stages it ONCE under
`<home>/plugins/_staging/sess-<token>/`, evaluates every plugin it finds and
returns the list; nothing is installed and nothing from the source runs.

`install_session(token, picks)` then installs the picked plugins one by one.
Each pick carries the sha256 of the evaluation the owner saw: a plugin whose
files hash to anything else is refused, so what is approved is what is
installed. Plugins land `disabled`, as in every install.

The contract (what must hold before a plugin may be offered for install). A
check at level `error` blocks the install; `warning` and `info` are shown.

    manifest      parses and validates (id, name, semver version, api, ...)    error
    unique-id     no other plugin in the same source has this id               error
    entry         the declared entry parses and defines `register(ctx)`        error
    python        every .py file in the plugin parses                           error
    ui            every declared UI page is valid (ui.validate)                 error
    hooks         every declared hook names a known event (hooks.parse_name)    error
    description   a description is declared                                    warning
    brain-manifest  `.brain/manifest.json` ships at the plugin root             warning
    unknown-keys  no keys outside the manifest's known set                      warning
    permissions   what the code uses through ctx is declared; no unscoped
                  broad permission                                              warning
    risk          the evaluation's risk is not high                             warning
    version       an installed plugin of this id is replaced by a NEWER version warning
    source        an installed plugin of this id came from another source       warning
"""

from __future__ import annotations

import ast
import json
import re
import secrets
import shutil
import time
from pathlib import Path

from . import ManifestError, PluginError
from . import evaluate as ev
from . import install as inst
from . import registry, repo
from .manifest import load as load_manifest
from .manifest import find as find_manifest

SESSION_TTL_S = 30 * 60
MAX_CANDIDATES = 50
MAX_DEPTH = 3
SKIP_DIRS = {"node_modules", "__pycache__", "vendor", "venv", ".venv", "dist", "build"}
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{16,64}")
LEVELS = ("error", "warning", "info")
MAX_PY_BYTES = 2 * 1024 * 1024


# ------------------------------------------------------------------ sessions
def _sessions_dir() -> Path:
    return registry.staging_dir()


def _session_dir(token: str) -> Path:
    if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
        raise PluginError("unknown or expired install session")
    d = _sessions_dir() / f"sess-{token}"
    if not d.is_dir():
        raise PluginError("unknown or expired install session")
    return d


def purge_expired(now: float | None = None) -> int:
    """Remove the sessions older than SESSION_TTL_S; returns how many."""
    now = time.time() if now is None else now
    base = _sessions_dir()
    n = 0
    if not base.is_dir():
        return 0
    for d in base.glob("sess-*"):
        try:
            if d.is_dir() and now - d.stat().st_mtime > SESSION_TTL_S:
                shutil.rmtree(d, ignore_errors=True)
                n += 1
        except OSError:
            continue
    return n


def close_session(token: str) -> dict:
    d = _session_dir(token)
    shutil.rmtree(d, ignore_errors=True)
    return {"ok": True}


# ------------------------------------------------------------------ discovery
def discover(tree: Path) -> list[Path]:
    """The directories under `tree` that hold a plugin manifest. A directory
    with a manifest is a plugin and is not searched further; hidden and
    vendored directories are skipped."""
    tree = Path(tree)
    if find_manifest(tree):
        return [tree]
    found: list[Path] = []
    level = [tree]
    for _ in range(MAX_DEPTH):
        nxt: list[Path] = []
        for d in level:
            for child in sorted(d.iterdir()):
                if not child.is_dir() or child.is_symlink():
                    continue
                if child.name.startswith(".") or child.name in SKIP_DIRS \
                        or child.name == "__MACOSX":
                    continue
                if find_manifest(child):
                    found.append(child)
                else:
                    nxt.append(child)
        level = nxt
        if len(found) > MAX_CANDIDATES:
            raise PluginError(f"more than {MAX_CANDIDATES} plugins in one source")
    return found


# ------------------------------------------------------------------ the contract
def _chk(cid: str, level: str, ok: bool, message: str) -> dict:
    return {"id": cid, "level": level, "ok": ok, "message": message}


def _register_defined(tree: ast.Module) -> bool:
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "register":
            a = n.args
            return bool(a.posonlyargs or a.args or a.vararg)
    return False


def _python_checks(root: Path, manifest: dict, files: list[dict]) -> list[dict]:
    checks: list[dict] = []
    bad: list[str] = []
    entry = manifest.get("entry")
    entry_tree = None
    for f in files:
        rel = f["path"]
        if not rel.endswith(".py") or f.get("symlink"):
            continue
        p = root / rel
        try:
            if p.stat().st_size > MAX_PY_BYTES:
                bad.append(f"{rel}: larger than {MAX_PY_BYTES // (1024 * 1024)} MB")
                continue
            tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"), filename=rel)
        except SyntaxError as e:
            bad.append(f"{rel}:{e.lineno or 0}: {e.msg}")
            continue
        except (OSError, ValueError) as e:
            bad.append(f"{rel}: {e}")
            continue
        if rel == entry:
            entry_tree = tree
    checks.append(_chk("python", "error", not bad,
                       "every .py file parses" if not bad else "; ".join(bad[:5])))
    if entry:
        ok = entry_tree is not None and _register_defined(entry_tree)
        checks.append(_chk("entry", "error", ok,
                           f"{entry} defines register(ctx)" if ok
                           else f"{entry} must define a top-level register(ctx)"))
    else:
        checks.append(_chk("entry", "info", True, "no entry: declarative plugin"))
    return checks


def _newer(a: str, b: str) -> int:
    """1 if semver a > b, 0 if equal, -1 if lower (prerelease ignored)."""
    def key(v: str) -> tuple[int, ...]:
        return tuple(int(x) for x in re.split(r"[-+]", v)[0].split("."))
    try:
        ka, kb = key(a), key(b)
    except ValueError:
        return 0
    return (ka > kb) - (ka < kb)


def check_contract(root: Path, manifest: dict, report: dict, *, source: str = "",
                   duplicates: set[str] | None = None) -> list[dict]:
    """Every check of the contract for one plugin, passed or not."""
    from . import hooks, ui
    checks = [_chk("manifest", "error", True, "manifest valid")]
    dup = manifest["id"] in (duplicates or set())
    checks.append(_chk("unique-id", "error", not dup,
                       "id is unique in this source" if not dup
                       else f"another plugin in this source also uses id {manifest['id']!r}"))
    checks += _python_checks(root, manifest, report["files"])
    _, ui_errors = ui.validate(manifest.get("ui"))
    checks.append(_chk("ui", "error", not ui_errors,
                       "UI pages valid" if not ui_errors else "; ".join(ui_errors[:5])))
    hook_errors = []
    for h in manifest.get("hooks") or []:
        name = h.get("event") or h.get("name") if isinstance(h, dict) else h
        try:
            hooks.parse_name(name)
        except ValueError as e:
            hook_errors.append(str(e))
    checks.append(_chk("hooks", "error", not hook_errors,
                       "hooks name known events" if not hook_errors else "; ".join(hook_errors[:5])))
    has_desc = bool(manifest.get("description", "").strip())
    checks.append(_chk("description", "warning", has_desc,
                       "has a description" if has_desc else "no description"))
    brain = (root / ".brain" / "manifest.json").is_file()
    checks.append(_chk("brain-manifest", "warning", brain,
                       ".brain/manifest.json present" if brain
                       else "no .brain/manifest.json: the brain cannot import its skills or rules"))
    extra = manifest.get("unknown_keys") or []
    checks.append(_chk("unknown-keys", "warning", not extra,
                       "no unknown manifest keys" if not extra
                       else "unknown manifest keys: " + ", ".join(extra)))
    kinds = {f["kind"] for f in report["findings"]}
    perm_bad = "undeclared" in kinds or "broad-permission" in kinds
    checks.append(_chk("permissions", "warning", not perm_bad,
                       "declared permissions match the code" if not perm_bad
                       else "the code uses undeclared permissions or a permission is unscoped"))
    checks.append(_chk("risk", "warning", report["risk"] != "high",
                       f"risk {report['risk']}"))
    st = registry.state(manifest["id"])
    if st:
        cmp = _newer(manifest["version"], st.get("version", "0.0.0"))
        checks.append(_chk("version", "warning", cmp > 0,
                           f"replaces {st.get('version')} with {manifest['version']}" if cmp > 0
                           else f"installed is {st.get('version')}: this one is "
                                f"{'the same' if cmp == 0 else 'older'}"))
        if st.get("source") and source and st["source"] != source:
            checks.append(_chk("source", "warning", False,
                               f"installed from {st['source']}, this is from {source}"))
    return checks


def blocked(checks: list[dict]) -> bool:
    return any(c["level"] == "error" and not c["ok"] for c in checks)


# ------------------------------------------------------------------ opening
def _brief(report: dict) -> dict:
    return {k: v for k, v in report.items() if k != "files"} | {"file_count": len(report["files"])}


def _candidates(tree: Path, source: str) -> list[dict]:
    roots = discover(tree)
    if not roots:
        raise ManifestError("no plugin.yaml / plugin.json found in the source")
    loaded: list[tuple[Path, dict | None, str]] = []
    for r in roots:
        try:
            loaded.append((r, load_manifest(r), ""))
        except PluginError as e:
            loaded.append((r, None, str(e)))
    ids: dict[str, int] = {}
    for _, m, _e in loaded:
        if m:
            ids[m["id"]] = ids.get(m["id"], 0) + 1
    dups = {i for i, n in ids.items() if n > 1}
    out = []
    for r, m, err in loaded:
        rel = r.relative_to(tree).as_posix()
        rel = "" if rel == "." else rel
        if m is None:
            out.append({"subdir": rel, "id": "", "name": rel or "(root)", "version": "",
                        "description": "", "valid": False, "blocked": True, "error": err,
                        "checks": [_chk("manifest", "error", False, err)], "report": None,
                        "installed": None, "action": "none"})
            continue
        report = ev.evaluate(r, m)
        checks = check_contract(r, m, report, source=source, duplicates=dups)
        st = registry.state(m["id"])
        action = "install"
        if st:
            c = _newer(m["version"], st.get("version", "0.0.0"))
            action = "update" if c > 0 else "reinstall" if c == 0 else "downgrade"
        out.append({"subdir": rel, "id": m["id"], "name": m["name"], "version": m["version"],
                    "description": m.get("description", ""), "valid": True,
                    "blocked": blocked(checks), "error": "", "checks": checks,
                    "report": _brief(report), "action": action,
                    "installed": {"version": st.get("version"), "status": st.get("status")}
                    if st else None})
    return out


def _new_session_dir() -> tuple[str, Path]:
    purge_expired()
    token = secrets.token_urlsafe(18)
    d = _sessions_dir() / f"sess-{token}"
    d.mkdir(parents=True)
    return token, d


def open_session(source: str | Path, *, kind: str | None = None, ref: str | None = None) -> dict:
    """Stage `source` (a git URL, a zip URL, or the path of an uploaded zip the
    caller saved) and describe every plugin in it. `kind` is `zip` for an
    uploaded file; otherwise it is inferred from the URL."""
    s = str(source).strip()
    if kind is None:
        if repo.is_git_source(s):
            kind = "git"
        elif s.startswith(("http://", "https://")):
            kind = "url"
        else:
            raise PluginError("a source is a git URL, a URL to a .zip, or an uploaded .zip: "
                              "paths on the server are not accepted")
    if kind not in ("git", "url", "zip"):
        raise PluginError(f"unknown source kind {kind!r}")
    token, d = _new_session_dir()
    meta: dict = {"kind": kind, "created": time.time(), "ref": ref or ""}
    try:
        if kind == "git":
            url, scheme = repo.normalize(s)
            try:
                sha = repo.clone(url, scheme, d / "repo.git", ref)
                repo.export(d / "repo.git", sha, d / "tree")
            except repo.RepoError as e:
                shutil.rmtree(d, ignore_errors=True)
                return {"ok": False, "error": str(e), "error_kind": e.kind,
                        "source": repo.display_url(url)}
            shown = repo.display_url(url)
            meta.update(url=shown, scheme=scheme, commit=sha)
        elif kind == "url":
            tmp = d / "dl"
            tmp.mkdir()
            inst.extract_zip(inst.download(s, tmp), d / "tree")
            shutil.rmtree(tmp, ignore_errors=True)
            shown = s
        else:
            (d / "tree").mkdir()
            inst.extract_zip(Path(s), d / "tree")
            shown = "uploaded zip"
        meta["source"] = shown
        cands = _candidates(d / "tree", shown)
        (d / "session.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    except BaseException:
        shutil.rmtree(d, ignore_errors=True)
        raise
    return {"ok": True, "session": token, "kind": kind, "source": shown,
            "commit": meta.get("commit", ""), "ref": meta["ref"],
            "expires_in_s": SESSION_TTL_S, "candidates": cands}


# ------------------------------------------------------------------ installing
def _read_meta(d: Path) -> dict:
    try:
        return json.loads((d / "session.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise PluginError("unknown or expired install session") from None


def install_session(token: str, picks: list[dict]) -> dict:
    """Install the picked plugins. A pick is `{id, sha256}`; the sha256 is the
    evaluation the owner saw. Returns {ok, results: [...]}: one plugin
    failing never stops the others. The session stays open until closed or
    expired, so a failed pick can be retried."""
    d = _session_dir(token)
    meta = _read_meta(d)
    if not isinstance(picks, list) or not picks:
        raise PluginError("pick at least one plugin")
    tree = d / "tree"
    by_id: dict[str, tuple[Path, dict]] = {}
    dups: set[str] = set()
    for r in discover(tree):
        try:
            m = load_manifest(r)
        except PluginError:
            continue
        if m["id"] in by_id:
            dups.add(m["id"])
        by_id[m["id"]] = (r, m)
    results = []
    for pick in picks:
        pid = pick.get("id") if isinstance(pick, dict) else None
        want = pick.get("sha256") if isinstance(pick, dict) else None
        if pid not in by_id:
            results.append({"id": pid, "ok": False, "error": "not in this source"})
            continue
        root, manifest = by_id[pid]
        report = ev.evaluate(root, manifest)
        checks = check_contract(root, manifest, report, source=meta.get("source", ""),
                                duplicates=dups)
        if blocked(checks):
            msgs = "; ".join(c["message"] for c in checks if c["level"] == "error" and not c["ok"])
            results.append({"id": pid, "ok": False, "error": f"the contract is not met: {msgs}"})
            continue
        if not want or want != report["sha256"]:
            results.append({"id": pid, "ok": False,
                            "error": "the files are not the ones you reviewed: evaluate again"})
            continue
        try:
            res = inst.install(root, approve=lambda r, w=want: r["sha256"] == w)
        except PluginError as e:
            results.append({"id": pid, "ok": False, "error": str(e)})
            continue
        if not res.get("ok"):
            results.append({"id": pid, "ok": False, "error": res.get("error", "not installed")})
            continue
        _record_origin(pid, meta, root, tree, d)
        results.append({"id": pid, "ok": True, "version": res["version"], "status": "disabled",
                        "updated_from": res.get("updated_from")})
    return {"ok": all(r["ok"] for r in results), "results": results}


def _record_origin(pid: str, meta: dict, root: Path, tree: Path, d: Path) -> None:
    """Where the plugin came from, so updates can follow it."""
    if meta["kind"] != "git":
        registry.update_state(pid, source=meta.get("source", ""), origin=meta["kind"])
        return
    sub = root.relative_to(tree).as_posix()
    sub = "" if sub == "." else sub
    copy = d / f".copy-{pid}.git"
    shutil.copytree(d / "repo.git", copy)
    repo._store_repo(copy, pid)
    registry.update_state(pid, source=meta["url"], origin="git")
    repo._set_git_state(pid, url=meta["url"], scheme=meta["scheme"], ref=meta.get("ref", ""),
                        commit=meta["commit"], subdir=sub, installed_at=registry.now(),
                        checked_at="", last_error="", rejected="")
    repo._drop_update(pid)
