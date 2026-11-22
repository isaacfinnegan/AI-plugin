"""Config entry lifecycle regression tests."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.ai_plugin import async_setup_entry, async_unload_entry
from custom_components.ai_plugin.const import DOMAIN
from custom_components.ai_plugin.history import HistoryStore


@pytest.mark.asyncio
async def test_failed_platform_unload_preserves_entry(monkeypatch):
    history = HistoryStore()
    turn = history.begin_turn("conversation", "hello")
    mcp = SimpleNamespace(async_teardown=AsyncMock())
    scheduler = SimpleNamespace(async_unload=Mock())
    runtime = {"history": history, "mcp": mcp, "scheduler": scheduler}
    hass = SimpleNamespace(
        data={DOMAIN: {"entry": runtime}},
        config_entries=SimpleNamespace(async_unload_platforms=AsyncMock(return_value=False)),
    )
    assert not await async_unload_entry(hass, SimpleNamespace(entry_id="entry"))
    assert hass.data[DOMAIN]["entry"] is runtime
    assert turn.active
    mcp.async_teardown.assert_not_awaited()
    scheduler.async_unload.assert_not_called()


@pytest.mark.asyncio
async def test_setup_failure_rolls_back_acquired_resources(monkeypatch):
    import custom_components.ai_plugin as integration
    from custom_components.ai_plugin import history_api

    mcp = SimpleNamespace(async_setup=AsyncMock(), async_teardown=AsyncMock())
    scheduler = SimpleNamespace(async_load=AsyncMock(), async_unload=Mock())
    loaded = lambda: SimpleNamespace(async_load=AsyncMock())
    monkeypatch.setattr(integration, "MCPToolRegistry", lambda *a, **kw: mcp)
    monkeypatch.setattr(integration, "HassToolSource", lambda hass, entry: object())
    monkeypatch.setattr(integration, "_own_hosts", lambda hass: frozenset())
    monkeypatch.setattr(integration, "HALocalToolRegistry", lambda hass: object())
    monkeypatch.setattr(integration, "VoiceIDManager", lambda *a: loaded())
    monkeypatch.setattr(integration, "Scheduler", lambda *a: scheduler)
    monkeypatch.setattr(integration, "DiaryManager", lambda *a: loaded())
    ui_setup = AsyncMock()
    ui_teardown = Mock()
    monkeypatch.setattr(history_api, "async_setup_history_ui", ui_setup)
    monkeypatch.setattr(history_api, "async_teardown_history_ui", ui_teardown)
    hass = SimpleNamespace(
        data={}, config=SimpleNamespace(config_dir="."),
        config_entries=SimpleNamespace(
            async_forward_entry_setups=AsyncMock(side_effect=[None, RuntimeError("failed")]),
            async_unload_platforms=AsyncMock(return_value=True),
        ),
    )
    entry = SimpleNamespace(entry_id="entry", options={"memory_enabled": False})
    with pytest.raises(RuntimeError, match="failed"):
        await async_setup_entry(hass, entry)
    assert "entry" not in hass.data[DOMAIN]
    hass.config_entries.async_unload_platforms.assert_awaited_once_with(
        entry, integration.PLATFORMS[:2]
    )
    ui_teardown.assert_called_once_with(hass, "entry")
    scheduler.async_unload.assert_called_once()
    mcp.async_teardown.assert_awaited_once()
