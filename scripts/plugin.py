#!/usr/bin/env python3
"""Brain plugins from the command line (docs/plugins.md).

    plugin.py init <id> [--dir D] [--name N]       # scaffold a new plugin
    plugin.py list
    plugin.py show <id>
    plugin.py evaluate <zip|dir|url>              # the report, installs nothing
    plugin.py install <zip|dir|url> [--yes]       # asks for approval unless --yes
    plugin.py install <repo.git|git+https://…> [--git] [--ref R] [--yes]
    plugin.py repo check [<id>] [--due] [--every S]  # git fetch, file updates
    plugin.py repo updates                        # updates waiting for the owner
    plugin.py repo apply <id> [--yes]             # the owner approves one
    plugin.py repo reject <id>
    plugin.py enable <id> | disable <id>
    plugin.py rollback <id> [--version V]
    plugin.py remove <id>                          # moves to _backup, never deletes
    plugin.py config <id> [key=value ...]
    plugin.py permissions <id>
    plugin.py permit <id> <perm[:scope]>          # allow always
    plugin.py block <id> <perm[:scope]>           # block always
    plugin.py permit --pending <request> [--once] # answer a waiting call
    plugin.py block --pending <request> [--once]
    plugin.py revoke <id> [perm[:scope]]          # back to undecided
    plugin.py pending [--plugin <id>]
    plugin.py audit [--plugin <id>] [--limit N]
    plugin.py load [--interactive]                 # load enabled plugins once, report
    plugin.py trigger types|list|limits|create|set|enable|disable|show|dry-run|run|runs|remove

Output is JSON on stdout; the approval prompt and the human report go to
stderr. Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from plugins import PluginError  # noqa: E402
from plugins import evaluate as ev  # noqa: E402
from plugins import install as inst  # noqa: E402
from plugins import loader, permissions, registry  # noqa: E402
from plugins import repo  # noqa: E402
from plugins.manifest import format_perm, parse_perm  # noqa: E402


def out(obj) -> None:
    sys.stdout.write(json.dumps(obj, indent=2, ensure_ascii=False, default=str) + "\n")


def _brief(report: dict) -> dict:
    """The report without the per-file list (it is in _eval/<id>.json)."""
    return {**{k: v for k, v in report.items() if k != "files"}, "file_count": len(report["files"])}


def _ask(report: dict) -> bool:
    sys.stderr.write(ev.format_report(report) + "\n\n")
    if not sys.stdin or not sys.stdin.isatty():
        sys.stderr.write("approval needed: run this in a terminal, or pass --yes\n")
        return False
    sys.stderr.write("Install this plugin? [y/N] ")
    sys.stderr.flush()
    return sys.stdin.readline().strip().lower() in ("y", "yes", "s", "sim")


# ------------------------------------------------------------------ commands
_INIT_MAIN = """\"\"\"{name}: a brain plugin. Docs: docs/plugins.md.\"\"\"


def register(ctx):
    ctx.log("registered")
