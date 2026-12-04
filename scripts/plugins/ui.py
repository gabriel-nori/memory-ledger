"""Declarative plugin UI (phase 4): the schema, its validation, and actions.

A plugin never ships HTML or JavaScript. Its manifest's `ui:` list describes
pages made of a closed set of blocks; the brain UI renders them with its own
components, every string as text. Anything outside the schema is refused here,
before a browser sees it.

    ui:
      - id: main
        title: Digest
        blocks:
          - type: text
            text: Posts the day's digest to Slack.
          - type: form
            id: settings
            fields:
              - {name: channel, label: Channel, type: text, required: true}
            submit: {label: Save, action: save}
          - type: table
            id: recent
            columns: [{key: day, label: Day}, {key: posts, label: Posts}]
            source: recent              # an action that returns the rows
          - type: list
            id: notes
            items: [first, second]
          - type: button
            id: run
            label: Run now
            action: run_now
            confirm: Post the digest now?

Blocks (`type`): `text`, `form`, `table`, `list`, `button`. Each has an
optional `id` ([a-z0-9_-]; required for anything that runs an action) and an
optional `title`. Unknown keys are refused, not ignored: a typo should show.

Actions are Python the plugin registers in `register(ctx)`:

    def register(ctx):
        ctx.register("action", "run_now", run_now)

    def run_now(ctx, payload):          # ctx: this call's ctx (interactive)
        ctx.messages.send(ctx.config["channel"], "digest")   # gated as usual
        return {"message": "Posted."}

The browser never names an action. It names a page and a block (and sends a
form's values or a table row); the action is the one that block declares, so
only what the manifest wires to a block can run. The call gets a copy of the
plugin's ctx with `interactive=True` (the owner is at the screen, so an
undecided permission opens the popup instead of going to the inbox); every
ctx call inside still goes through `permissions.check`. Each run is appended to
the audit log as `ui.action`.

What an action returns is normalized: a dict with any of `message` (text),
`rows` (table), `items` (list), `text` (text), `refresh` (bool: reload the
page's sources), `values` (form defaults); a list is taken as rows/items; a
string as a message. Every value is checked against the same limits as the
schema: scalars only in cells, strings clipped.
"""

from __future__ import annotations

import dataclasses
import re
import traceback
from typing import Any

from . import PermissionBlocked, PluginError
from . import permissions, registry

BLOCK_TYPES = ("text", "form", "table", "list", "button")
FIELD_TYPES = ("text", "textarea", "number", "checkbox", "select", "date", "email")
TEXT_VARIANTS = ("body", "heading", "caption", "code")
TONES = ("default", "info", "success", "warning", "error")
BUTTON_VARIANTS = ("contained", "outlined", "text")

NAME_RE = re.compile(r"[a-z0-9](?:[a-z0-9_-]{0,62}[a-z0-9])?")
FIELD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")

MAX_PAGES = 20
MAX_BLOCKS = 60
MAX_FIELDS = 40
MAX_OPTIONS = 200
MAX_COLUMNS = 20
MAX_ROWS = 500
MAX_ITEMS = 500
MAX_TEXT = 8000
MAX_LABEL = 200
MAX_VALUE = 4000
MAX_PAYLOAD_KEYS = 50

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class UIError(PluginError):
    """The declared UI, a payload or an action's result broke the schema."""


# ------------------------------------------------------------------ primitives
def clean_text(value: Any, limit: int = MAX_TEXT) -> str:
    """A string for display: control characters dropped, clipped. Rendering is
    always as text (never markup), so nothing else needs escaping here."""
    return _CONTROL_RE.sub("", str(value))[:limit]


def _scalar(value: Any, where: str) -> str | int | float | bool | None:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise UIError(f"{where}: not a finite number")
        return value
    if isinstance(value, str):
        return clean_text(value, MAX_VALUE)
    raise UIError(f"{where}: {type(value).__name__} is not a text, number, boolean or null")


def _label(value: Any, where: str, *, required: bool = False) -> str:
    if value is None or value == "":
        if required:
            raise UIError(f"{where}: required")
        return ""
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        raise UIError(f"{where}: a text")
    return clean_text(value, MAX_LABEL)


def _keys(d: dict, allowed: set, where: str) -> None:
    extra = sorted(set(d) - allowed)
    if extra:
        raise UIError(f"{where}: unknown key(s) {', '.join(map(str, extra))}")


