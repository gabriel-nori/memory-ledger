"""Install, update, roll back and remove plugins.

`install(source, approve=...)`:

1. the source (a .zip, a directory, or an http(s) URL to a .zip) is unpacked
   or copied into a NEW, EMPTY staging directory — nothing from it runs;
2. a zip is refused on path traversal, absolute paths, symlinks, more than
   500 files or more than 20 MB (packed or unpacked); a directory, on the same
   limits and on any symlink;
3. the manifest is validated (an invalid one refuses the install);
4. the code is evaluated (evaluate.py, AST only) and the report written to
   `_eval/<id>.json`;
5. `approve(report)` must return True (the CLI shows the report and asks;
   `--yes` exists for tests);
6. an installed version moves to `_backup/<id>/<version>/`, the new one into
   `<home>/plugins/<id>/`, and the plugin is `disabled` — enabling is a
   separate step.

Removing never deletes: the plugin moves to `_backup/<id>/` too.
"""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Callable

from . import ManifestError, PluginError
from . import evaluate as ev
from . import permissions, registry
from .manifest import find as find_manifest
from .manifest import load as load_manifest

MAX_FILES = 500
MAX_BYTES = 20 * 1024 * 1024
DOWNLOAD_TIMEOUT_S = 60

Approve = Callable[[dict], bool]


# ------------------------------------------------------------------ staging
def _new_staging() -> Path:
    base = registry.staging_dir()
    base.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="stage-", dir=base))


def _safe_member(name: str) -> PurePosixPath:
    n = name.replace("\\", "/")
    p = PurePosixPath(n)
    if not n or n.startswith("/") or p.is_absolute() or ".." in p.parts \
            or (p.parts and ":" in p.parts[0]) or "\0" in n:
        raise PluginError(f"zip: unsafe path {name!r}")
    return p


def extract_zip(zpath: Path, dest: Path) -> int:
    """Unpack `zpath` into the empty `dest`, refusing anything unsafe.
    Sizes are counted while reading, not trusted from the headers."""
    if Path(zpath).stat().st_size > MAX_BYTES:
        raise PluginError(f"zip: larger than {MAX_BYTES // (1024 * 1024)} MB")
    try:
        zf = zipfile.ZipFile(zpath)
    except zipfile.BadZipFile as e:
        raise PluginError(f"not a zip file: {e}") from None
    with zf:
        infos = zf.infolist()
        files = [i for i in infos if not i.is_dir()]
        if len(files) > MAX_FILES:
            raise PluginError(f"zip: more than {MAX_FILES} files")
        if sum(i.file_size for i in files) > MAX_BYTES:
            raise PluginError(f"zip: more than {MAX_BYTES // (1024 * 1024)} MB unpacked")
        for i in infos:
            _safe_member(i.filename)
            mode = (i.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                raise PluginError(f"zip: {i.filename} is a symbolic link")
            if mode and not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                raise PluginError(f"zip: {i.filename} is not a regular file")
        total = 0
        for i in infos:
            rel = _safe_member(i.filename)
            target = dest.joinpath(*rel.parts)
            if not str(target.resolve()).startswith(str(dest.resolve())):
                raise PluginError(f"zip: unsafe path {i.filename!r}")
            if i.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(i) as src, open(target, "xb") as out:
                while True:
                    chunk = src.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_BYTES:
                        raise PluginError(f"zip: more than {MAX_BYTES // (1024 * 1024)} MB unpacked")
                    out.write(chunk)
        return len(files)


def copy_dir(src: Path, dest: Path) -> int:
    """Copy a plugin directory, never following a link, within the same limits."""
    src = Path(src)
    count = total = 0
    for root, dirs, files in os.walk(src, followlinks=False):
        rootp = Path(root)
        dirs[:] = [d for d in dirs if d not in ("__pycache__", ".git")]
        for d in dirs:
            if (rootp / d).is_symlink():
                raise PluginError(f"{(rootp / d).relative_to(src)} is a symbolic link")
        for name in files:
            p = rootp / name
            rel = p.relative_to(src)
            if p.is_symlink():
                raise PluginError(f"{rel} is a symbolic link")
            if not p.is_file():
                raise PluginError(f"{rel} is not a regular file")
            count += 1
            total += p.stat().st_size
            if count > MAX_FILES:
                raise PluginError(f"more than {MAX_FILES} files")
            if total > MAX_BYTES:
                raise PluginError(f"more than {MAX_BYTES // (1024 * 1024)} MB")
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, target, follow_symlinks=False)
    return count


