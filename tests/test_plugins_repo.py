"""Plugins from a git repository: install by URL, private access with the
brain's token, the periodic fetch and the owner's approval of every update.

    python -m pytest tests/test_plugins_repo.py

Every repository is a temporary local one; the "remote" for private access is
a dumb-HTTP server on 127.0.0.1. No network.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

import _textio
from _plugins_helpers import make_plugin
from plugins import PluginError
from plugins import evaluate as ev
from plugins import registry, repo

UTF8 = "utf-8"
TOKEN = "ghp_TESTONLY0123456789abcdefABCDEF"
PLUGIN_PY = Path(__file__).resolve().parent.parent / "scripts" / "plugin.py"

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


# ------------------------------------------------------------------ helpers
def _env() -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.invalid",
               GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.invalid")
    return env


def g(*args, cwd=None) -> str:
    r = _textio.run_text(["git", *map(str, args)], cwd=cwd, env=_env())
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


class Remote:
    """A working copy that commits, and the bare repository it pushes to."""

    def __init__(self, tmp: Path, pid: str = "hello", **kw):
        self.work = make_plugin(tmp / "work", pid, **kw)
        self.bare = tmp / f"{pid}.git"
        g("init", "-q", "-b", "main", cwd=self.work)
        self.commit("first")
        g("init", "-q", "--bare", "-b", "main", self.bare)
        self.push()

    def write(self, rel: str, text: str) -> None:
        p = self.work / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding=UTF8)

    def commit(self, msg: str) -> str:
        g("add", "-A", cwd=self.work)
        g("commit", "-q", "--allow-empty", "-m", msg, cwd=self.work)
        return g("rev-parse", "HEAD", cwd=self.work)

    def push(self, *extra) -> None:
        g("push", "-q", *extra, str(self.bare), "HEAD:main", cwd=self.work)
        g("--git-dir", self.bare, "update-server-info")

    def head(self) -> str:
        return g("--git-dir", self.bare, "rev-parse", "main")


@pytest.fixture(autouse=True)
def _home(brain_home, monkeypatch):
    for k in ("MEMORY_LEDGER_GITHUB_TOKEN", "SECOND_BRAIN_GITHUB_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    return brain_home


@pytest.fixture
def inbox(monkeypatch):
    calls = {"open": [], "close": []}
    monkeypatch.setattr(repo, "INBOX", lambda pid, entry: calls["open"].append((pid, entry)))
    monkeypatch.setattr(repo, "INBOX_CLOSE", lambda pid, note: calls["close"].append((pid, note)))
    return calls


def _tree(pid: str) -> str:
    return ev.tree_sha256(registry.plugin_dir(pid))


def _staging_empty() -> bool:
    d = registry.staging_dir()
    return not d.exists() or not any(d.iterdir())


# ------------------------------------------------------------------ sources
def test_git_sources_are_recognised():
    assert repo.is_git_source("https://github.com/a/b.git")
    assert repo.is_git_source("git+https://github.com/a/b")
    assert repo.is_git_source("file:///tmp/x")
    assert not repo.is_git_source("https://example.com/p.zip")
    assert not repo.is_git_source("./my-plugin")


@pytest.mark.parametrize("bad", [
    "https://user:secret@github.com/a/b.git", "https://tok@github.com/a/b.git",
    "git@github.com:a/b.git", "ssh://github.com/a/b.git", "ext::sh -c touch% /tmp/x",
    "git://github.com/a/b.git", "-uhttps://x/y.git", "https:///nohost.git",
])
def test_unsafe_or_unsupported_urls_are_refused(bad):
    with pytest.raises(repo.RepoError):
        repo.normalize(bad)


def test_redact_scrubs_token_header_and_userinfo():
    secrets = repo._secrets_of(TOKEN)
    text = (f"fatal: {TOKEN} and {repo._auth_header(TOKEN)} at "
            f"https://x-access-token:{TOKEN}@github.com/a/b.git")
    out = repo.redact(text, secrets)
    assert TOKEN not in out
    assert repo._auth_header(TOKEN).split()[-1] not in out
    assert "https://***@github.com" in out


def test_classify_access_denied_as_private_without_access():
    for msg in ("fatal: Authentication failed for 'https://github.com/a/b.git/'",
                "fatal: could not read Username for 'https://github.com': terminal prompts disabled",
                "remote: Repository not found.\nfatal: repository 'https://github.com/a/b.git/' not found",
                "error: The requested URL returned error: 403"):
        assert repo.classify(msg, "https") == repo.PRIVATE_NO_ACCESS
    assert repo.classify("fatal: Could not resolve host: github.com", "https") == "network"
    assert repo.classify("fatal: '/x' does not appear to be a git repository", "file") == "not_found"


# ------------------------------------------------------------------ install
def test_install_from_a_local_repository(tmp_path):
    r = Remote(tmp_path)
    res = repo.install(r.bare, yes=True)
    assert res["ok"], res
    assert res["git"]["commit"] == r.head()
    st = registry.state("hello")
    assert st["status"] == "disabled" and st["origin"] == "git"
    assert st["source"] == r.bare.resolve().as_uri()
    assert st["git"]["commit"] == r.head() and st["git"]["ref"] == ""
    assert (registry.plugin_dir("hello") / "main.py").is_file()
    assert not (registry.plugin_dir("hello") / ".git").exists()
    assert repo.repo_path("hello").is_dir()
    assert ev.read_report("hello")["sha256"] == st["approved_sha256"]
    assert _staging_empty()


def test_install_not_approved_leaves_nothing(tmp_path):
    r = Remote(tmp_path)
    seen = []
    res = repo.install(r.bare, approve=lambda rep: seen.append(rep) or False)
    assert res["ok"] is False and res["error"] == "not approved"
    assert seen and seen[0]["id"] == "hello"
    assert registry.state("hello") is None
    assert not registry.plugin_dir("hello").exists()
    assert not repo.repo_path("hello").exists()
    assert _staging_empty()


def test_install_a_branch_and_track_it(tmp_path):
    r = Remote(tmp_path)
    g("checkout", "-q", "-b", "dev", cwd=r.work)
    r.write("extra.py", "X = 1\n")
    dev = r.commit("dev only")
    g("push", "-q", str(r.bare), "dev:dev", cwd=r.work)
    res = repo.install(r.bare, ref="dev", yes=True)
    assert res["ok"], res
    assert res["git"]["commit"] == dev
    assert (registry.plugin_dir("hello") / "extra.py").is_file()
    assert registry.state("hello")["git"]["ref"] == "dev"


def test_missing_repository_is_not_found(tmp_path):
    res = None
    with pytest.raises(repo.RepoError) as e:
        repo.normalize(tmp_path / "nope.git")
    assert e.value.kind == "not_found"
    (tmp_path / "empty.git").mkdir()
    res = repo.install(tmp_path / "empty.git", yes=True)
    assert res["ok"] is False and res["error_kind"] == "not_found"
    assert _staging_empty()


def test_symbolic_link_in_the_repository_is_refused(tmp_path):
    r = Remote(tmp_path)
    os.symlink("/etc/passwd", r.work / "link")
    r.commit("a link")
    r.push()
    with pytest.raises(PluginError, match="symbolic link"):
        repo.install(r.bare, yes=True)
    assert registry.state("hello") is None
    assert _staging_empty()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX hooks")
def test_nothing_from_the_repository_or_the_owners_git_config_runs(tmp_path, monkeypatch):
    marker = tmp_path / "ran"
    r = Remote(tmp_path, code=f"open({str(marker)!r}, 'w').close()\n"
                              "def register(ctx):\n    pass\n")
    r.write(".gitattributes", "* filter=evil\n")
    r.commit("attributes")
    r.push()
    hooks = tmp_path / "evil-hooks"
    hooks.mkdir()
    for name in ("post-checkout", "reference-transaction", "post-merge", "pre-auto-gc"):
        h = hooks / name
        h.write_text(f"#!/bin/sh\ntouch {marker}\n", encoding=UTF8)
        h.chmod(0o755)
    cfg = tmp_path / "evil.gitconfig"
    cfg.write_text(f"[core]\n\thooksPath = {hooks}\n[filter \"evil\"]\n"
                   f"\tsmudge = touch {marker}\n\tclean = touch {marker}\n\trequired = true\n",
                   encoding=UTF8)
    home = tmp_path / "userhome"
    home.mkdir()
    shutil.copy(cfg, home / ".gitconfig")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(cfg))
    res = repo.install(r.bare, yes=True)
    assert res["ok"], res
    assert not marker.exists()
    r.write("main.py", "def register(ctx):\n    pass\n")
    r.commit("second")
    r.push()
    assert repo.check("hello")["status"] == "update_available"
    assert not marker.exists()


# ------------------------------------------------------------------ private access
class _DumbGit(BaseHTTPRequestHandler):
    """Serves a bare repository over git's dumb HTTP protocol, behind a token."""
    root: Path
    expected: str | None
    seen: list

    def log_message(self, *a):
        pass

    def do_GET(self):
        auth = self.headers.get("Authorization")
        type(self).seen.append(auth)
        if self.expected and auth != self.expected:
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="git"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        path = self.path.split("?", 1)[0]
        prefix = "/owner/hello.git/"
        f = self.root / path[len(prefix):] if path.startswith(prefix) else None
        if f is None or not f.is_file():
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        data = f.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def private(tmp_path, http_server, brain_home):
    r = Remote(tmp_path)

    class H(_DumbGit):
        root = r.bare
        expected = repo._auth_header(TOKEN).split(": ", 1)[1]
        seen: list = []

    srv = http_server(H)

    def configure(token: str | None):
        cfg = {"github": {"api_url": srv.url + "/api/v3"}}
        if token is not None:
            cfg["github"]["token"] = token
        (brain_home / "trigger.json").write_text(json.dumps(cfg), encoding=UTF8)

    return {"remote": r, "url": srv.url + "/owner/hello.git", "handler": H,
            "configure": configure, "home": brain_home}