def _name(value: Any, where: str, *, required: bool = True) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or not NAME_RE.fullmatch(value):
        raise UIError(f"{where}: [a-z0-9_-], at most 64 chars")
    return value


def _choice(value: Any, choices: tuple, default: str, where: str) -> str:
    if value is None:
        return default
    if value not in choices:
        raise UIError(f"{where}: one of {', '.join(choices)}")
    return value


def _flag(value: Any, where: str, default: bool = False) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise UIError(f"{where}: true or false")
    return value


def _mapping(value: Any, where: str) -> dict:
    if not isinstance(value, dict):
        raise UIError(f"{where}: a mapping")
    return value


def _seq(value: Any, where: str, limit: int) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        raise UIError(f"{where}: a list")
    if len(value) > limit:
        raise UIError(f"{where}: at most {limit} entries")
    return value


# ------------------------------------------------------------------ data shapes
def clean_row(row: Any, where: str) -> dict:
    row = _mapping(row, where)
    if len(row) > MAX_PAYLOAD_KEYS:
        raise UIError(f"{where}: at most {MAX_PAYLOAD_KEYS} keys")
    return {clean_text(k, 64): _scalar(v, f"{where}.{k}") for k, v in row.items()}


def clean_rows(rows: Any, where: str) -> list[dict]:
    return [clean_row(r, f"{where}[{i}]") for i, r in enumerate(_seq(rows, where, MAX_ROWS))]


def clean_items(items: Any, where: str) -> list[dict]:
    """List items: a text, or `{text, secondary}`."""
    out = []
    for i, it in enumerate(_seq(items, where, MAX_ITEMS)):
        w = f"{where}[{i}]"
        if isinstance(it, dict):
            _keys(it, {"text", "secondary"}, w)
            text, sec = _scalar(it.get("text"), f"{w}.text"), _scalar(it.get("secondary"), f"{w}.secondary")
            out.append({"text": "" if text is None else clean_text(text, MAX_VALUE),
                        "secondary": "" if sec is None else clean_text(sec, MAX_VALUE)})
        else:
            s = _scalar(it, w)
            out.append({"text": "" if s is None else clean_text(s, MAX_VALUE), "secondary": ""})
    return out


# ------------------------------------------------------------------ blocks
def _common(b: dict, where: str) -> dict:
    return {"type": b["type"], "id": _name(b.get("id"), f"{where}.id", required=False),
            "title": _label(b.get("title"), f"{where}.title")}


def _text_block(b: dict, where: str) -> dict:
    _keys(b, {"type", "id", "title", "text", "variant", "tone", "source"}, where)
    out = _common(b, where)
    text = b.get("text", "")
    if not isinstance(text, (str, int, float)) or isinstance(text, bool):
        raise UIError(f"{where}.text: a text")
    out.update(text=clean_text(text), variant=_choice(b.get("variant"), TEXT_VARIANTS, "body",
                                                      f"{where}.variant"),
               tone=_choice(b.get("tone"), TONES, "default", f"{where}.tone"),
               source=_name(b.get("source"), f"{where}.source", required=False))
    return out


def _option(o: Any, where: str) -> dict:
    if isinstance(o, dict):
        _keys(o, {"value", "label"}, where)
        v = _scalar(o.get("value"), f"{where}.value")
        if v is None:
            raise UIError(f"{where}.value: required")
        return {"value": str(v), "label": _label(o.get("label", v), f"{where}.label")}
    v = _scalar(o, where)
    if v is None:
        raise UIError(f"{where}: an option needs a value")
    return {"value": str(v), "label": clean_text(v, MAX_LABEL)}


