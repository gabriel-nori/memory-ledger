"""Builders shared by the tests/test_plugins_*.py suites: a plugin directory, a
zip of it, and an installed-and-approved plugin in the current brain home."""

from __future__ import annotations

import textwrap
import zipfile
from pathlib import Path

UTF8 = "utf-8"
DEFAULT_CODE = "def register(ctx):\n    ctx.log('registered')\n"


def make_plugin(root: Path, pid: str = "hello", *, perms: list[str] | None = None,
                code: str | None = DEFAULT_CODE, version: str = "0.1.0",
                extra_yaml: str = "", files: dict[str, str] | None = None) -> Path:
    d = root / pid
    d.mkdir(parents=True, exist_ok=True)
    lines = [f"id: {pid}", f"name: {pid.title()}", f"version: {version}", "api: 1"]
    if code is not None:
        lines.append("entry: main.py")
        (d / "main.py").write_text(textwrap.dedent(code), encoding=UTF8)
    lines.append("permissions:" + ("" if perms else " []"))
    lines += [f"  - {p}" for p in perms or []]
    (d / "plugin.yaml").write_text("\n".join(lines) + "\n" + extra_yaml, encoding=UTF8)
    for rel, text in (files or {}).items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_text(text, encoding=UTF8)
    return d


def zip_dir(src: Path, dest: Path, prefix: str = "") -> Path:
    with zipfile.ZipFile(dest, "w") as zf:
        for p in sorted(src.rglob("*")):
            if p.is_file():
                zf.write(p, prefix + p.relative_to(src).as_posix())
    return dest


def installed(tmp: Path, pid: str = "hello", *, enable: bool = True, **kw) -> dict:
    """Install (approved) and optionally enable a plugin built in `tmp`."""
    from plugins import install, registry
    src = make_plugin(tmp / "src", pid, **kw)
    res = install.install(src, yes=True)
    assert res["ok"], res
    if enable:
        registry.enable(pid)
    return res
