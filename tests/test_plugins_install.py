"""Install: sources, limits, approval, update, rollback, uninstall.

    python -m pytest tests/test_plugins_install.py
"""

from __future__ import annotations

import os
import zipfile

import pytest

from _plugins_helpers import UTF8, make_plugin, zip_dir
from plugins import ManifestError, PluginError
from plugins import evaluate as ev
from plugins import install, permissions, registry


@pytest.fixture(autouse=True)
def _home(brain_home):
    return brain_home


def _add(zf, name, data):
    """A regular-file member (writestr(str) alone leaves no file-type bits)."""
    info = zipfile.ZipInfo(name)
    info.external_attr = 0o100644 << 16
    zf.writestr(info, data)


def test_install_from_directory_is_disabled_and_hashed(tmp_path):
    src = make_plugin(tmp_path, "hello", perms=["task.write"])
    res = install.install(src, yes=True)
    assert res["ok"] and res["status"] == "disabled" and res["updated_from"] is None
    st = registry.state("hello")
    assert st["status"] == "disabled" and st["version"] == "0.1.0"
    assert st["approved_sha256"] == ev.tree_sha256(registry.plugin_dir("hello"))
    assert ev.read_report("hello")["sha256"] == st["approved_sha256"]
    assert src.exists()  # the source is copied, not moved


def test_install_from_zip_flat_and_github_style(tmp_path):
    src = make_plugin(tmp_path / "s", "flat")
    assert install.install(zip_dir(src, tmp_path / "flat.zip"), yes=True)["ok"]
    src2 = make_plugin(tmp_path / "s", "nested")
    z = zip_dir(src2, tmp_path / "nested.zip", prefix="nested-main/")
    assert install.install(z, yes=True)["id"] == "nested"


def test_not_approved_installs_nothing(tmp_path):
    src = make_plugin(tmp_path, "hello")
    seen = []
    res = install.install(src, approve=lambda r: seen.append(r) or False)
    assert res == {"ok": False, "id": "hello", "error": "not approved", "report": seen[0]}
    assert registry.state("hello") is None
    assert not registry.plugin_dir("hello").exists()
    assert not registry.eval_path("hello").exists()
    assert not list(registry.staging_dir().iterdir())


def test_approve_callback_true_installs(tmp_path):
    src = make_plugin(tmp_path, "hello")
    assert install.install(src, approve=lambda r: True)["ok"]


def test_missing_source_and_missing_manifest(tmp_path):
    with pytest.raises(PluginError, match="no such file"):
        install.install(tmp_path / "nope", yes=True)
    (tmp_path / "empty").mkdir()
    with pytest.raises(ManifestError, match="no plugin.yaml"):
        install.install(tmp_path / "empty", yes=True)
    assert not list(registry.staging_dir().iterdir())


def test_invalid_manifest_refused(tmp_path):
    src = make_plugin(tmp_path, "hello")
    (src / "plugin.yaml").write_text("id: hello\n", encoding=UTF8)
    with pytest.raises(ManifestError):
        install.install(src, yes=True)


def test_only_http_urls_are_downloaded():
    with pytest.raises(PluginError, match="only http"):
        install.download("ftp://x/y.zip", registry.plugins_dir())


def test_url_source_goes_through_download(tmp_path, monkeypatch):
    src = make_plugin(tmp_path / "s", "web")
    z = zip_dir(src, tmp_path / "w.zip")

    def fake(url, dest):
        out = dest / "download.zip"
        out.write_bytes(z.read_bytes())
        return out

    monkeypatch.setattr(install, "download", fake)
    res = install.install("https://example.com/web.zip", yes=True)
    assert res["ok"] and registry.state("web")["source"] == "https://example.com/web.zip"


@pytest.mark.parametrize("name", ["../evil.py", "/abs.py", "a/../../b.py", "C:/x.py"])
def test_zip_path_traversal_refused(tmp_path, name):
    z = tmp_path / "bad.zip"
    with zipfile.ZipFile(z, "w") as zf:
        _add(zf, "plugin.yaml", "id: x\n")
        _add(zf, name, "boom")
    with pytest.raises(PluginError, match="unsafe path"):
        install.install(z, yes=True)
    assert not (tmp_path / "evil.py").exists()


def test_zip_symlink_refused(tmp_path):
    z = tmp_path / "ln.zip"
    with zipfile.ZipFile(z, "w") as zf:
        info = zipfile.ZipInfo("link")
        info.external_attr = (0o120777 << 16)
        zf.writestr(info, "/etc/passwd")
    with pytest.raises(PluginError, match="symbolic link"):
        install.install(z, yes=True)