def _field(f: Any, where: str) -> dict:
    f = _mapping(f, where)
    _keys(f, {"name", "label", "type", "required", "default", "options", "placeholder",
              "help", "max_length", "min", "max"}, where)
    name = f.get("name")
    if not isinstance(name, str) or not FIELD_RE.fullmatch(name):
        raise UIError(f"{where}.name: a letter or _, then letters, digits or _")
    ftype = _choice(f.get("type"), FIELD_TYPES, "text", f"{where}.type")
    out = {"name": name, "label": _label(f.get("label", name), f"{where}.label"),
           "type": ftype, "required": _flag(f.get("required"), f"{where}.required"),
           "placeholder": _label(f.get("placeholder"), f"{where}.placeholder"),
           "help": _label(f.get("help"), f"{where}.help")}
    ml = f.get("max_length")
    if ml is not None and (isinstance(ml, bool) or not isinstance(ml, int) or not 1 <= ml <= MAX_VALUE):
        raise UIError(f"{where}.max_length: an integer from 1 to {MAX_VALUE}")
    out["max_length"] = ml or MAX_VALUE
    for k in ("min", "max"):
        v = f.get(k)
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float))):
            raise UIError(f"{where}.{k}: a number")
        if v is not None and ftype != "number":
            raise UIError(f"{where}.{k}: only for type number")
        out[k] = v
    if ftype == "select":
        opts = [_option(o, f"{where}.options[{i}]")
                for i, o in enumerate(_seq(f.get("options"), f"{where}.options", MAX_OPTIONS))]
        if not opts:
            raise UIError(f"{where}.options: a select needs options")
        out["options"] = opts
    elif f.get("options") is not None:
        raise UIError(f"{where}.options: only for type select")
    else:
        out["options"] = []
    if "default" in f and f["default"] is not None:
        out["default"] = coerce_field(out, f["default"], f"{where}.default")
    else:
        out["default"] = False if ftype == "checkbox" else None
    return out


def _action_ref(value: Any, where: str) -> dict:
    """`{label, action}` (or just the action name)."""
    if isinstance(value, str):
        value = {"action": value}
    value = _mapping(value, where)
    _keys(value, {"label", "action", "confirm"}, where)
    return {"action": _name(value.get("action"), f"{where}.action"),
            "label": _label(value.get("label"), f"{where}.label") or "Submit",
            "confirm": _label(value.get("confirm"), f"{where}.confirm")}


def _form_block(b: dict, where: str) -> dict:
    _keys(b, {"type", "id", "title", "fields", "submit", "values"}, where)
    out = _common(b, where)
    fields = [_field(f, f"{where}.fields[{i}]")
              for i, f in enumerate(_seq(b.get("fields"), f"{where}.fields", MAX_FIELDS))]
    if not fields:
        raise UIError(f"{where}.fields: at least one field")
    names = [f["name"] for f in fields]
    if len(set(names)) != len(names):
        raise UIError(f"{where}.fields: duplicate names")
    if b.get("submit") is None:
        raise UIError(f"{where}.submit: required ({{label, action}})")
    out.update(fields=fields, submit=_action_ref(b["submit"], f"{where}.submit"),
               values=_name(b.get("values"), f"{where}.values", required=False))
    return out


def _table_block(b: dict, where: str) -> dict:
    _keys(b, {"type", "id", "title", "columns", "rows", "source", "row_action", "empty"}, where)
    out = _common(b, where)
    cols = []
    for i, c in enumerate(_seq(b.get("columns"), f"{where}.columns", MAX_COLUMNS)):
        w = f"{where}.columns[{i}]"
        if isinstance(c, str):
            c = {"key": c}
        c = _mapping(c, w)
        _keys(c, {"key", "label"}, w)
        key = c.get("key")
        if not isinstance(key, str) or not FIELD_RE.fullmatch(key):
            raise UIError(f"{w}.key: a letter or _, then letters, digits or _")
        cols.append({"key": key, "label": _label(c.get("label", key), f"{w}.label")})
    if not cols:
        raise UIError(f"{where}.columns: at least one column")
    out.update(columns=cols, rows=clean_rows(b.get("rows"), f"{where}.rows"),
               source=_name(b.get("source"), f"{where}.source", required=False),
               row_action=(_action_ref(b["row_action"], f"{where}.row_action")
                           if b.get("row_action") is not None else None),
               empty=_label(b.get("empty"), f"{where}.empty") or "Nothing here yet.")
    return out


def _list_block(b: dict, where: str) -> dict:
    _keys(b, {"type", "id", "title", "items", "source", "empty"}, where)
    out = _common(b, where)
    out.update(items=clean_items(b.get("items"), f"{where}.items"),
               source=_name(b.get("source"), f"{where}.source", required=False),
               empty=_label(b.get("empty"), f"{where}.empty") or "Nothing here yet.")
    return out