def download(url: str, dest: Path) -> Path:
    """Fetch a zip over http(s), capped at MAX_BYTES."""
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("http", "https"):
        raise PluginError(f"{url!r}: only http(s) URLs")
    out = dest / "download.zip"
    req = urllib.request.Request(url, headers={"User-Agent": "memory-ledger-plugins"})
    try:
        with urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT_S) as r, open(out, "wb") as f:
            total = 0
            while True:
                chunk = r.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_BYTES:
                    raise PluginError(f"{url}: larger than {MAX_BYTES // (1024 * 1024)} MB")
                f.write(chunk)
    except OSError as e:
        raise PluginError(f"{url}: download failed: {e}") from None
    return out


def _plugin_root(stage: Path) -> Path:
    """The manifest's directory: the root, or a single top-level folder
    (the shape GitHub's archive zips have)."""
    if find_manifest(stage):
        return stage
    entries = [p for p in stage.iterdir() if p.name != "__MACOSX"]
    if len(entries) == 1 and entries[0].is_dir() and find_manifest(entries[0]):
        return entries[0]
    raise ManifestError("no plugin.yaml / plugin.json at the root of the source")


def stage(source: str | Path) -> tuple[Path, Path]:
    """(staging dir, plugin root inside it). The caller removes the staging dir."""
    st = _new_staging()
    try:
        s = str(source)
        if s.startswith(("http://", "https://")):
            tmp = Path(tempfile.mkdtemp(prefix="dl-", dir=registry.staging_dir()))
            try:
                extract_zip(download(s, tmp), st / "src")
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
        else:
            p = Path(s).expanduser()
            if p.is_dir():
                copy_dir(p, st / "src")
            elif p.is_file():
                (st / "src").mkdir()
                extract_zip(p, st / "src")
            else:
                raise PluginError(f"{source}: no such file, directory or URL")
        (st / "src").mkdir(exist_ok=True)
        return st, _plugin_root(st / "src")
    except BaseException:
        shutil.rmtree(st, ignore_errors=True)
        raise


# ------------------------------------------------------------------ evaluate
def evaluate_source(source: str | Path) -> dict:
    """The evaluation report for a source, installing nothing."""
    st, root = stage(source)
    try:
        return ev.evaluate(root, load_manifest(root))
    finally:
        shutil.rmtree(st, ignore_errors=True)


# ------------------------------------------------------------------ backups
def _backup_target(plugin_id: str, version: str, suffix: str = "") -> Path:
    base = registry.backup_root(plugin_id)
    base.mkdir(parents=True, exist_ok=True)
    name = f"{version}{suffix}"
    target = base / name
    n = 1
    while target.exists():
        n += 1
        target = base / f"{name}.{n}"
    return target


def _move_to_backup(plugin_id: str, suffix: str = "") -> Path | None:
    cur = registry.plugin_dir(plugin_id)
    if not cur.exists():
        return None
    st = registry.state(plugin_id) or {}
    version = st.get("version")
    if not version:
        try:
            version = load_manifest(cur)["version"]
        except PluginError:
            version = "unknown"
    target = _backup_target(plugin_id, version, suffix)
    os.replace(cur, target)
    report = ev.read_report(plugin_id)
    if report:
        registry.write_json(target.with_name(target.name + ".eval.json"), report)
    return target


def backups(plugin_id: str) -> list[dict]:
    """Previous versions, newest first."""
    base = registry.backup_root(plugin_id)
    if not base.is_dir():
        return []
    out = []
    for p in base.iterdir():
        if p.is_dir():
            out.append({"name": p.name, "path": str(p), "mtime": p.stat().st_mtime,
                        "removed": "-removed-" in p.name})
    return sorted(out, key=lambda x: x["mtime"], reverse=True)


