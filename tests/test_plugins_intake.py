"""Install intake: several plugins in one source, the contract, picking, and
the sha256 that binds an approval to what was reviewed.

    python -m pytest tests/test_plugins_intake.py
"""

from __future__ import annotations

import shutil

import pytest

from _plugins_helpers import UTF8, make_plugin, zip_dir
from plugins import PluginError, intake, registry, repo
from test_plugins_repo import Remote, g

BAD_ENTRY = "def nope():\n    pass\n"


@pytest.fixture(autouse=True)
def _home(brain_home):
    return brain_home


def _multi(tmp, ids=("alpha", "beta"), **kw):
    root = tmp / "mono"
    for pid in ids:
        make_plugin(root / "plugins", pid, **kw)
    return root


def _by_id(res):
    return {c["id"]: c for c in res["candidates"]}


def _check(cand, cid):
    return next(c for c in cand["checks"] if c["id"] == cid)


def test_zip_with_several_plugins_lists_each(tmp_path):
    z = zip_dir(_multi(tmp_path), tmp_path / "m.zip", prefix="mono-main/")
    res = intake.open_session(z, kind="zip")
    assert res["ok"] and res["kind"] == "zip"
    cands = _by_id(res)
    assert set(cands) == {"alpha", "beta"}
    assert cands["alpha"]["subdir"].endswith("alpha") and not cands["alpha"]["blocked"]
    assert registry.state("alpha") is None          # nothing installed by evaluating


def test_only_the_picked_plugin_is_installed_disabled(tmp_path):
    res = intake.open_session(zip_dir(_multi(tmp_path), tmp_path / "m.zip"), kind="zip")
    pick = {"id": "beta", "sha256": _by_id(res)["beta"]["report"]["sha256"]}
    out = intake.install_session(res["session"], [pick])
    assert out["ok"] and out["results"][0]["status"] == "disabled"
    assert registry.state("beta")["status"] == "disabled"
    assert registry.state("alpha") is None


def test_wrong_sha_is_refused(tmp_path):
    res = intake.open_session(zip_dir(_multi(tmp_path, ("alpha",)), tmp_path / "m.zip"), kind="zip")
    out = intake.install_session(res["session"], [{"id": "alpha", "sha256": "0" * 64}])
    assert not out["ok"] and "reviewed" in out["results"][0]["error"]
    assert registry.state("alpha") is None


def test_contract_blocks_missing_register_and_syntax_errors(tmp_path):
    make_plugin(tmp_path / "s", "noreg", code=BAD_ENTRY)
    make_plugin(tmp_path / "s", "broken", code="def register(ctx:\n")
    res = intake.open_session(zip_dir(tmp_path / "s", tmp_path / "s.zip"), kind="zip")
    c = _by_id(res)
    assert c["noreg"]["blocked"] and not _check(c["noreg"], "entry")["ok"]
    assert c["broken"]["blocked"] and not _check(c["broken"], "python")["ok"]
    out = intake.install_session(res["session"],
                                 [{"id": "noreg", "sha256": c["noreg"]["report"]["sha256"]}])
    assert not out["ok"] and "contract" in out["results"][0]["error"]


def test_invalid_manifest_is_listed_but_not_installable(tmp_path):
    make_plugin(tmp_path / "s", "good")
    bad = tmp_path / "s" / "bad"
    bad.mkdir()
    (bad / "plugin.yaml").write_text("id: Bad Id\nversion: 1\n", encoding=UTF8)
    res = intake.open_session(zip_dir(tmp_path / "s", tmp_path / "s.zip"), kind="zip")
    cands = res["candidates"]
    assert len(cands) == 2 and sum(c["blocked"] for c in cands) == 1
    assert next(c for c in cands if not c["valid"])["error"]


def test_duplicate_ids_in_one_source_block_both(tmp_path):
    make_plugin(tmp_path / "s" / "a", "same")
    make_plugin(tmp_path / "s" / "b", "same")
    res = intake.open_session(zip_dir(tmp_path / "s", tmp_path / "s.zip"), kind="zip")
    assert all(c["blocked"] and not _check(c, "unique-id")["ok"] for c in res["candidates"])


def test_warnings_do_not_block(tmp_path):
    res = intake.open_session(zip_dir(_multi(tmp_path, ("alpha",)), tmp_path / "m.zip"), kind="zip")
    c = res["candidates"][0]
    assert not _check(c, "brain-manifest")["ok"] and _check(c, "brain-manifest")["level"] == "warning"
    assert not c["blocked"]


def test_paths_on_the_server_are_refused(tmp_path):
    with pytest.raises(PluginError):
        intake.open_session(str(tmp_path))


def test_unknown_session_and_expiry(tmp_path):
    with pytest.raises(PluginError):
        intake.install_session("x" * 24, [{"id": "a", "sha256": "b"}])
    res = intake.open_session(zip_dir(_multi(tmp_path, ("alpha",)), tmp_path / "m.zip"), kind="zip")
    assert intake.purge_expired(now=9e12) == 1
    with pytest.raises(PluginError):
        intake.close_session(res["session"])


def test_update_reports_action_and_version_warning(tmp_path):
    src = make_plugin(tmp_path / "old", "alpha", version="0.2.0")
    from plugins import install
    assert install.install(src, yes=True)["ok"]
    make_plugin(tmp_path / "s", "alpha", version="0.1.0")
    res = intake.open_session(zip_dir(tmp_path / "s", tmp_path / "s.zip"), kind="zip")
    c = res["candidates"][0]
    assert c["action"] == "downgrade" and c["installed"]["version"] == "0.2.0"
    assert not _check(c, "version")["ok"]


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_git_repo_with_two_plugins_installs_picked_and_tracks_updates(tmp_path):
    r = Remote(tmp_path, "alpha")
    # turn the working copy into a repository of plugins: alpha/ and beta/
    g("rm", "-q", "-r", "--cached", ".", cwd=r.work)
    for item in list(r.work.iterdir()):
        if item.name != ".git":
            (shutil.rmtree if item.is_dir() else lambda x: x.unlink())(item)
    make_plugin(r.work / "plugins", "alpha")
    make_plugin(r.work / "plugins", "beta")
    r.commit("a monorepo")
    r.push("-f")
    res = intake.open_session(str(r.bare), kind="git")
    assert res["ok"], res
    cands = _by_id(res)
    assert set(cands) == {"alpha", "beta"}
    sha = cands["beta"]["report"]["sha256"]
    out = intake.install_session(res["session"], [{"id": "beta", "sha256": sha}])
    assert out["ok"], out
    gs = registry.state("beta")["git"]
    assert gs["subdir"].endswith("beta") and gs["commit"] == res["commit"]
    # an update to beta inside the repo is found and installable
    r.write("plugins/beta/main.py", "def register(ctx):\n    ctx.log('v2')\n")
    r.commit("beta v2")
    r.push()
    chk = repo.check("beta")
    assert chk["status"] == "update_available", chk
    assert repo.apply("beta", yes=True)["ok"]
