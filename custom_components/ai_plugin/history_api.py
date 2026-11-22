"""Authenticated WebSocket API and admin panel for the Assist history.

Three commands, registered once for the whole integration and scoped to a
config entry by ``entry_id``:

* ``ai_plugin/history/list``  — entries, and one entry's conversation summaries
* ``ai_plugin/history/get``   — one conversation with its turns (bounded)
* ``ai_plugin/history/clear`` — drop one entry's history (idempotent)

Every command requires a Home Assistant administrator *before* any entry or
group is looked up. A voice identity is not authorisation. Handlers only ever
return copies; the transcript is never put in an entity state, the recorder,
diagnostics, the event bus or anything a client stores.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from pathlib import Path
from typing import Any, Callable

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN
from .history import MAX_LIST_LIMIT, HistoryStore

_LOGGER = logging.getLogger(__name__)

PANEL_URL_PATH = "ai-plugin-history"
PANEL_COMPONENT = "ai-plugin-history-panel"
STATIC_URL = "/ai_plugin_static"
PANEL_MODULE = "history-panel.js"

# State that must survive entry reloads but never leaves this process.
_UI_KEY = "ai_plugin_history_ui"

_FIELDS: dict[str, frozenset[str]] = {
    "ai_plugin/history/list": frozenset({"id", "type", "entry_id", "limit"}),
    "ai_plugin/history/get": frozenset({"id", "type", "entry_id", "group_id"}),
    "ai_plugin/history/clear": frozenset({"id", "type", "entry_id"}),
}

_ID = vol.All(str, vol.Length(min=1, max=64))


def _is_admin(connection: Any) -> bool:
    user = getattr(connection, "user", None)
    return user is not None and getattr(user, "is_admin", False) is True


def _guarded(handler: Callable[[HomeAssistant, Any, dict], None]):
    """Admin check, then field check, then the handler: nothing is looked up
    for a caller who is not an administrator."""

    @functools.wraps(handler)
    def wrapper(hass: HomeAssistant, connection: Any, msg: dict) -> None:
        if not _is_admin(connection):
            connection.send_error(
                msg.get("id"), websocket_api.ERR_UNAUTHORIZED,
                "Administrator access required",
            )
            return
        allowed = _FIELDS.get(msg.get("type", ""), frozenset())
        if set(msg) - allowed:
            connection.send_error(
                msg.get("id"), websocket_api.ERR_INVALID_FORMAT, "Unknown field"
            )
            return
        handler(hass, connection, msg)

    return wrapper


def _store(hass: HomeAssistant, entry_id: str) -> HistoryStore | None:
    entry_data = hass.data.get(DOMAIN, {}).get(entry_id)
    store = entry_data.get("history") if isinstance(entry_data, dict) else None
    return store if isinstance(store, HistoryStore) else None


def _entries(hass: HomeAssistant) -> list[dict[str, str]]:
    """The loaded entries that keep a history, for the panel's selector."""
    out = []
    for entry_id, data in hass.data.get(DOMAIN, {}).items():
        if not isinstance(data, dict) or not isinstance(data.get("history"), HistoryStore):
            continue
        entry = hass.config_entries.async_get_entry(entry_id)
        title = getattr(entry, "title", None)
        out.append({
            "entry_id": entry_id,
            "title": title if isinstance(title, str) and title else entry_id,
        })
    out.sort(key=lambda item: (item["title"].lower(), item["entry_id"]))
    return out