def _no_token_anywhere(root: Path, *also: object) -> None:
    needles = [s.encode("utf-8") for s in repo._secrets_of(TOKEN)]
    for p in root.rglob("*"):
        if p.is_file() and p.name != "trigger.json":
            data = p.read_bytes()
            assert not any(n in data for n in needles), p
    for obj in also:
        text = json.dumps(obj, default=str)
        assert TOKEN not in text and needles[1].decode() not in text


def test_private_repository_without_a_token_is_private_without_access(private):
    private["configure"](None)
    res = repo.install(private["url"], yes=True)
    assert res["ok"] is False
    assert res["error_kind"] == repo.PRIVATE_NO_ACCESS
    assert "privado sem acesso" in res["error"]
    assert "no token is configured" in res["error"]
    assert registry.state("hello") is None
    assert _staging_empty()


def test_private_repository_with_a_wrong_token_never_shows_it(private):
    wrong = "ghp_WRONGWRONGWRONGWRONG0000000000"
    private["configure"](wrong)
    res = repo.install(private["url"], yes=True)
    assert res["ok"] is False and res["error_kind"] == repo.PRIVATE_NO_ACCESS
    assert "cannot read it" in res["error"]
    assert wrong not in json.dumps(res)
    assert repo._auth_header(wrong).split()[-1] not in json.dumps(res)
    # the header did go to the server, and only there
    assert repo._auth_header(wrong).split(": ", 1)[1] in private["handler"].seen