def test_zip_limits(tmp_path, monkeypatch):
    z = tmp_path / "many.zip"
    with zipfile.ZipFile(z, "w") as zf:
        for i in range(4):
            _add(zf, f"f{i}.txt", "x")
    monkeypatch.setattr(install, "MAX_FILES", 3)
    with pytest.raises(PluginError, match="more than 3 files"):
        install.install(z, yes=True)
    monkeypatch.setattr(install, "MAX_FILES", 500)
    monkeypatch.setattr(install, "MAX_BYTES", 2)
    with pytest.raises(PluginError, match="MB"):
        install.install(z, yes=True)


def test_not_a_zip(tmp_path):
    f = tmp_path / "x.zip"
    f.write_text("hello", encoding=UTF8)
    with pytest.raises(PluginError, match="not a zip"):
        install.install(f, yes=True)


def test_directory_symlink_refused(tmp_path):
    src = make_plugin(tmp_path, "hello")
    try:
        os.symlink("/etc/hostname", src / "link")
    except OSError:
        pytest.skip("no symlinks")
    with pytest.raises(PluginError, match="symbolic link"):
        install.install(src, yes=True)


def test_copy_skips_pycache_and_git(tmp_path):
    src = make_plugin(tmp_path, "hello", files={"__pycache__/x.pyc": "x", ".git/c": "x", "ok.txt": "1"})
    install.install(src, yes=True)
    d = registry.plugin_dir("hello")
    assert (d / "ok.txt").exists() and not (d / "__pycache__").exists() and not (d / ".git").exists()


def test_update_backs_up_old_version_and_keeps_config(tmp_path):
    install.install(make_plugin(tmp_path / "a", "hello", version="1.0.0"), yes=True)
    registry.set_config("hello", {"k": "v"})
    res = install.install(make_plugin(tmp_path / "b", "hello", version="1.1.0",
                                      code="def register(ctx):\n    pass\n"), yes=True)
    assert res["updated_from"] == "1.0.0" and res["backup"]
    assert registry.state("hello")["version"] == "1.1.0"
    assert registry.state("hello")["config"] == {"k": "v"}
    assert [b["name"] for b in install.backups("hello")] == ["1.0.0"]


def test_update_unapproved_leaves_installed_untouched(tmp_path):
    install.install(make_plugin(tmp_path / "a", "hello", version="1.0.0"), yes=True)
    before = ev.tree_sha256(registry.plugin_dir("hello"))
    res = install.install(make_plugin(tmp_path / "b", "hello", version="2.0.0"),
                          approve=lambda r: False)
    assert not res["ok"]
    assert ev.tree_sha256(registry.plugin_dir("hello")) == before
    assert registry.state("hello")["version"] == "1.0.0"
    assert ev.read_report("hello") is not None


def test_rollback_restores_and_can_be_undone(tmp_path):
    install.install(make_plugin(tmp_path / "a", "hello", version="1.0.0"), yes=True)
    install.install(make_plugin(tmp_path / "b", "hello", version="2.0.0"), yes=True)
    registry.enable("hello")
    res = install.rollback("hello")
    assert res["version"] == "1.0.0" and res["from"] == "2.0.0" and res["status"] == "disabled"
    assert registry.state("hello")["version"] == "1.0.0"
    assert registry.manifest_of("hello")["version"] == "1.0.0"
    assert any(b["name"] == "2.0.0" for b in install.backups("hello"))
    assert install.rollback("hello", "2.0.0")["version"] == "2.0.0"


def test_rollback_without_backup(tmp_path):
    install.install(make_plugin(tmp_path, "hello"), yes=True)
    with pytest.raises(PluginError, match="no backup"):
        install.rollback("hello")


def test_uninstall_moves_to_backup_and_revokes(tmp_path):
    install.install(make_plugin(tmp_path, "hello", perms=["task.write"]), yes=True)
    permissions.set_state("hello", "task.write", None, permissions.ALLOW_ALWAYS)
    registry.store_path("hello").parent.mkdir(parents=True)
    registry.store_path("hello").write_text("{}", encoding=UTF8)
    res = install.uninstall("hello")
    assert res["ok"] and res["backup"] and "-removed-" in res["backup"]
    assert registry.state("hello") is None and not registry.plugin_dir("hello").exists()
    assert not registry.eval_path("hello").exists()
    assert registry.store_path("hello").exists()  # data stays
    assert [b["removed"] for b in install.backups("hello")] == [True]
    # a removed backup is never offered to rollback
    with pytest.raises(PluginError, match="no backup"):
        install.rollback("hello")


def test_uninstall_unknown():
    with pytest.raises(PluginError, match="no plugin"):
        install.uninstall("ghost")


def test_evaluate_source_installs_nothing(tmp_path):
    rep = install.evaluate_source(make_plugin(tmp_path, "hello"))
    assert rep["id"] == "hello" if "id" in rep else rep
    assert registry.state("hello") is None
    assert not list(registry.staging_dir().iterdir())
