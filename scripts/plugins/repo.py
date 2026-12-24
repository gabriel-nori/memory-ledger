"""Plugins that come from a git repository, and the job that watches them.

    install(url, ref=None, approve=..., yes=False)
    check(plugin_id) / check_all() / run_due(every_s) / loop(stop_event)
    updates() / apply(plugin_id, approve=..., yes=False) / reject(plugin_id)

**Install.** The URL (https, or a local repository / file:// for development)
is cloned bare into a NEW, EMPTY staging directory; the commit is exported
with `git archive` into another new, empty directory, refusing links,
unsafe paths and anything over install.py's limits; then install.install()
validates, evaluates and asks for approval exactly as for a zip. Nothing from
the repository runs: git is started with the owner's global and system config
ignored (no hooks, filters, credential helpers or URL rewrites), hooks pointed
at nothing, every protocol but the one of the URL refused, and objects
checked on receipt. The bare clone is kept as `<home>/plugins/_repos/<id>.git`
for the updates; the URL goes to `_state.json` without credentials.

**Private repositories.** The token is the one already configured in the
brain for the host: the GitHub token of the trigger settings
(`MEMORY_LEDGER_GITHUB_TOKEN` or `github.token` in `<home>/trigger.json`), for
the web host of `github.api_url` (github.com, or a GitHub Enterprise host).
It reaches git only through the environment of the child process (an
`http.<origin>/.extraHeader`, so it is sent to that origin alone and never
over plain http except to this machine). It is never put in the URL, the
command line, the repository's config, `_state.json`, a log or an error: every
message from git is scrubbed of it. A URL that carries credentials itself is
refused. Access denied (401/403, a prompt for a password, GitHub's 404 for a
private repository) is reported as `private_no_access` — "privado sem acesso".

**Updates.** check() runs `git fetch` for the tracked ref, and when the
commit moved it exports the new tree, evaluates it with the same AST
evaluation (evaluate.py), compares it with the installed report (files
added/changed/removed, new findings, new permissions, commits) and files it
in `<home>/plugins/_updates.json` plus one task in the owner's inbox. It
NEVER applies anything: apply() does, after the owner approves, and only if
the tree still hashes to what was evaluated. reject() forgets the update
until a newer commit comes. run_due() is the periodic job (at most once per
`every_s`); loop() runs it in a thread for a server.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Callable

import _textio

from . import ManifestError, PluginError
from . import evaluate as ev
from . import install as inst
from . import registry
from .manifest import load as load_manifest

GIT_TIMEOUT_S = 180
MAX_REPO_BYTES = 200 * 1024 * 1024
DEFAULT_EVERY_S = 6 * 3600
MIN_EVERY_S = 60
MAX_COMMITS = 50
PRIVATE_NO_ACCESS = "private_no_access"
GIT_SUFFIX = ".git"
REF_INSTALLED = "refs/plugin/installed"
REF_PENDING = "refs/plugin/pending"
GITHUB_API = "https://api.github.com"

Approve = Callable[[dict], bool]


class RepoError(PluginError):
    """git said no. `kind`: private_no_access | not_found | network | git."""

    def __init__(self, message: str, kind: str = "git"):
        self.kind = kind
        super().__init__(message)


# ------------------------------------------------------------------ paths
def repos_dir() -> Path:
    return registry.plugins_dir() / "_repos"


def repo_path(plugin_id: str) -> Path:
    registry.plugin_dir(plugin_id)   # validates the id
    return repos_dir() / f"{plugin_id}{GIT_SUFFIX}"


def updates_path() -> Path:
    return registry.plugins_dir() / "_updates.json"


def stamp_path() -> Path:
    return registry.plugins_dir() / "_repo_check.json"


# ------------------------------------------------------------------ sources
def is_git_source(source: str | Path) -> bool:
    """A source install() should clone: `git+<url>`, a URL or path ending in
    `.git`, or a file:// URL."""
    s = str(source).strip()
    if s.startswith("git+") or s.startswith("file://"):
        return True
    return s.rstrip("/").endswith(GIT_SUFFIX)


