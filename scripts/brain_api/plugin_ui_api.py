"""Brain plugins' declarative UI (docs/plugins.md, phase 4).

    GET  /api/plugin-ui                 plugins that declare a UI: id, name, status, pages
    GET  /api/plugin-ui/{plugin}        the validated pages; each action block says
                                        whether it can run (`available`)
    POST /api/plugin-ui/{plugin}/run    run the action a block declares:
                                        {page, block, role, values?, row?}

The browser never names an action: it names the page, the block and the role
(`source`, `values`, `submit`, `row`, `click`), and the action is the one the
manifest wires to that block (`plugins.ui.run`). The plugin's code runs with an
interactive ctx, so an undecided permission becomes the owner's popup.

Kept apart from `plugins_api.py` (phase 2 owns it). Running is a write: plugin
code may change the brain, so `/run` is refused on a `--no-write` server; the
pages themselves are readable there (static blocks render, actions do not).
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from plugins import PluginError
from plugins import ui

from .writes import ENVELOPE_RESPONSES, body, require_writable

router = APIRouter(prefix="/api/plugin-ui", tags=["plugins"])

ROLES = ("source", "values", "submit", "row", "click")


class PluginUIRun(BaseModel):
    page: str = Field("", max_length=64, description="The page id.")
    block: str = Field("", max_length=64, description="The block id on that page.")
    role: str = Field("", description="Which of the block's actions: " + ", ".join(ROLES) + ".")
    values: Optional[dict[str, Any]] = Field(None, description="A form's values (role submit).")
    row: Optional[dict[str, Any]] = Field(None, description="The table row (role row).")


def _reply(res: dict) -> JSONResponse:
    return JSONResponse(res, status_code=200 if res.get("ok") else 400)


@router.get("", summary="Plugins with a declarative UI")
def plugin_ui_list():
    return {"ok": True, "plugins": ui.list_ui()}


@router.get("/{plugin_id}", summary="A plugin's declarative UI",
            description="The plugin's `ui` pages after validation. A page that breaks the "
                        "schema is left out and named in `errors`.")
def plugin_ui_pages(plugin_id: str):
    try:
        return ui.plugin_pages(plugin_id)
    except PluginError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=404)


@router.post("/{plugin_id}/run", summary="Run a block's action",
             dependencies=[Depends(require_writable)], responses=ENVELOPE_RESPONSES)
def plugin_ui_run(plugin_id: str, data: PluginUIRun = body(PluginUIRun)):
    if data.role not in ROLES:
        return _reply({"ok": False, "error": f"role must be one of {', '.join(ROLES)}"})
    return _reply(ui.run(plugin_id, data.page, data.block, data.role,
                         values=data.values, row=data.row, interactive=True))