def _button_block(b: dict, where: str) -> dict:
    _keys(b, {"type", "id", "title", "label", "action", "confirm", "variant", "tone",
              "payload"}, where)
    out = _common(b, where)
    payload = b.get("payload") or {}
    out.update(label=_label(b.get("label"), f"{where}.label", required=True),
               action=_name(b.get("action"), f"{where}.action"),
               confirm=_label(b.get("confirm"), f"{where}.confirm"),
               variant=_choice(b.get("variant"), BUTTON_VARIANTS, "contained", f"{where}.variant"),
               tone=_choice(b.get("tone"), ("default", "danger"), "default", f"{where}.tone"),
               payload=clean_row(payload, f"{where}.payload"))
    return out


_BLOCKS = {"text": _text_block, "form": _form_block, "table": _table_block,
           "list": _list_block, "button": _button_block}


def block_actions(block: dict) -> dict[str, str]:
    """{role: action} a validated block runs: `source`, `submit`, `row`, `click`."""
    out = {}
    if block.get("source"):
        out["source"] = block["source"]
    if block["type"] == "form":
        out["submit"] = block["submit"]["action"]
        if block.get("values"):
            out["values"] = block["values"]
    if block["type"] == "table" and block.get("row_action"):
        out["row"] = block["row_action"]["action"]
    if block["type"] == "button":
        out["click"] = block["action"]
    return out


def validate_block(b: Any, where: str) -> dict:
    b = _mapping(b, where)
    t = b.get("type")
    if t not in _BLOCKS:
        raise UIError(f"{where}.type: one of {', '.join(BLOCK_TYPES)}")
    out = _BLOCKS[t](b, where)
    if block_actions(out) and not out["id"]:
        raise UIError(f"{where}.id: required on a block that runs an action")
    return out


def validate_page(p: Any, where: str) -> dict:
    p = _mapping(p, where)
    _keys(p, {"id", "title", "description", "blocks"}, where)
    blocks = [validate_block(b, f"{where}.blocks[{i}]")
              for i, b in enumerate(_seq(p.get("blocks"), f"{where}.blocks", MAX_BLOCKS))]
    ids = [b["id"] for b in blocks if b["id"]]
    if len(set(ids)) != len(ids):
        raise UIError(f"{where}.blocks: duplicate block ids")
    pid = _name(p.get("id"), f"{where}.id")
    return {"id": pid, "title": _label(p.get("title"), f"{where}.title") or pid,
            "description": _label(p.get("description"), f"{where}.description"),
            "blocks": blocks}


def validate(ui: Any) -> tuple[list[dict], list[str]]:
    """(valid pages, errors). A page with any error is left out whole, so a
    half-valid page never renders; the others still do."""
    if ui is None:
        return [], []
    if not isinstance(ui, list):
        return [], ["ui: a list of pages"]
    if len(ui) > MAX_PAGES:
        return [], [f"ui: at most {MAX_PAGES} pages"]
    pages, errors, seen = [], [], set()
    for i, p in enumerate(ui):
        try:
            page = validate_page(p, f"ui[{i}]")
        except UIError as e:
            errors.append(str(e))
            continue
        if page["id"] in seen:
            errors.append(f"ui[{i}].id: duplicate page id {page['id']}")
            continue
        seen.add(page["id"])
        pages.append(page)
    return pages, errors


# ------------------------------------------------------------------ form values
def coerce_field(field: dict, value: Any, where: str) -> Any:
    """One form value, typed by its field. Raises UIError."""
    t = field["type"]
    if value is None or value == "":
        return False if t == "checkbox" else None
    if t == "checkbox":
        if not isinstance(value, bool):
            raise UIError(f"{where}: true or false")
        return value
    if t == "number":
        if isinstance(value, bool):
            raise UIError(f"{where}: a number")
        if isinstance(value, str):
            try:
                value = float(value) if re.search(r"[.eE]", value) else int(value)
            except ValueError:
                raise UIError(f"{where}: a number") from None
        if not isinstance(value, (int, float)) or value != value:
            raise UIError(f"{where}: a number")
        if field.get("min") is not None and value < field["min"]:
            raise UIError(f"{where}: at least {field['min']}")
        if field.get("max") is not None and value > field["max"]:
            raise UIError(f"{where}: at most {field['max']}")
        return value
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        raise UIError(f"{where}: a text")
    s = clean_text(value, MAX_VALUE)
    if len(s) > field.get("max_length", MAX_VALUE):
        raise UIError(f"{where}: at most {field['max_length']} characters")
    if t == "select" and s not in {o["value"] for o in field["options"]}:
        raise UIError(f"{where}: not one of the options")
    if t == "date" and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        raise UIError(f"{where}: a date YYYY-MM-DD")
    if t == "email" and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", s):
        raise UIError(f"{where}: an e-mail address")
    if t != "textarea":
        s = s.replace("\n", " ").replace("\r", " ")
    return s