def _is_loopback(host: str | None) -> bool:
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def normalize(source: str | Path) -> tuple[str, str]:
    """(git URL, scheme). Refuses anything but https, http and local
    repositories, and any URL with credentials in it."""
    s = str(source).strip()
    if s.startswith("git+"):
        s = s[4:]
    if not s or s.startswith("-") or "::" in s or "\0" in s or "\n" in s:
        raise RepoError(f"{source!r} is not a repository URL")
    if "://" not in s:
        if re.match(r"^[\w.-]+@[\w.-]+:", s):
            raise RepoError("ssh URLs are not supported: use the https URL "
                            "(the brain's token is used for it)")
        p = Path(s).expanduser()
        if not p.exists():
            raise RepoError(f"{source}: no such repository", "not_found")
        return p.resolve().as_uri(), "file"
    u = urllib.parse.urlsplit(s)
    scheme = u.scheme.lower()
    if scheme not in ("https", "http", "file"):
        raise RepoError(f"{scheme}:// is not supported: use an https URL")
    if u.username or u.password or "@" in u.netloc:
        raise RepoError("the URL carries credentials: remove them; a private repository "
                        "is read with the token configured in the brain for its host")
    if scheme != "file" and not u.hostname:
        raise RepoError(f"{source!r} has no host")
    return urllib.parse.urlunsplit((scheme, u.netloc, u.path, u.query, "")), scheme


def _origin(url: str) -> str:
    u = urllib.parse.urlsplit(url)
    return f"{u.scheme.lower()}://{u.netloc.lower()}"


def display_url(url: str) -> str:
    """The URL as it may be shown and stored: never with credentials."""
    u = urllib.parse.urlsplit(url)
    netloc = u.netloc.rsplit("@", 1)[-1]
    return urllib.parse.urlunsplit((u.scheme, netloc, u.path, u.query, ""))


# ------------------------------------------------------------------ the token
def _github_token_and_origin() -> tuple[str, str]:
    """The GitHub token of the trigger settings and the web origin it is for
    (api.github.com -> https://github.com; https://ghe/api/v3 -> https://ghe)."""
    import trigger
    cfg = trigger.load_config()
    tok = trigger.secret(cfg, "github", "token")
    api = str((cfg.get("github") or {}).get("api_url") or GITHUB_API).rstrip("/")
    web = re.sub(r"/api/v3$", "", api.replace("://api.github.com", "://github.com"))
    return tok, _origin(web)


# (url) -> token or "". Replaceable in tests; never returned to a caller.
def _token_for(url: str) -> str:
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("https", "http"):
        return ""
    if u.scheme == "http" and not _is_loopback(u.hostname):
        return ""   # a token never crosses the network in clear text
    try:
        tok, origin = _github_token_and_origin()
    except Exception:
        return ""
    return tok if tok and _origin(url) == origin else ""


TOKEN_FOR: Callable[[str], str] = _token_for


def _auth_header(token: str) -> str:
    raw = base64.b64encode(f"x-access-token:{token}".encode("utf-8")).decode("ascii")
    return f"Authorization: Basic {raw}"


def _secrets_of(token: str) -> list[str]:
    if not token:
        return []
    header = _auth_header(token)
    return [token, header.split(" ", 2)[-1], header]


def redact(text: str, secrets: list[str]) -> str:
    text = text or ""
    for s in sorted({s for s in secrets if s}, key=len, reverse=True):
        text = text.replace(s, "***")
    # whatever git prints of a URL with userinfo
    return re.sub(r"(\w+://)[^/@\s]+@", r"\1***@", text)