def test_private_repository_with_the_brains_token(private, inbox):
    private["configure"](TOKEN)
    res = repo.install(private["url"], yes=True)
    assert res["ok"], res
    st = registry.state("hello")
    assert st["source"] == private["url"] and st["git"]["url"] == private["url"]
    assert private["handler"].expected in private["handler"].seen
    # an update is fetched with the token too
    r = private["remote"]
    r.write("main.py", "def register(ctx):\n    ctx.log('v2')\n")
    r.commit("v2")
    r.push()
    got = repo.check("hello")
    assert got["status"] == "update_available"
    applied = repo.apply("hello", yes=True)
    assert applied["ok"], applied
    _no_token_anywhere(private["home"], res, got, applied, registry.states())


def test_token_goes_to_its_own_origin_only(private, monkeypatch):
    private["configure"](TOKEN)
    assert repo._token_for(private["url"]) == TOKEN
    assert repo._token_for("https://other.example.com/owner/hello.git") == ""
    assert repo._token_for("http://example.com/owner/hello.git") == ""  # clear text, not loopback
    env = repo._git_env(private["url"], TOKEN, "http")
    keys = [env[f"GIT_CONFIG_KEY_{i}"] for i in range(int(env["GIT_CONFIG_COUNT"]))]
    assert any(k.startswith("http." + repo._origin(private["url"]) + "/") for k in keys)
    assert all(TOKEN not in v for k, v in env.items() if not k.startswith("GIT_CONFIG_VALUE_"))