def form_values(form: dict, values: Any) -> dict:
    """The submitted values checked against the form: typed, required ones
    present, unknown names dropped. Raises UIError listing every problem."""
    values = values if isinstance(values, dict) else {}
    out, errors = {}, []
    for f in form["fields"]:
        try:
            v = coerce_field(f, values.get(f["name"]), f["label"] or f["name"])
        except UIError as e:
            errors.append(str(e))
            continue
        if f["required"] and (v is None or (f["type"] == "checkbox" and v is False)):
            errors.append(f"{f['label'] or f['name']}: required")
            continue
        out[f["name"]] = v
    if errors:
        raise UIError("; ".join(errors))
    return out


# ------------------------------------------------------------------ action results
def normalize_result(res: Any, block_type: str = "") -> dict:
    """What an action returned, in the one shape the browser reads. A bare
    list is the rows of a table block and the items of anything else; a bare
    text is a text block's text and any other block's message."""
    if res is None:
        return {"ok": True}
    if isinstance(res, str):
        return {"ok": True, ("text" if block_type == "text" else "message"): clean_text(res)}
    if isinstance(res, list):
        if block_type == "table":
            return {"ok": True, "rows": clean_rows(res, "result")}
        return {"ok": True, "items": clean_items(res, "result")}
    if not isinstance(res, dict):
        raise UIError(f"the action returned {type(res).__name__}; expected a dict, list, text or None")
    _keys(res, {"message", "rows", "items", "text", "refresh", "values", "ok", "error"}, "result")
    out: dict = {"ok": res.get("ok", True) is not False}
    if res.get("error"):
        out["ok"] = False
        out["error"] = clean_text(res["error"], MAX_VALUE)
    if res.get("message") is not None:
        out["message"] = clean_text(res["message"])
    if res.get("rows") is not None:
        out["rows"] = clean_rows(res["rows"], "result.rows")
    if res.get("items") is not None:
        out["items"] = clean_items(res["items"], "result.items")
    if res.get("text") is not None:
        out["text"] = clean_text(res["text"])
    if res.get("values") is not None:
        out["values"] = clean_row(res["values"], "result.values")
    if res.get("refresh") is not None:
        out["refresh"] = _flag(res["refresh"], "result.refresh")
    return out


# ------------------------------------------------------------------ plugins
def _loader():
    from . import loader
    return loader


def _loaded(plugin_id: str):
    """The loaded plugin, loading it on first use. None when it is not
    enabled, failed, or plugins are off."""
    ld = _loader()
    if ld.plugins_disabled():
        return None
    lp = ld.loaded().get(plugin_id)
    if lp is not None:
        return lp
    st = registry.state(plugin_id)
    if not isinstance(st, dict) or st.get("status") != "enabled":
        return None
    lp = ld.load_one(plugin_id)
    return lp if lp.status == "loaded" else None


def _actions_of(lp) -> dict:
    return lp.registrations.get("action", {}) if lp is not None else {}


def plugin_pages(plugin_id: str) -> dict:
    """The validated UI of one installed plugin, each action-bearing block
    marked `available` (its actions are registered by the loaded plugin)."""
    from .manifest import id_ok
    if not id_ok(plugin_id) or registry.state(plugin_id) is None:
        raise UIError(f"no plugin {plugin_id}")
    manifest = registry.manifest_of(plugin_id)
    pages, errors = validate(manifest.get("ui"))
    st = registry.state(plugin_id) or {}
    lp = _loaded(plugin_id)
    actions = _actions_of(lp)
    for page in pages:
        for b in page["blocks"]:
            needed = block_actions(b)
            missing = sorted({a for a in needed.values() if a not in actions})
            b["available"] = not missing
            if missing:
                b["unavailable"] = ("the plugin is not loaded" if lp is None else
                                    "not registered: " + ", ".join(missing))
    return {"ok": True, "plugin": {"id": plugin_id, "name": manifest["name"],
                                   "version": manifest["version"],
                                   "status": st.get("status", ""), "loaded": lp is not None},
            "pages": pages, "errors": errors}