# ------------------------------------------------------------------ git
def _git_env(url: str | None, token: str, scheme: str) -> dict[str, str]:
    """A child environment where only the configuration given here applies."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("GIT_") and k not in ("SSH_ASKPASS", "SSH_AUTH_SOCK")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull,
               GIT_NO_REPLACE_OBJECTS="1", GIT_LFS_SKIP_SMUDGE="1")
    cfg = [("protocol.allow", "never"), (f"protocol.{scheme}.allow", "always"),
           ("core.hooksPath", os.devnull), ("core.fsmonitor", "false"),
           ("credential.helper", ""), ("submodule.recurse", "false"),
           ("transfer.fsckObjects", "true"), ("gc.auto", "0"),
           ("http.followRedirects", "initial"), ("core.askPass", "")]
    if token and url:
        cfg.append((f"http.{_origin(url)}/.extraHeader", _auth_header(token)))
    env["GIT_CONFIG_COUNT"] = str(len(cfg))
    for i, (k, v) in enumerate(cfg):
        env[f"GIT_CONFIG_KEY_{i}"] = k
        env[f"GIT_CONFIG_VALUE_{i}"] = v
    return env


_DENIED = ("authentication failed", "could not read username", "could not read password",
           "terminal prompts disabled", "returned error: 401", "returned error: 403",
           "permission denied", "access denied", "invalid username or password",
           "repository not found", "returned error: 404", "403 forbidden")
_NETWORK = ("could not resolve host", "failed to connect", "connection refused",
            "connection timed out", "operation timed out", "network is unreachable",
            "ssl certificate problem")
_LOCAL_MISSING = ("does not appear to be a git repository", "does not exist",
                  "not a git repository")


def classify(stderr: str, scheme: str) -> str:
    low = (stderr or "").lower()
    if scheme in ("https", "http"):
        if any(p in low for p in _DENIED) or re.search(r"repository '[^']*' not found", low):
            return PRIVATE_NO_ACCESS
        if any(p in low for p in _NETWORK):
            return "network"
    if any(p in low for p in _LOCAL_MISSING):
        return "not_found"
    return "git"


def _denied_message(url: str, token: str) -> str:
    host = urllib.parse.urlsplit(url).hostname or url
    why = (f"the token configured for {host} cannot read it" if token else
           f"no token is configured for {host} (the GitHub token in the trigger settings, "
           f"MEMORY_LEDGER_GITHUB_TOKEN)")
    return (f"{display_url(url)}: privado sem acesso (private, no access) — {why}, "
            f"or the repository does not exist")


def git(args: list[str], *, url: str | None = None, scheme: str = "file",
        token: str = "", timeout: float = GIT_TIMEOUT_S) -> str:
    """Run git; stdout on success, RepoError (scrubbed of the token) otherwise."""
    secrets = _secrets_of(token)
    try:
        r = _textio.run_text(["git", *args], env=_git_env(url, token, scheme),
                             stdin=subprocess.DEVNULL, timeout=timeout)
    except FileNotFoundError:
        raise RepoError("git is not installed") from None
    except subprocess.TimeoutExpired:
        raise RepoError(f"git {args[0]} took longer than {int(timeout)} s", "network") from None
    if r.returncode != 0:
        err = redact((r.stderr or r.stdout or "").strip(), secrets)[-1500:]
        kind = classify(err, scheme)
        if kind == PRIVATE_NO_ACCESS and url:
            raise RepoError(_denied_message(url, token), kind)
        raise RepoError(f"git {args[0]} failed: {err}", kind)
    return r.stdout


def _dir_bytes(root: Path) -> int:
    total = 0
    for p in root.rglob("*"):
        if p.is_file() and not p.is_symlink():
            total += p.stat().st_size
    return total


def _check_size(git_dir: Path) -> None:
    if _dir_bytes(git_dir) > MAX_REPO_BYTES:
        raise RepoError(f"the repository is larger than {MAX_REPO_BYTES // (1024 * 1024)} MB")


def clone(url: str, scheme: str, dest: Path, ref: str | None = None) -> str:
    """A bare clone of `ref` (or the default branch) into `dest`, which must not
    exist yet; returns the commit."""
    if dest.exists():
        raise PluginError(f"{dest} already exists")
    token = TOKEN_FOR(url)
    args = ["clone", "--bare", "--no-tags", "--single-branch"]
    if ref:
        _check_ref(ref)
        args += ["--branch", ref]
    git(args + ["--", url, str(dest)], url=url, scheme=scheme, token=token)
    _check_size(dest)
    sha = rev(dest, "HEAD")
    git(["--git-dir", str(dest), "update-ref", REF_INSTALLED, sha])
    return sha


def _check_ref(ref: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}", ref) or ".." in ref:
        raise RepoError(f"{ref!r} is not a branch or tag name")


def rev(git_dir: Path, name: str) -> str:
    return git(["--git-dir", str(git_dir), "rev-parse", "--verify", "--quiet",
                f"{name}^{{commit}}"]).strip()


def fetch(git_dir: Path, url: str, scheme: str, ref: str | None) -> str:
    """`git fetch` the tracked ref; returns the commit it points at now. The
    URL comes from `_state.json`, so a repository config changed behind our
    back cannot redirect the fetch."""
    token = TOKEN_FOR(url)
    if ref:
        _check_ref(ref)
    git(["--git-dir", str(git_dir), "fetch", "--no-tags", "--no-write-fetch-head", "--", url,
         f"+{ref or 'HEAD'}:{REF_PENDING}"], url=url, scheme=scheme, token=token)
    _check_size(git_dir)
    return rev(git_dir, REF_PENDING)


def export(git_dir: Path, sha: str, dest: Path) -> int:
    """The tree at `sha` into the new, empty `dest`, through `git archive` and
    a tar reader that refuses links, special files, unsafe paths and anything
    over install.py's limits. Returns the number of files."""
    if not re.fullmatch(r"[0-9a-f]{40,64}", sha):
        raise RepoError(f"{sha!r} is not a commit id")
    dest.mkdir(parents=True, exist_ok=False)
    tar_path = dest.parent / f".{dest.name}.tar"
    env = _git_env(None, "", "file")
    try:
        with open(tar_path, "wb") as out:
            proc = subprocess.Popen(["git", "--git-dir", str(git_dir), "archive",
                                     "--format=tar", sha], stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, env=env)
            total = 0
            assert proc.stdout is not None
            while True:
                chunk = proc.stdout.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > inst.MAX_BYTES * 2:
                    proc.kill()
                    proc.wait()
                    raise PluginError(f"more than {inst.MAX_BYTES // (1024 * 1024)} MB")
                out.write(chunk)
            err = proc.stderr.read() if proc.stderr else b""
            if proc.wait(timeout=GIT_TIMEOUT_S) != 0:
                raise RepoError("git archive failed: "
                                + err.decode("utf-8", errors="replace").strip()[-500:])
        return _extract_tar(tar_path, dest)
    finally:
        tar_path.unlink(missing_ok=True)