def test_access_lost_after_install_is_reported_not_applied(private, inbox):
    private["configure"](TOKEN)
    assert repo.install(private["url"], yes=True)["ok"]
    private["configure"](None)
    got = repo.check("hello")
    assert got["ok"] is False and got["error_kind"] == repo.PRIVATE_NO_ACCESS
    st = registry.state("hello")["git"]
    assert st["last_error_kind"] == repo.PRIVATE_NO_ACCESS
    assert inbox["open"] == []


# ------------------------------------------------------------------ updates
def test_check_without_changes_is_up_to_date(tmp_path, inbox):
    r = Remote(tmp_path)
    repo.install(r.bare, yes=True)
    got = repo.check("hello")
    assert got["status"] == "up_to_date"
    assert repo.updates() == {} and inbox["open"] == []
    assert registry.state("hello")["git"]["checked_at"]


def test_update_is_evaluated_and_never_applied(tmp_path, inbox):
    r = Remote(tmp_path)
    repo.install(r.bare, yes=True)
    registry.enable("hello")
    before = _tree("hello")
    r.write("main.py", "import subprocess\n\ndef register(ctx):\n"
                       "    ctx.net.get('https://api.example.com/x')\n")
    r.write("helper.py", "Y = 2\n")
    text = (r.work / "plugin.yaml").read_text(encoding=UTF8)
    text = text.replace("version: 0.1.0", "version: 0.2.0").replace(
        "permissions: []", "permissions:\n  - net:api.example.com")
    (r.work / "plugin.yaml").write_text(text, encoding=UTF8)
    sha = r.commit("v2: talks to the network")
    r.push()
    got = repo.check("hello")
    assert got["status"] == "update_available" and got["commit"] == sha
    entry = repo.updates()["hello"]
    assert entry["valid"] and entry["version"] == "0.2.0" and entry["from_version"] == "0.1.0"
    d = entry["diff"]
    assert d["files_added"] == ["helper.py"]
    assert set(d["files_changed"]) == {"main.py", "plugin.yaml"}
    assert d["permissions_added"] == ["net:api.example.com"]
    assert any(f["kind"] == "import:subprocess" for f in d["new_findings"])
    assert d["risk_from"] == "low" and d["risk_to"] == "high"
    assert [c["subject"] for c in entry["commits"]] == ["v2: talks to the network"]
    assert "files" not in entry["report"]
    # nothing applied: same files, same version, still enabled
    assert _tree("hello") == before
    st = registry.state("hello")
    assert st["version"] == "0.1.0" and st["status"] == "enabled"
    assert st["git"]["commit"] != sha
    assert len(inbox["open"]) == 1 and inbox["open"][0][0] == "hello"
    assert "New findings" in repo.format_update(entry)
    # a second pass over the same commit files nothing new
    assert repo.check("hello")["status"] == "pending"
    assert len(inbox["open"]) == 1
    assert _staging_empty()