def list_ui() -> list[dict]:
    """Every installed plugin that declares a UI: id, name, status, page titles."""
    out = []
    for pid in sorted(registry.states()):
        try:
            m = registry.manifest_of(pid)
        except PluginError:
            continue
        pages, errors = validate(m.get("ui"))
        if not pages and not errors:
            continue
        out.append({"id": pid, "name": m["name"],
                    "status": (registry.state(pid) or {}).get("status", ""),
                    "pages": [{"id": p["id"], "title": p["title"]} for p in pages],
                    "errors": len(errors)})
    return out


def _find_block(pages: list[dict], page_id: str, block_id: str) -> dict:
    for p in pages:
        if p["id"] == page_id:
            for b in p["blocks"]:
                if b["id"] and b["id"] == block_id:
                    return b
            raise UIError(f"page {page_id} has no block {block_id}")
    raise UIError(f"no page {page_id}")


def run(plugin_id: str, page_id: str, block_id: str, role: str, *, values: Any = None,
        row: Any = None, interactive: bool = True) -> dict:
    """Run the action a block declares for `role` (`source`, `submit`,
    `values`, `row`, `click`). Never raises because of the plugin: its
    failures come back as `{ok: False, error}`; a refusal also carries
    `blocked: {perm, scope}`."""
    from .manifest import id_ok
    if not id_ok(plugin_id) or registry.state(plugin_id) is None:
        return {"ok": False, "error": f"no plugin {plugin_id}"}
    try:
        manifest = registry.manifest_of(plugin_id)
        pages, _ = validate(manifest.get("ui"))
        block = _find_block(pages, str(page_id), str(block_id))
        action = block_actions(block).get(role)
        if not action:
            raise UIError(f"block {block_id} has no {role} action")
        if role == "submit":
            payload = {"values": form_values(block, values)}
        elif role == "row":
            payload = {"row": clean_row(row if row is not None else {}, "row")}
        elif role == "click":
            payload = dict(block.get("payload") or {})
        else:
            payload = {}
    except UIError as e:
        return {"ok": False, "error": str(e)}
    except PluginError as e:
        return {"ok": False, "error": str(e)}
    lp = _loaded(plugin_id)
    entry = _actions_of(lp).get(action)
    if lp is None or entry is None or not callable(entry.get("fn")):
        return {"ok": False, "error": (f"plugin {plugin_id} is not loaded" if lp is None
                                       else f"plugin {plugin_id} registers no action {action}")}
    call_ctx = dataclasses.replace(lp.ctx, interactive=interactive)
    context = f"{page_id}/{block_id} {role}"
    try:
        res = entry["fn"](call_ctx, payload)
    except PermissionBlocked as e:
        permissions.audit(plugin_id, "ui.action", action, "error", event="ui.action",
                          reason=str(e), context=context)
        return {"ok": False, "error": str(e), "blocked": {"perm": e.perm, "scope": e.scope}}
    except KeyboardInterrupt:
        raise
    except BaseException as e:  # noqa: BLE001 — the plugin's failure stays the plugin's
        msg = (str(e) if isinstance(e, PluginError)
               else traceback.format_exception_only(type(e), e)[-1].strip())
        permissions.audit(plugin_id, "ui.action", action, "error", event="ui.action",
                          reason=msg[:500], context=context)
        try:
            call_ctx.log(f"ui action {action} failed: {msg}")
        except OSError:
            pass
        return {"ok": False, "error": clean_text(msg, MAX_VALUE)}
    try:
        out = normalize_result(res, block["type"])
    except UIError as e:
        permissions.audit(plugin_id, "ui.action", action, "error", event="ui.action",
                          reason=str(e)[:500], context=context)
        return {"ok": False, "error": f"the plugin answered outside the schema: {e}"}
    permissions.audit(plugin_id, "ui.action", action, "ok" if out["ok"] else "error",
                      event="ui.action", context=context)
    return out