def _extract_tar(tar_path: Path, dest: Path) -> int:
    count = total = 0
    root = dest.resolve()
    with tarfile.open(tar_path, "r:") as tf:
        members = tf.getmembers()
        for m in members:
            rel = inst._safe_member(m.name)
            if m.issym() or m.islnk():
                raise PluginError(f"{m.name} is a symbolic link")
            if not (m.isfile() or m.isdir()):
                raise PluginError(f"{m.name} is not a regular file")
            if m.isfile():
                count += 1
                total += m.size
            if count > inst.MAX_FILES:
                raise PluginError(f"more than {inst.MAX_FILES} files")
            if total > inst.MAX_BYTES:
                raise PluginError(f"more than {inst.MAX_BYTES // (1024 * 1024)} MB")
            target = dest.joinpath(*rel.parts)
            if not str(target.resolve()).startswith(str(root)):
                raise PluginError(f"unsafe path {m.name!r}")
        for m in members:
            target = dest.joinpath(*inst._safe_member(m.name).parts)
            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(m)
            if src is None:
                raise PluginError(f"{m.name} cannot be read")
            with src, open(target, "xb") as out:
                shutil.copyfileobj(src, out)
    return count


# ------------------------------------------------------------------ install
def _staging() -> Path:
    base = registry.staging_dir()
    base.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="git-", dir=base))


def _git_state(plugin_id: str) -> dict:
    st = registry.state(plugin_id) or {}
    g = st.get("git")
    return dict(g) if isinstance(g, dict) else {}


def _set_git_state(plugin_id: str, **fields) -> dict:
    g = _git_state(plugin_id)
    g.update(fields)
    return registry.update_state(plugin_id, git=g)