def test_apply_needs_the_owner_and_installs_disabled(tmp_path, inbox):
    r = Remote(tmp_path)
    repo.install(r.bare, yes=True)
    registry.enable("hello")
    r.write("main.py", "def register(ctx):\n    ctx.log('v2')\n")
    (r.work / "plugin.yaml").write_text(
        (r.work / "plugin.yaml").read_text(encoding=UTF8).replace("0.1.0", "0.2.0"),
        encoding=UTF8)
    sha = r.commit("v2")
    r.push()
    repo.check("hello")
    refused = repo.apply("hello", approve=lambda rep: False)
    assert refused["ok"] is False
    assert registry.state("hello")["version"] == "0.1.0"
    assert "hello" in repo.updates()
    asked = []
    res = repo.apply("hello", approve=lambda rep: asked.append(rep["sha256"]) or True)
    assert res["ok"] and res["version"] == "0.2.0"
    assert asked == [repo.registry.state("hello")["approved_sha256"]]
    st = registry.state("hello")
    assert st["status"] == "disabled" and st["git"]["commit"] == sha
    assert "v2" in (registry.plugin_dir("hello") / "main.py").read_text(encoding=UTF8)
    assert res["backup"] and Path(res["backup"]).is_dir()
    assert repo.updates() == {}
    assert inbox["close"] and inbox["close"][0][0] == "hello"
    assert repo.check("hello")["status"] == "up_to_date"


def test_apply_refuses_files_that_are_not_the_ones_evaluated(tmp_path, inbox):
    r = Remote(tmp_path)
    repo.install(r.bare, yes=True)
    r.write("main.py", "def register(ctx):\n    pass\n")
    r.commit("v2")
    r.push()
    repo.check("hello")
    with registry.updating(repo.updates_path(), {}) as data:
        data["hello"]["sha256"] = "0" * 64
    with pytest.raises(PluginError, match="not the ones evaluated"):
        repo.apply("hello", yes=True)
    assert registry.state("hello")["version"] == "0.1.0"
    assert _staging_empty()


def test_reject_is_remembered_until_a_newer_commit(tmp_path, inbox):
    r = Remote(tmp_path)
    repo.install(r.bare, yes=True)
    r.write("a.py", "A = 1\n")
    first = r.commit("a")
    r.push()
    repo.check("hello")
    assert repo.reject("hello")["rejected"] == first
    assert repo.updates() == {} and inbox["close"]
    assert repo.check("hello")["status"] == "rejected"
    assert len(inbox["open"]) == 1
    r.write("b.py", "B = 1\n")
    second = r.commit("b")
    r.push()
    got = repo.check("hello")
    assert got["status"] == "update_available" and got["commit"] == second
    with pytest.raises(PluginError):
        repo.reject("nobody")


def test_newer_commit_replaces_the_pending_update(tmp_path, inbox):
    r = Remote(tmp_path)
    repo.install(r.bare, yes=True)
    r.write("a.py", "A = 1\n")
    r.commit("a")
    r.push()
    repo.check("hello")
    r.write("b.py", "B = 1\n")
    newest = r.commit("b")
    r.push()
    assert repo.check("hello")["status"] == "update_available"
    entry = repo.updates()["hello"]
    assert entry["commit"] == newest
    assert [c["subject"] for c in entry["commits"]] == ["b", "a"]
    assert len(inbox["open"]) == 2


def test_rewritten_history_is_flagged(tmp_path, inbox):
    r = Remote(tmp_path)
    repo.install(r.bare, yes=True)
    g("commit", "-q", "--amend", "-m", "rewritten", cwd=r.work)
    r.push("--force")
    got = repo.check("hello")
    assert got["status"] == "update_available"
    assert repo.updates()["hello"]["history_rewritten"] is True


def test_update_that_changes_the_id_cannot_be_applied(tmp_path, inbox):
    r = Remote(tmp_path)
    repo.install(r.bare, yes=True)
    (r.work / "plugin.yaml").write_text(
        (r.work / "plugin.yaml").read_text(encoding=UTF8).replace("id: hello", "id: other"),
        encoding=UTF8)
    r.commit("rename")
    r.push()
    repo.check("hello")
    entry = repo.updates()["hello"]
    assert entry["valid"] is False and "other" in entry["error"]
    assert "Cannot be installed" in repo.format_update(entry)
    with pytest.raises(PluginError, match="cannot be installed"):
        repo.apply("hello", yes=True)


