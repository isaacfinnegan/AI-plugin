"""Entry teardown contracts using a real Home Assistant core."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from custom_components.ai_plugin import async_unload_entry
from custom_components.ai_plugin.const import DOMAIN
from custom_components.ai_plugin.history import HistoryStore
from ha_harness import start_world, stop_world


@pytest.mark.asyncio
async def test_failed_then_successful_unload_preserves_other_entry(tmp_path):
    world = await start_world(str(tmp_path))
    try:
        hass = world.hass
        history = HistoryStore()
        turn = history.begin_turn("conversation", "hello")
        assert turn is not None
        mcp = SimpleNamespace(async_teardown=AsyncMock())
        scheduler = SimpleNamespace(async_unload=Mock())
        runtime = {"history": history, "mcp": mcp, "scheduler": scheduler}
        other = {"history": HistoryStore()}
        hass.data[DOMAIN] = {"one": runtime, "two": other}
        entry = SimpleNamespace(entry_id="one")
        with patch.object(
            hass.config_entries, "async_unload_platforms",
            new=AsyncMock(side_effect=[False, True]),
        ):
            assert not await async_unload_entry(hass, entry)
            assert hass.data[DOMAIN]["one"] is runtime
            assert turn.active
            mcp.async_teardown.assert_not_awaited()
            assert await async_unload_entry(hass, entry)
        assert "one" not in hass.data[DOMAIN]
        assert hass.data[DOMAIN]["two"] is other
        assert not turn.active
        scheduler.async_unload.assert_called_once()
        mcp.async_teardown.assert_awaited_once()
    finally:
        await stop_world(world)


@pytest.mark.asyncio
async def test_real_config_entry_setup_reload_and_unload(tmp_path):
    from types import MappingProxyType

    from homeassistant.config_entries import ConfigEntry, ConfigEntryState
    from homeassistant.helpers import frame

    world = await start_world(str(tmp_path))
    try:
        hass = world.hass
        frame.async_setup(hass)
        entry = ConfigEntry(
            domain=DOMAIN, title="Lifecycle", data={},
            options={"memory_enabled": False, "diary_enabled": False},
            source="user", unique_id="lifecycle", version=1, minor_version=1,
            discovery_keys=MappingProxyType({}), subentries_data=None,
        )
        await hass.config_entries.async_add(entry)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        first = hass.data[DOMAIN][entry.entry_id]["history"]
        turn = first.begin_turn("conversation", "hello")
        assert turn is not None
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        assert not turn.active
        assert hass.data[DOMAIN][entry.entry_id]["history"] is not first
        assert await hass.config_entries.async_unload(entry.entry_id)
        assert entry.entry_id not in hass.data[DOMAIN]
    finally:
        await stop_world(world)


@pytest.mark.asyncio
async def test_real_platform_rollback_after_partial_forwarding(tmp_path):
    from types import MappingProxyType

    from homeassistant.config_entries import ConfigEntry, ConfigEntryState
    from homeassistant.const import Platform
    from homeassistant.helpers import frame

    world = await start_world(str(tmp_path))
    try:
        hass = world.hass
        frame.async_setup(hass)
        entry = ConfigEntry(
            domain=DOMAIN, title="Rollback", data={},
            options={"memory_enabled": False, "diary_enabled": False},
            source="user", unique_id="rollback", version=1, minor_version=1,
            discovery_keys=MappingProxyType({}), subentries_data=None,
        )
        forward = hass.config_entries.async_forward_entry_setups
        observed = []

        async def fail_second(config_entry, platforms):
            observed.extend(platforms)
            if platforms == [Platform.AI_TASK]:
                assert hass.states.get("conversation.rollback") is not None
                raise RuntimeError("injected forwarding failure")
            await forward(config_entry, platforms)
            await hass.async_block_till_done()

        with patch.object(hass.config_entries, "async_forward_entry_setups", fail_second):
            await hass.config_entries.async_add(entry)
        await hass.async_block_till_done()
        assert observed == [Platform.CONVERSATION, Platform.AI_TASK]
        assert entry.state is ConfigEntryState.SETUP_ERROR
        state = hass.states.get("conversation.rollback")
        # HA retains a restored, unavailable registry state after entity removal.
        assert state is None or (state.state == "unavailable" and state.attributes.get("restored"))
        assert entry.entry_id not in hass.data[DOMAIN]
    finally:
        await stop_world(world)