# ------------------------------------------------------------------ install
def install(source: str | Path, *, approve: Approve | None = None, yes: bool = False) -> dict:
    """Install or update from `source`. Returns {ok, id, version, report, ...};
    a refusal returns ok False with the report when there is one."""
    st, root = stage(source)
    try:
        manifest = load_manifest(root)
        pid = manifest["id"]
        report = ev.evaluate(root, manifest)
        report_path = ev.write_report(report) if not registry.plugin_dir(pid).exists() else None
        approved = yes or (approve is not None and bool(approve(report)))
        if not approved:
            if report_path is not None:
                report_path.unlink(missing_ok=True)
            return {"ok": False, "id": pid, "error": "not approved", "report": report}
        prev = registry.state(pid)
        backup = _move_to_backup(pid)
        os.replace(root, registry.plugin_dir(pid))
        ev.write_report(report)
        src = str(source)
        if not src.startswith(("http://", "https://")):
            src = str(Path(src).expanduser().resolve())
        fields = dict(status="disabled", version=manifest["version"], source=src,
                      installed_at=registry.now(), approved_sha256=report["sha256"],
                      risk=report["risk"], error="")
        if prev and prev.get("config"):
            fields["config"] = prev["config"]
        registry.update_state(pid, **fields)
        return {"ok": True, "id": pid, "version": manifest["version"], "status": "disabled",
                "updated_from": (prev or {}).get("version"),
                "backup": str(backup) if backup else None, "report": report}
    finally:
        shutil.rmtree(st, ignore_errors=True)


def rollback(plugin_id: str, version: str | None = None) -> dict:
    """Put a previous version back (the newest backup, or `version`). The
    current one is backed up first, so a rollback can itself be undone.
    The plugin comes back `disabled`."""
    cands = [b for b in backups(plugin_id) if not b["removed"]]
    if version:
        cands = [b for b in cands if b["name"] == version or b["name"].startswith(version + ".")]
    if not cands:
        raise PluginError(f"no backup of {plugin_id}" + (f" at {version}" if version else ""))
    chosen = Path(cands[0]["path"])
    manifest = load_manifest(chosen)
    if manifest["id"] != plugin_id:
        raise PluginError(f"backup {chosen} holds {manifest['id']}, not {plugin_id}")
    prev = registry.state(plugin_id) or {}
    current = _move_to_backup(plugin_id)
    os.replace(chosen, registry.plugin_dir(plugin_id))
    report = ev.evaluate(registry.plugin_dir(plugin_id), load_manifest(registry.plugin_dir(plugin_id)))
    ev.write_report(report)
    chosen.with_name(chosen.name + ".eval.json").unlink(missing_ok=True)
    registry.update_state(plugin_id, status="disabled", version=manifest["version"],
                          approved_sha256=report["sha256"], risk=report["risk"], error="",
                          source=prev.get("source", ""), rolled_back_at=registry.now())
    return {"ok": True, "id": plugin_id, "version": manifest["version"],
            "from": prev.get("version"), "backup": str(current) if current else None,
            "status": "disabled"}


def uninstall(plugin_id: str) -> dict:
    """Move the plugin to `_backup/<id>/<version>-removed-<ts>/`, forget its
    state and its permission decisions. Its data, store and log stay."""
    if registry.state(plugin_id) is None and not registry.plugin_dir(plugin_id).exists():
        raise PluginError(f"no plugin {plugin_id}")
    ts = registry.now().replace(":", "").replace("+0000", "Z")
    moved = _move_to_backup(plugin_id, f"-removed-{ts}")
    revoked = permissions.revoke(plugin_id)
    registry.drop_state(plugin_id)
    registry.eval_path(plugin_id).unlink(missing_ok=True)
    return {"ok": True, "id": plugin_id, "backup": str(moved) if moved else None,
            "revoked": revoked}