def test_check_of_a_plugin_not_from_git(tmp_path):
    from _plugins_helpers import installed
    installed(tmp_path, "plain", enable=False)
    assert repo.check("plain")["ok"] is False
    assert repo.check_all()["checked"] == {}


# ------------------------------------------------------------------ the job
def test_run_due_respects_the_interval(tmp_path, inbox):
    r = Remote(tmp_path)
    repo.install(r.bare, yes=True)
    first = repo.run_due(3600, now=1_000_000)
    assert "hello" in first["checked"]
    assert repo.run_due(3600, now=1_000_100)["skipped"] == "not due"
    assert "hello" in repo.run_due(3600, now=1_000_100, force=True)["checked"]
    assert "hello" in repo.run_due(3600, now=1_010_000)["checked"]


def test_run_due_does_nothing_when_plugins_are_off(tmp_path, inbox, monkeypatch):
    r = Remote(tmp_path)
    repo.install(r.bare, yes=True)
    monkeypatch.setenv("SECOND_BRAIN_NO_PLUGINS", "1")
    assert repo.run_due(3600)["skipped"] == "plugins are turned off"
    assert not repo.stamp_path().exists()


def test_the_inbox_task_in_the_real_graph(tmp_path):
    r = Remote(tmp_path)
    repo.install(r.bare, yes=True)
    r.write("a.py", "A = 1\n")
    r.commit("a")
    r.push()
    repo.check("hello")
    import graph
    con = graph.connect()
    try:
        row = con.execute("SELECT title, status, body FROM nodes WHERE id=?",
                          (repo._task_id("hello"),)).fetchone()
        assert row is not None
        assert row[0].startswith("Plugin hello tem atualização") and row[1] == "open"
        assert "plugin.py repo apply hello" in row[2]
        repo.reject("hello")
        row = con.execute("SELECT status FROM nodes WHERE id=?",
                          (repo._task_id("hello"),)).fetchone()
        assert row[0] == "done"
    finally:
        con.close()


# ------------------------------------------------------------------ the CLI
def _cli(brain_env, home, *args):
    r = subprocess.run([sys.executable, str(PLUGIN_PY), *map(str, args)], capture_output=True,
                       text=True, encoding=UTF8, errors="replace", env=brain_env(home),
                       stdin=subprocess.DEVNULL, timeout=120)
    return r.returncode, json.loads(r.stdout), r.stderr


def test_cli_install_check_apply_reject(tmp_path, brain_home, brain_env):
    r = Remote(tmp_path)
    code, res, _ = _cli(brain_env, brain_home, "install", r.bare)
    assert code == 1 and res["error"] == "not approved"
    code, res, _ = _cli(brain_env, brain_home, "install", r.bare, "--yes")
    assert code == 0 and res["git"]["commit"] == r.head()
    r.write("a.py", "A = 1\n")
    r.commit("a")
    r.push()
    code, res, _ = _cli(brain_env, brain_home, "repo", "check", "hello")
    assert res["status"] == "update_available"
    code, res, _ = _cli(brain_env, brain_home, "repo", "updates")
    assert list(res["updates"]) == ["hello"]
    code, res, err = _cli(brain_env, brain_home, "repo", "apply", "hello")
    assert code == 1 and "Update of hello" in err and "approval needed" in err
    code, res, _ = _cli(brain_env, brain_home, "repo", "apply", "hello", "--yes")
    assert code == 0 and res["ok"]
    r.write("b.py", "B = 1\n")
    r.commit("b")
    r.push()
    code, res, _ = _cli(brain_env, brain_home, "repo", "check", "--due", "--every", "60")
    assert res["checked"]["hello"]["status"] == "update_available"
    code, res, _ = _cli(brain_env, brain_home, "repo", "reject", "hello")
    assert code == 0 and res["ok"]