def _store_repo(git_dir: Path, plugin_id: str) -> Path:
    """Keep the clone for the updates. The previous one is a cache of the
    remote, not the owner's data: it is replaced."""
    target = repo_path(plugin_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        old = target.with_name(f".{target.name}.old-{os.getpid()}-{time.monotonic_ns()}")
        os.replace(target, old)
        shutil.rmtree(old, ignore_errors=True)
    os.replace(git_dir, target)
    return target


def install(source: str | Path, *, ref: str | None = None, approve: Approve | None = None,
            yes: bool = False) -> dict:
    """Clone, evaluate, ask, install (disabled). Returns install.install()'s
    result with `git` = {url, ref, commit}; a refusal by git returns ok False
    with `error_kind` (private_no_access, not_found, network, git)."""
    url, scheme = normalize(source)
    st = _staging()
    try:
        try:
            sha = clone(url, scheme, st / "repo.git", ref)
            export(st / "repo.git", sha, st / "tree")
        except RepoError as e:
            return {"ok": False, "error": str(e), "error_kind": e.kind,
                    "url": display_url(url)}
        res = inst.install(st / "tree", approve=approve, yes=yes)
        res["git"] = {"url": display_url(url), "ref": ref or "", "commit": sha}
        if not res.get("ok"):
            return res
        pid = res["id"]
        _store_repo(st / "repo.git", pid)
        registry.update_state(pid, source=display_url(url), origin="git")
        _set_git_state(pid, url=display_url(url), scheme=scheme, ref=ref or "", commit=sha,
                       installed_at=registry.now(), checked_at="", last_error="",
                       rejected="")
        _drop_update(pid)
        return res
    finally:
        shutil.rmtree(st, ignore_errors=True)


# ------------------------------------------------------------------ updates
def updates() -> dict:
    """Updates waiting for the owner, by plugin id (installed plugins only)."""
    data = registry.read_json(updates_path(), {})
    if not isinstance(data, dict):
        return {}
    installed = registry.states()
    return {k: v for k, v in data.items() if k in installed and isinstance(v, dict)}


def _drop_update(plugin_id: str) -> dict | None:
    with registry.updating(updates_path(), {}) as data:
        return data.pop(plugin_id, None)


def _finding_key(f: dict) -> tuple:
    return (f.get("file"), f.get("kind"), f.get("detail"))


def diff_reports(old: dict | None, new: dict) -> dict:
    """What an update changes, from the two evaluation reports."""
    old = old or {}
    of = {f["path"]: f.get("sha256") for f in old.get("files", [])}
    nf = {f["path"]: f.get("sha256") for f in new.get("files", [])}
    old_keys = {_finding_key(f) for f in old.get("findings", [])}
    new_keys = {_finding_key(f) for f in new.get("findings", [])}
    det = lambda r: {(d["perm"], d.get("scope") or "", d["via"]) for d in r.get("detected", [])}  # noqa: E731
    return {
        "files_added": sorted(set(nf) - set(of)),
        "files_removed": sorted(set(of) - set(nf)),
        "files_changed": sorted(p for p in set(of) & set(nf) if of[p] != nf[p]),
        "new_findings": [f for f in new.get("findings", []) if _finding_key(f) not in old_keys],
        "resolved_findings": len(old_keys - new_keys),
        "permissions_added": sorted(set(new.get("declared", [])) - set(old.get("declared", []))),
        "permissions_removed": sorted(set(old.get("declared", [])) - set(new.get("declared", []))),
        "detected_added": [{"perm": p, "scope": s or None, "via": v}
                           for p, s, v in sorted(det(new) - det(old))],
        "risk_from": old.get("risk"), "risk_to": new.get("risk"),
    }


def _commits(git_dir: Path, old: str, new: str) -> tuple[list[dict], bool]:
    """(commits between the two, oldest last; history rewritten?)."""
    rewritten = False
    rng = f"{old}..{new}"
    try:
        git(["--git-dir", str(git_dir), "merge-base", "--is-ancestor", old, new])
    except RepoError:
        rewritten = True
        rng = new
    out = git(["--git-dir", str(git_dir), "log", f"--max-count={MAX_COMMITS}",
               "--format=%H%x09%an%x09%aI%x09%s", rng])
    commits = []
    for line in out.splitlines():
        parts = line.split("\t", 3)
        if len(parts) == 4:
            commits.append({"sha": parts[0], "author": parts[1][:100], "date": parts[2],
                            "subject": parts[3][:200]})
    return commits, rewritten


def _plugin_root_of(tree: Path, g: dict) -> Path:
    """The plugin's directory in an exported tree: the `subdir` it was
    installed from (a repository of several plugins), else the usual root."""
    sub = (g or {}).get("subdir") or ""
    if sub:
        root = (tree / sub).resolve()
        if not str(root).startswith(str(tree.resolve())) or not root.is_dir():
            raise PluginError(f"the plugin's folder {sub!r} is gone from the repository")
        return root
    return inst._plugin_root(tree)


def _brief(report: dict) -> dict:
    return {k: v for k, v in report.items() if k != "files"} | {"file_count": len(report["files"])}


def check(plugin_id: str) -> dict:
    """Fetch one git plugin; file an update for the owner when its commit
    moved. Never installs anything."""
    g = _git_state(plugin_id)
    if not g.get("url"):
        return {"ok": False, "id": plugin_id, "error": "not installed from a git repository"}
    git_dir = repo_path(plugin_id)
    if not git_dir.is_dir():
        _set_git_state(plugin_id, checked_at=registry.now(),
                       last_error="the local clone is missing: reinstall from the URL")
        return {"ok": False, "id": plugin_id, "error": "the local clone is missing"}
    url, scheme = g["url"], g.get("scheme") or normalize(g["url"])[1]
    try:
        sha = fetch(git_dir, url, scheme, g.get("ref") or None)
    except RepoError as e:
        _set_git_state(plugin_id, checked_at=registry.now(), last_error=str(e),
                       last_error_kind=e.kind)
        return {"ok": False, "id": plugin_id, "error": str(e), "error_kind": e.kind}
    _set_git_state(plugin_id, checked_at=registry.now(), last_error="", last_error_kind="")
    pending = updates().get(plugin_id)
    if sha == g.get("commit"):
        if pending:
            _drop_update(plugin_id)
            _close_inbox(plugin_id, "the repository is back at the installed commit")
        return {"ok": True, "id": plugin_id, "status": "up_to_date", "commit": sha}
    if pending and pending.get("commit") == sha:
        return {"ok": True, "id": plugin_id, "status": "pending", "commit": sha}
    if g.get("rejected") == sha:
        return {"ok": True, "id": plugin_id, "status": "rejected", "commit": sha}
    entry = _evaluate_update(plugin_id, git_dir, g, sha)
    with registry.updating(updates_path(), {}) as data:
        data[plugin_id] = entry
    try:
        INBOX(plugin_id, entry)
    except Exception as e:   # the inbox is best effort; the pending update is not
        entry["inbox_error"] = str(e)[:300]
    return {"ok": True, "id": plugin_id, "status": "update_available", "commit": sha,
            "update": entry}


def _evaluate_update(plugin_id: str, git_dir: Path, g: dict, sha: str) -> dict:
    entry = {"id": plugin_id, "commit": sha, "from_commit": g.get("commit", ""),
             "url": g.get("url", ""), "ref": g.get("ref", ""), "ts": registry.now()}
    try:
        commits, rewritten = _commits(git_dir, g.get("commit", ""), sha)
    except RepoError:
        commits, rewritten = [], True
    entry.update(commits=commits, history_rewritten=rewritten)
    st = _staging()
    try:
        export(git_dir, sha, st / "tree")
        root = _plugin_root_of(st / "tree", g)
        manifest = load_manifest(root)
        if manifest["id"] != plugin_id:
            raise ManifestError(f"the manifest's id is now {manifest['id']!r}, not {plugin_id!r}")
        report = ev.evaluate(root, manifest)
    except PluginError as e:
        entry.update(valid=False, error=str(e)[:2000])
        return entry
    finally:
        shutil.rmtree(st, ignore_errors=True)
    old = ev.read_report(plugin_id)
    entry.update(valid=True, version=report["version"],
                 from_version=(registry.state(plugin_id) or {}).get("version"),
                 sha256=report["sha256"], risk=report["risk"],
                 diff=diff_reports(old, report), report=_brief(report))
    return entry


def check_all() -> dict:
    """check() every plugin installed from git."""
    out = {}
    for pid, st in sorted(registry.states().items()):
        if isinstance(st, dict) and isinstance(st.get("git"), dict) and st["git"].get("url"):
            try:
                out[pid] = check(pid)
            except PluginError as e:
                out[pid] = {"ok": False, "id": pid, "error": str(e)}
    return {"ok": True, "checked": out, "ts": registry.now()}


def run_due(every_s: float = DEFAULT_EVERY_S, *, now: float | None = None,
            force: bool = False) -> dict:
    """The periodic job: check_all() at most once per `every_s`. Does nothing
    while plugins are turned off globally."""
    from .loader import plugins_disabled
    if plugins_disabled():
        return {"ok": True, "skipped": "plugins are turned off"}
    every_s = max(MIN_EVERY_S, float(every_s))
    now = time.time() if now is None else now
    with registry.locked(stamp_path()):
        last = registry.read_json(stamp_path(), {}).get("last_run", 0)
        if not force and isinstance(last, (int, float)) and now - last < every_s:
            return {"ok": True, "skipped": "not due", "next_in_s": int(every_s - (now - last))}
        registry.write_json(stamp_path(), {"last_run": now, "ts": registry.now()})
    return check_all()


def loop(stop_event: threading.Event, every_s: float = DEFAULT_EVERY_S,
         tick_s: float = 300.0) -> None:
    """run_due() until `stop_event` is set: what a server runs in a thread."""
    while not stop_event.is_set():
        try:
            run_due(every_s)
        except Exception:   # a bad pass must not end the job
            pass
        stop_event.wait(tick_s)


# ------------------------------------------------------------------ the owner decides
def apply(plugin_id: str, *, approve: Approve | None = None, yes: bool = False) -> dict:
    """Install the pending update after the owner approves it. The tree is
    exported again from the stored commit and must hash to what was
    evaluated. The plugin comes back `disabled`, like every install."""
    entry = updates().get(plugin_id)
    if not entry:
        raise PluginError(f"no pending update for {plugin_id}")
    if not entry.get("valid"):
        raise PluginError(f"the update of {plugin_id} cannot be installed: {entry.get('error')}")
    git_dir = repo_path(plugin_id)
    st = _staging()
    try:
        export(git_dir, entry["commit"], st / "tree")

        def gate(report: dict) -> bool:
            if report["sha256"] != entry["sha256"]:
                raise PluginError("the update's files are not the ones evaluated; run the "
                                  "check again")
            return yes or (approve is not None and bool(approve(report)))

        res = inst.install(_plugin_root_of(st / "tree", _git_state(plugin_id)), approve=gate)
        if not res.get("ok"):
            return res
        if res["id"] != plugin_id:
            raise PluginError(f"installed {res['id']}, expected {plugin_id}")
        git(["--git-dir", str(git_dir), "update-ref", REF_INSTALLED, entry["commit"]])
        g = _git_state(plugin_id)
        registry.update_state(plugin_id, source=g.get("url", ""), origin="git")
        _set_git_state(plugin_id, commit=entry["commit"], installed_at=registry.now(),
                       rejected="")
        _drop_update(plugin_id)
        _close_inbox(plugin_id, f"atualização aprovada ({entry['commit'][:12]})")
        res["git"] = {"url": g.get("url"), "ref": g.get("ref"), "commit": entry["commit"]}
        return res
    finally:
        shutil.rmtree(st, ignore_errors=True)


def reject(plugin_id: str) -> dict:
    """Turn the pending update down. The same commit is not offered again; a
    newer one is."""
    entry = _drop_update(plugin_id)
    if not entry:
        raise PluginError(f"no pending update for {plugin_id}")
    _set_git_state(plugin_id, rejected=entry.get("commit", ""))
    _close_inbox(plugin_id, f"atualização recusada ({entry.get('commit', '')[:12]})")
    return {"ok": True, "id": plugin_id, "rejected": entry.get("commit")}


def format_update(entry: dict) -> str:
    """The pending update as the owner reads it before approving."""
    lines = [f"Update of {entry['id']}: {entry.get('from_version') or '?'} -> "
             f"{entry.get('version') or '?'}",
             f"Repository: {entry.get('url')}" + (f" ({entry['ref']})" if entry.get("ref") else ""),
             f"Commits: {entry.get('from_commit', '')[:12]} -> {entry.get('commit', '')[:12]}"
             + ("  [history rewritten]" if entry.get("history_rewritten") else "")]
    for c in entry.get("commits", [])[:20]:
        lines.append(f"  {c['sha'][:10]} {c['subject']}")
    if not entry.get("valid"):
        lines.append(f"Cannot be installed: {entry.get('error')}")
        return "\n".join(lines)
    d = entry["diff"]
    lines.append(f"Risk: {str(d.get('risk_from')).upper()} -> {str(d.get('risk_to')).upper()}")
    for label, key in (("Files added", "files_added"), ("Files changed", "files_changed"),
                       ("Files removed", "files_removed"),
                       ("Permissions added", "permissions_added"),
                       ("Permissions removed", "permissions_removed")):
        if d.get(key):
            lines.append(f"{label}: " + ", ".join(d[key][:30]))
    if d.get("detected_added"):
        lines.append("Newly detected in the code: " + ", ".join(
            f"{x['perm']}{':' + x['scope'] if x['scope'] else ''} ({x['via']})"
            for x in d["detected_added"]))
    if d.get("new_findings"):
        lines.append("New findings:")
        for f in d["new_findings"][:30]:
            lines.append(f"  [{f['severity']}] {f['file']}:{f['line']} {f['detail']}")
    lines.append("Nothing is applied until the owner approves.")
    return "\n".join(lines)


# ------------------------------------------------------------------ inbox
def _task_id(plugin_id: str) -> str:
    return "task_plugin-update-" + hashlib.sha256(plugin_id.encode("utf-8")).hexdigest()[:12]


def _graph_inbox(plugin_id: str, entry: dict) -> dict | None:
    """One open task per plugin: `Plugin X tem atualização`, refreshed when a
    newer commit arrives."""
    import graph
    nid = _task_id(plugin_id)
    risk = (entry.get("risk") or "?").upper() if entry.get("valid") else "INVÁLIDA"
    title = (f"Plugin {plugin_id} tem atualização ({entry.get('from_version') or '?'} → "
             f"{entry.get('version') or '?'}, risco {risk})")
    d = entry.get("diff") or {}
    body = (f"O repositório do plugin {plugin_id} ({entry.get('url')}) mudou: "
            f"{entry.get('from_commit', '')[:12]} → {entry.get('commit', '')[:12]}, "
            f"{len(entry.get('commits') or [])} commit(s)"
            + (" (histórico reescrito)" if entry.get("history_rewritten") else "") + ".\n\n"
            + (f"Achados novos: {len(d.get('new_findings') or [])}; permissões novas: "
               f"{', '.join(d.get('permissions_added') or []) or 'nenhuma'}.\n\n"
               if entry.get("valid") else f"A atualização é inválida: {entry.get('error')}\n\n")
            + "Nada foi aplicado. Ver: python3 scripts/plugin.py repo updates\n"
            + f"Aprovar: python3 scripts/plugin.py repo apply {plugin_id}\n"
            + f"Recusar: python3 scripts/plugin.py repo reject {plugin_id}")
    props = {"plugin": plugin_id, "plugin_update": entry.get("commit"), "source": "plugins"}
    con = graph.connect()
    try:
        row = con.execute("SELECT status FROM nodes WHERE id=?", (nid,)).fetchone()
        if row is not None:
            return graph.api_update_node(con, nid, title=title, body=body, status="open",
                                         props_patch=props)
        return graph.api_create_node(con, "task", title, body, props, "open", node_id=nid)
    finally:
        con.close()


def _graph_inbox_close(plugin_id: str, note: str) -> dict | None:
    import graph
    nid = _task_id(plugin_id)
    con = graph.connect()
    try:
        row = con.execute("SELECT status FROM nodes WHERE id=?", (nid,)).fetchone()
        if row is None or row[0] == "done":
            return None
        return graph.api_complete(con, nid, note)
    finally:
        con.close()


INBOX: Callable[[str, dict], object] = _graph_inbox
INBOX_CLOSE: Callable[[str, str], object] = _graph_inbox_close


def _close_inbox(plugin_id: str, note: str) -> None:
    try:
        INBOX_CLOSE(plugin_id, note)
    except Exception:
        pass