"""


def cmd_init(a):
    from plugins import manifest
    if not manifest.id_ok(a.id):
        raise PluginError(f"{a.id!r} is not a plugin id ([a-z0-9-], at most 64 chars)")
    dest = Path(a.dir or ".").expanduser().resolve() / a.id
    if dest.exists() and any(dest.iterdir()):
        raise PluginError(f"{dest} exists and is not empty")
    name = a.name or a.id.replace("-", " ").title()
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "plugin.yaml").write_text(
        f"id: {a.id}\nname: {name}\nversion: 0.1.0\napi: 1\nentry: main.py\n"
        "permissions: []\nhooks: []\nui: []\ntriggers: []\n", encoding="utf-8")
    (dest / "main.py").write_text(_INIT_MAIN.format(name=name), encoding="utf-8")
    out({"ok": True, "id": a.id, "path": str(dest),
         "next": f"plugin.py evaluate {dest}; plugin.py install {dest}"})


def cmd_list(a):
    out({"ok": True, "plugins": registry.list_plugins(),
         "disabled_globally": loader.plugins_disabled()})


def cmd_show(a):
    st = registry.state(a.id)
    if st is None:
        raise PluginError(f"no plugin {a.id}")
    res = {"ok": True, "id": a.id, "state": st}
    try:
        m = registry.manifest_of(a.id)
        res["manifest"] = m
        res["permissions"] = permissions.summary(a.id, m)
    except PluginError as e:
        res["manifest_error"] = str(e)
    rep = ev.read_report(a.id)
    res["report"] = _brief(rep) if rep else None
    res["config"] = registry.config_of(a.id)
    res["backups"] = [b["name"] for b in inst.backups(a.id)]
    res["pending"] = permissions.pending(a.id)
    out(res)


def cmd_evaluate(a):
    report = inst.evaluate_source(a.source)
    sys.stderr.write(ev.format_report(report) + "\n")
    out({"ok": True, "report": _brief(report)})


def cmd_install(a):
    if a.git or a.ref or repo.is_git_source(a.source):
        res = repo.install(a.source, ref=a.ref, approve=_ask, yes=a.yes)
    else:
        res = inst.install(a.source, approve=_ask, yes=a.yes)
    if res.get("report"):
        res["report"] = _brief(res["report"])
    if res.get("ok"):
        res["hint"] = f"plugin.py enable {res['id']}"
    out(res)
    if not res.get("ok"):
        sys.exit(1)


def _ask_update(entry: dict):
    def ask(report: dict) -> bool:
        sys.stderr.write(repo.format_update(entry) + "\n\n" + ev.format_report(report) + "\n\n")
        if not sys.stdin or not sys.stdin.isatty():
            sys.stderr.write("approval needed: run this in a terminal, or pass --yes\n")
            return False
        sys.stderr.write("Apply this update? [y/N] ")
        sys.stderr.flush()
        return sys.stdin.readline().strip().lower() in ("y", "yes", "s", "sim")
    return ask


def cmd_repo(a):
    if a.action == "check":
        if a.id:
            res = repo.check(a.id)
        elif a.due:
            res = repo.run_due(a.every)
        else:
            res = repo.check_all()
        out(res)
    elif a.action == "updates":
        out({"ok": True, "updates": repo.updates()})
    elif a.action == "apply":
        if not a.id:
            raise PluginError("repo apply <id>")
        entry = repo.updates().get(a.id) or {}
        res = repo.apply(a.id, approve=_ask_update(entry), yes=a.yes)
        if res.get("report"):
            res["report"] = _brief(res["report"])
        if res.get("ok"):
            res["hint"] = f"plugin.py enable {a.id}"
        out(res)
        if not res.get("ok"):
            sys.exit(1)
    elif a.action == "reject":
        if not a.id:
            raise PluginError("repo reject <id>")
        out(repo.reject(a.id))


def cmd_enable(a):
    out({"ok": True, "state": registry.enable(a.id)})


def cmd_disable(a):
    out({"ok": True, "state": registry.disable(a.id)})


def cmd_rollback(a):
    res = inst.rollback(a.id, a.version)
    res["hint"] = f"plugin.py enable {a.id}"
    out(res)


def cmd_remove(a):
    out(inst.uninstall(a.id))


def _parse_value(v: str):
    try:
        return json.loads(v)
    except ValueError:
        return v


def cmd_config(a):
    if registry.state(a.id) is None:
        raise PluginError(f"no plugin {a.id}")
    if a.pairs:
        vals = {}
        for pair in a.pairs:
            k, sep, v = pair.partition("=")
            if not sep or not k.strip():
                raise PluginError(f"{pair!r} is not key=value")
            vals[k.strip()] = _parse_value(v)
        out({"ok": True, "config": registry.set_config(a.id, vals)})
    else:
        out({"ok": True, "config": registry.config_of(a.id)})


def cmd_permissions(a):
    out({"ok": True, "id": a.id, "permissions": permissions.summary(a.id)})


def _decide(a, always: str, once: str):
    if a.pending:
        if a.id or a.perm:
            raise PluginError("--pending takes the request id alone")
        out({"ok": True, "answered": permissions.answer(a.pending, once if a.once else always)})
        return
    if a.once:
        raise PluginError("--once only answers a pending request (--pending <id>)")
    if not a.id or not a.perm:
        raise PluginError("give <plugin> <perm[:scope]>, or --pending <request>")
    if registry.state(a.id) is None:
        raise PluginError(f"no plugin {a.id}")
    perm, scope = parse_perm(a.perm)
    res = permissions.set_state(a.id, perm, scope, always)
    m = registry.manifest_of(a.id)
    from plugins.manifest import is_declared
    if not is_declared(m, perm, scope):
        res["warning"] = (f"{format_perm(perm, scope)} is not in the manifest, so calls for it "
                          "are blocked whatever this says")
    out({"ok": True, **res})


def cmd_permit(a):
    _decide(a, permissions.ALLOW_ALWAYS, "allow_once")


def cmd_block(a):
    _decide(a, permissions.BLOCK_ALWAYS, "block_once")


def cmd_revoke(a):
    if a.perm:
        perm, scope = parse_perm(a.perm)
        revoked = permissions.revoke(a.id, perm, scope)
    else:
        revoked = permissions.revoke(a.id)
    out({"ok": True, "id": a.id, "revoked": revoked})


def cmd_pending(a):
    out({"ok": True, "pending": permissions.pending(a.plugin)})


def cmd_audit(a):
    out({"ok": True, "audit": permissions.audit_log(a.plugin, a.limit)})


def cmd_load(a):
    if loader.plugins_disabled():
        out({"ok": True, "disabled_globally": True, "plugins": {}})
        return
    got = loader.load_all(interactive=a.interactive)
    out({"ok": True, "plugins": {
        pid: {"status": lp.status, "error": lp.error,
              "registered": {k: sorted(v) for k, v in lp.registrations.items()}}
        for pid, lp in got.items()}})


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="plugin", description="brain plugins")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("init")
    s.add_argument("id")
    s.add_argument("--dir")
    s.add_argument("--name")
    s.set_defaults(func=cmd_init)
    sub.add_parser("list").set_defaults(func=cmd_list)
    for name, fn in (("show", cmd_show), ("enable", cmd_enable), ("disable", cmd_disable),
                     ("remove", cmd_remove), ("permissions", cmd_permissions)):
        s = sub.add_parser(name)
        s.add_argument("id")
        s.set_defaults(func=fn)
    s = sub.add_parser("evaluate")
    s.add_argument("source")
    s.set_defaults(func=cmd_evaluate)
    s = sub.add_parser("install")
    s.add_argument("source")
    s.add_argument("--yes", action="store_true", help="approve without asking (tests)")
    s.add_argument("--git", action="store_true", help="the source is a git repository")
    s.add_argument("--ref", help="branch or tag to install and track (git)")
    s.set_defaults(func=cmd_install)
    s = sub.add_parser("repo")
    s.add_argument("action", choices=("check", "updates", "apply", "reject"))
    s.add_argument("id", nargs="?")
    s.add_argument("--due", action="store_true", help="only if the last check is older than --every")
    s.add_argument("--every", type=float, default=repo.DEFAULT_EVERY_S)
    s.add_argument("--yes", action="store_true", help="approve without asking (tests)")
    s.set_defaults(func=cmd_repo)
    s = sub.add_parser("rollback")
    s.add_argument("id")
    s.add_argument("--version")
    s.set_defaults(func=cmd_rollback)
    s = sub.add_parser("config")
    s.add_argument("id")
    s.add_argument("pairs", nargs="*", metavar="key=value")
    s.set_defaults(func=cmd_config)
    for name, fn in (("permit", cmd_permit), ("block", cmd_block)):
        s = sub.add_parser(name)
        s.add_argument("id", nargs="?")
        s.add_argument("perm", nargs="?")
        s.add_argument("--pending", metavar="REQUEST")
        s.add_argument("--once", action="store_true")
        s.set_defaults(func=fn)
    s = sub.add_parser("revoke")
    s.add_argument("id")
    s.add_argument("perm", nargs="?")
    s.set_defaults(func=cmd_revoke)
    s = sub.add_parser("pending")
    s.add_argument("--plugin")
    s.set_defaults(func=cmd_pending)
    s = sub.add_parser("audit")
    s.add_argument("--plugin")
    s.add_argument("--limit", type=int, default=100)
    s.set_defaults(func=cmd_audit)
    s = sub.add_parser("load")
    s.add_argument("--interactive", action="store_true")
    s.set_defaults(func=cmd_load)
    from plugins import triggers
    triggers.add_cli(sub)
    sub.choices["trigger"].set_defaults(func=lambda a: out(triggers.cli(a)))
    return p


def main(argv=None) -> None:
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except (PluginError, OSError) as e:
        out({"ok": False, "error": str(e)})
        sys.exit(1)


if __name__ == "__main__":
    main()
