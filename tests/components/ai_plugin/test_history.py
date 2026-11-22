"""Tests for the bounded in-memory Assist history store."""

from datetime import datetime, timezone

from custom_components.ai_plugin.history import HistoryLimits, HistoryStore


def test_limits_eviction_and_clear_invalidate_handles():
    now = [0.0]
    store = HistoryStore(
        HistoryLimits(max_groups=1, max_turns=1, max_events=1, max_text_bytes=4),
        clock=lambda: now[0],
        utcnow=lambda: datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    first = store.begin_turn("first", "ééé")
    group_id = store.list_groups()[0]["group_id"]
    first.add_partial("🙂x")
    first.event("tool_start", tool="secret-token")
    first.event("tool_end")
    turn = store.get_group(group_id)["turns"][0]
    assert turn["prompt"] == "éé" and turn["prompt_truncated"]
    assert turn["partial"] == "🙂" and turn["partial_truncated"]
    assert turn["events"][0]["tool"] == "other"
    assert turn["events_dropped"] == 1
    second = store.begin_turn("first", "next")
    assert not first.active
    now[0] = 0.25
    second.complete("done")
    second.cancel()
    turn = store.get_group(group_id)["turns"][0]
    assert turn["state"] == "completed" and turn["elapsed_ms"] == 250
    third = store.begin_turn("second", "prompt")
    assert store.get_group(group_id) is None
    store.clear()
    third.complete("must not reappear")
    assert store.list_groups() == []


def test_interleaved_turns_are_isolated():
    store = HistoryStore()
    first = store.begin_turn("one", "one")
    second = store.begin_turn("two", "two")
    first.add_partial("partial")
    second.complete("second final")
    first.cancel()
    groups = store.list_groups()
    turns = [store.get_group(group["group_id"])["turns"][0] for group in groups]
    by_prompt = {turn["prompt"]: turn for turn in turns}
    assert by_prompt["one"]["state"] == "cancelled"
    assert by_prompt["one"]["partial"] == "partial"
    assert by_prompt["two"]["final"] == "second final"


def test_api_admin_guard_and_entry_isolation():
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from custom_components.ai_plugin import history_api
    from custom_components.ai_plugin.const import DOMAIN

    one, two = HistoryStore(), HistoryStore()
    one.begin_turn("session", "private")
    gid = one.list_groups()[0]["group_id"]
    hass = MagicMock()
    hass.data = {DOMAIN: {"one": {"history": one}, "two": {"history": two}}}
    connection = MagicMock(user=SimpleNamespace(is_admin=False))
    for command, message in [
        (history_api.ws_history_list, {"id": 1, "type": "ai_plugin/history/list", "entry_id": "one"}),
        (history_api.ws_history_get, {"id": 2, "type": "ai_plugin/history/get", "entry_id": "one", "group_id": gid}),
        (history_api.ws_history_clear, {"id": 3, "type": "ai_plugin/history/clear", "entry_id": "one"}),
    ]:
        command(hass, connection, message)
    assert connection.send_error.call_count == 3
    assert one.list_groups()
    hass.config_entries.async_get_entry.assert_not_called()
    connection.user.is_admin = True
    history_api.ws_history_get(hass, connection, {"id": 4, "type": "ai_plugin/history/get", "entry_id": "two", "group_id": gid})
    assert connection.send_error.call_args.args[1] == "not_found"
    history_api.ws_history_clear(hass, connection, {"id": 5, "type": "ai_plugin/history/clear", "entry_id": "one", "extra": 1})
    assert connection.send_error.call_args.args[1] == "invalid_format"
    assert one.list_groups()
    history_api.ws_history_clear(hass, connection, {"id": 6, "type": "ai_plugin/history/clear", "entry_id": "one"})
    assert not one.list_groups()


async def test_capture_stream_and_safe_failure(hass):
    from homeassistant.components.conversation import ChatLog
    from custom_components.ai_plugin.const import DOMAIN
    from custom_components.ai_plugin.exceptions import OrchestratorError
    from .test_llm_wait_filler import _entity, _input, _VoiceOrchestrator

    orch = _VoiceOrchestrator()
    entity = _entity(hass, enabled=True, orchestrator=orch)
    store = HistoryStore()
    hass.data.setdefault(DOMAIN, {})[entity._entry.entry_id] = {"history": store}
    chat = ChatLog("filler-conversation")
    chat.delta_listener = lambda *args: None
    await entity._async_handle_message(_input(), chat)
    group = store.list_groups()[0]
    turn = store.get_group(group["group_id"])["turns"][0]
    assert turn["state"] == "completed"
    assert turn["final"] == "The answer."
    assert "Okay, one moment." in turn["partial"]
    orch.async_process.side_effect = OrchestratorError("SECRET_CANARY")
    await entity._async_handle_message(_input(), ChatLog("filler-conversation"))
    turn = store.get_group(group["group_id"])["turns"][-1]
    assert turn["state"] == "failed" and turn["error"] == "orchestrator_error"
    assert "SECRET_CANARY" not in str(turn)


async def test_cancelled_turn_and_clear_during_request(hass):
    import asyncio
    from homeassistant.components.conversation import ChatLog
    from custom_components.ai_plugin.const import DOMAIN
    from .test_llm_wait_filler import _entity, _input, _VoiceOrchestrator

    orch = _VoiceOrchestrator()
    entity = _entity(hass, enabled=False, orchestrator=orch)
    store = HistoryStore()
    hass.data.setdefault(DOMAIN, {})[entity._entry.entry_id] = {"history": store}
    started = asyncio.Event()
    async def wait(**kwargs):
        kwargs["on_delta"]("released")
        started.set()
        await asyncio.Future()
    orch.async_process.side_effect = wait
    task = asyncio.create_task(entity._async_handle_message(_input(), ChatLog("filler-conversation")))
    await started.wait()
    gid = store.list_groups()[0]["group_id"]
    task.cancel()
    import pytest
    with pytest.raises(asyncio.CancelledError):
        await task
    turn = store.get_group(gid)["turns"][0]
    assert turn["state"] == "cancelled" and turn["partial"] == "released"

    started.clear()
    task = asyncio.create_task(entity._async_handle_message(_input(), ChatLog("filler-conversation")))
    await started.wait()
    store.clear()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not store.list_groups()


async def test_streaming_parity_with_and_without_history(hass):
    from homeassistant.components.conversation import ChatLog
    from custom_components.ai_plugin.const import DOMAIN
    from .test_llm_wait_filler import _entity, _input, _VoiceOrchestrator

    results = []
    for recording in (False, True):
        orch = _VoiceOrchestrator()
        async def process(**kwargs):
            kwargs["on_delta"]("first ")
            kwargs["on_delta"]("second")
            return "first second"
        orch.async_process.side_effect = process
        entity = _entity(hass, enabled=False, orchestrator=orch)
        store = HistoryStore()
        hass.data.setdefault(DOMAIN, {})[entity._entry.entry_id] = (
            {"history": store} if recording else {}
        )
        chat = ChatLog("filler-conversation")
        result = await entity._async_handle_message(_input(), chat)
        results.append((result.response.speech, list(chat.deltas), orch.async_process.await_count))
        if recording:
            gid = store.list_groups()[0]["group_id"]
            turn = store.get_group(gid)["turns"][0]
            assert turn["partial"] == "first second"
            assert turn["final"] == "first second"
    assert results[0] == results[1]
    assert results[0][1:] == (["first ", "second"], 1)


def test_event_metadata_is_allowlisted_and_span_does_not_leak():
    from custom_components.ai_plugin.history import span
    store = HistoryStore()
    turn = store.begin_turn("id", "ordinary prompt")
    token = turn.activate()
    try:
        turn.event("SECRET_KIND", branch="https://secret", category="SECRET_HEADER",
                   tool="SECRET_ARGUMENT", outcome="SECRET_RESULT", error="SECRET_EXCEPTION")
        try:
            with span("tool", tool="SECRET_ARGUMENT"):
                raise ValueError("SECRET_EXCEPTION")
        except ValueError:
            pass
    finally:
        turn.deactivate(token)
    turn.complete("ordinary final")
    gid = store.list_groups()[0]["group_id"]
    events = store.get_group(gid)["turns"][0]["events"]
    assert "SECRET" not in str(events) and "https://" not in str(events)
    assert events[0]["kind"] == "other"
    assert events[1]["span"] == events[2]["span"]
    assert events[2]["outcome"] == "error" and events[2]["error"] == "exception"


async def test_ui_lifecycle_two_entries_and_reload(monkeypatch):
    import sys
    from types import ModuleType, SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    from custom_components.ai_plugin import history_api

    http = ModuleType("homeassistant.components.http")
    http.StaticPathConfig = lambda *args, **kwargs: (args, kwargs)
    panel = ModuleType("homeassistant.components.panel_custom")
    panel.async_register_panel = AsyncMock()
    frontend = ModuleType("homeassistant.components.frontend")
    frontend.async_remove_panel = MagicMock()
    monkeypatch.setitem(sys.modules, http.__name__, http)
    monkeypatch.setitem(sys.modules, panel.__name__, panel)
    monkeypatch.setitem(sys.modules, frontend.__name__, frontend)
    import homeassistant.components as components
    monkeypatch.setattr(components, "panel_custom", panel, raising=False)
    monkeypatch.setattr(components, "frontend", frontend, raising=False)
    register = MagicMock()
    monkeypatch.setattr(history_api.websocket_api, "async_register_command", register)
    hass = SimpleNamespace(data={}, http=SimpleNamespace(async_register_static_paths=AsyncMock()))
    await history_api.async_setup_history_ui(hass, "one")
    await history_api.async_setup_history_ui(hass, "two")
    assert register.call_count == 3
    hass.http.async_register_static_paths.assert_awaited_once()
    panel.async_register_panel.assert_awaited_once()
    assert panel.async_register_panel.await_args.kwargs["require_admin"] is True
    history_api.async_teardown_history_ui(hass, "one")
    frontend.async_remove_panel.assert_not_called()
    history_api.async_teardown_history_ui(hass, "two")
    frontend.async_remove_panel.assert_called_once_with(hass, history_api.PANEL_URL_PATH)
    await history_api.async_setup_history_ui(hass, "one")
    assert register.call_count == 3 and panel.async_register_panel.await_count == 2
    hass.http.async_register_static_paths.assert_awaited_once()


async def test_entry_unload_discards_only_its_store():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    from custom_components.ai_plugin import async_unload_entry
    from custom_components.ai_plugin.const import DOMAIN

    one, two = HistoryStore(), HistoryStore()
    handle = one.begin_turn("same", "first")
    two.begin_turn("same", "second")
    hass = MagicMock()
    hass.data = {DOMAIN: {"one": {"history": one}, "two": {"history": two}}}
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
    assert await async_unload_entry(hass, SimpleNamespace(entry_id="one"))
    handle.complete("late")
    assert not one.list_groups() and one.begin_turn("new", "prompt") is None
    assert two.list_groups() and "two" in hass.data[DOMAIN]


async def test_cancellation_during_chatlog_drain_is_cancelled(hass):
    import asyncio
    import pytest
    from homeassistant.components.conversation import ChatLog
    from custom_components.ai_plugin.const import DOMAIN
    from .test_llm_wait_filler import _entity, _input, _VoiceOrchestrator

    entered = asyncio.Event()
    class BlockedChatLog(ChatLog):
        async def async_add_delta_content_stream(self, agent_id, stream):
            async for delta in stream:
                if delta.get("content"):
                    entered.set()
                    await asyncio.Future()
                yield delta
    orch = _VoiceOrchestrator()
    async def process(**kwargs):
        kwargs["on_delta"]("released")
        return "final"
    orch.async_process.side_effect = process
    entity = _entity(hass, enabled=False, orchestrator=orch)
    store = HistoryStore()
    hass.data.setdefault(DOMAIN, {})[entity._entry.entry_id] = {"history": store}
    task = asyncio.create_task(entity._async_handle_message(_input(), BlockedChatLog("filler-conversation")))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    turn = store.get_group(store.list_groups()[0]["group_id"])["turns"][0]
    assert turn["state"] == "cancelled"
    assert turn["partial"] == "released" and turn["final"] is None


async def test_conversation_logs_do_not_include_prompt_or_exception(hass, caplog):
    import logging
    from homeassistant.components.conversation import ChatLog
    from custom_components.ai_plugin.exceptions import OrchestratorError
    from .test_llm_wait_filler import _entity, _input, _VoiceOrchestrator

    caplog.set_level(logging.INFO)
    orch = _VoiceOrchestrator()
    orch.async_process.side_effect = OrchestratorError("EXCEPTION_SECRET_CANARY")
    entity = _entity(hass, enabled=False, orchestrator=orch)
    user_input = _input()
    user_input.text = "PROMPT_SECRET_CANARY goodbye"
    await entity._async_handle_message(user_input, ChatLog("filler-conversation"))
    assert "PROMPT_SECRET_CANARY" not in caplog.text
    assert "EXCEPTION_SECRET_CANARY" not in caplog.text


async def test_concurrent_ui_setup_registers_once(monkeypatch):
    import asyncio
    import sys
    from types import ModuleType, SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    from custom_components.ai_plugin import history_api
    import homeassistant.components as components

    entered, release = asyncio.Event(), asyncio.Event()
    async def register_static(paths):
        entered.set()
        await release.wait()
    static = AsyncMock(side_effect=register_static)
    http = ModuleType("homeassistant.components.http")
    http.StaticPathConfig = lambda *args, **kwargs: (args, kwargs)
    panel = ModuleType("homeassistant.components.panel_custom")
    panel.async_register_panel = AsyncMock()
    monkeypatch.setitem(sys.modules, http.__name__, http)
    monkeypatch.setitem(sys.modules, panel.__name__, panel)
    monkeypatch.setattr(components, "panel_custom", panel, raising=False)
    register = MagicMock()
    monkeypatch.setattr(history_api.websocket_api, "async_register_command", register)
    hass = SimpleNamespace(data={}, http=SimpleNamespace(async_register_static_paths=static))
    first = asyncio.create_task(history_api.async_setup_history_ui(hass, "one"))
    await entered.wait()
    second = asyncio.create_task(history_api.async_setup_history_ui(hass, "two"))
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(first, second)
    assert static.await_count == 1
    assert panel.async_register_panel.await_count == 1
    assert register.call_count == 3