def _not_found(connection: Any, msg: dict) -> None:
    connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "Not found")


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): "ai_plugin/history/list",
    vol.Optional("entry_id"): _ID,
    vol.Optional("limit"): vol.All(int, vol.Range(min=1, max=MAX_LIST_LIMIT)),
})
@callback
@_guarded
def ws_history_list(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Entries, and the chosen entry's conversations as summaries only."""
    result: dict[str, Any] = {"entries": _entries(hass)}
    entry_id = msg.get("entry_id")
    if entry_id is not None:
        store = _store(hass, entry_id)
        if store is None:
            _not_found(connection, msg)
            return
        result["entry_id"] = entry_id
        result["groups"] = store.list_groups(msg.get("limit", MAX_LIST_LIMIT))
    connection.send_result(msg["id"], result)


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): "ai_plugin/history/get",
    vol.Required("entry_id"): _ID,
    vol.Required("group_id"): _ID,
})
@callback
@_guarded
def ws_history_get(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """One conversation of one entry; another entry's group id never matches."""
    store = _store(hass, msg["entry_id"])
    group = store.get_group(msg["group_id"]) if store is not None else None
    if group is None:
        _not_found(connection, msg)
        return
    connection.send_result(msg["id"], {"entry_id": msg["entry_id"], "group": group})


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): "ai_plugin/history/clear",
    vol.Required("entry_id"): _ID,
})
@callback
@_guarded
def ws_history_clear(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Clear this entry's history only. Not model history, the diary, HA's
    chat log, system logs or HA's own history."""
    store = _store(hass, msg["entry_id"])
    if store is None:
        _not_found(connection, msg)
        return
    connection.send_result(msg["id"], {"cleared": store.clear()})


_COMMANDS = (ws_history_list, ws_history_get, ws_history_clear)


async def async_setup_history_ui(hass: HomeAssistant, entry_id: str) -> None:
    """Register the commands and the panel once; count the entries using them.

    Never raises: the history is an operator convenience and must not stop
    the integration from loading (an old Home Assistant, or a minimal
    install without a frontend, simply has no panel).
    """
    state = hass.data.setdefault(
        _UI_KEY, {"entries": set(), "commands": False, "static": False, "panel": False}
    )
    state["entries"].add(entry_id)
    lock = state.setdefault("lock", asyncio.Lock())
    async with lock:
        await _async_register_history_ui(hass, state)


async def _async_register_history_ui(hass: HomeAssistant, state: dict) -> None:
    """Serialize registration across concurrently loading entries."""
    try:
        if not state["commands"]:
            for command in _COMMANDS:
                websocket_api.async_register_command(hass, command)
            state["commands"] = True
    except Exception:  # noqa: BLE001
        _LOGGER.warning("AI Plugin: history commands not registered", exc_info=True)
        return
    try:
        if not state["static"]:
            from homeassistant.components.http import StaticPathConfig  # noqa: PLC0415

            await hass.http.async_register_static_paths([
                StaticPathConfig(
                    STATIC_URL,
                    str(Path(__file__).parent / "frontend"),
                    cache_headers=False,
                )
            ])
            state["static"] = True
        if state["entries"] and not state["panel"]:
            from homeassistant.components import panel_custom  # noqa: PLC0415

            await panel_custom.async_register_panel(
                hass,
                webcomponent_name=PANEL_COMPONENT,
                frontend_url_path=PANEL_URL_PATH,
                module_url=f"{STATIC_URL}/{PANEL_MODULE}",
                sidebar_title="Assist history",
                sidebar_icon="mdi:history",
                require_admin=True,
                config={},
            )
            state["panel"] = True
    except Exception:  # noqa: BLE001
        _LOGGER.warning("AI Plugin: history panel not registered", exc_info=True)


@callback
def async_teardown_history_ui(hass: HomeAssistant, entry_id: str) -> None:
    """Forget an entry; remove the panel when the last one is gone."""
    state = hass.data.get(_UI_KEY)
    if not isinstance(state, dict):
        return
    state["entries"].discard(entry_id)
    if state["entries"] or not state["panel"]:
        return
    try:
        from homeassistant.components import frontend  # noqa: PLC0415

        frontend.async_remove_panel(hass, PANEL_URL_PATH)
    except Exception:  # noqa: BLE001
        _LOGGER.debug("AI Plugin: history panel not removed", exc_info=True)
    state["panel"] = False
