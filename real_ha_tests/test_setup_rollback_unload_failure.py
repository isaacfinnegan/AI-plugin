"""Failed setup whose platform rollback cannot unload, on a real Home Assistant core.

When a platform forward fails after an earlier platform loaded, rollback asks
Home Assistant to unload the platforms. If that unload refuses (returns False)
or raises, the first platform is still loaded and its entity still reads the
entry's runtime data, so setup must not release those resources, and must still
surface the original forwarding failure. A later setup releases them once the
platforms can be unloaded.
"""

from __future__ import annotations

import logging
from types import MappingProxyType
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio

import custom_components.ai_plugin as integration
from custom_components.ai_plugin.const import DOMAIN
from ha_harness import start_world, stop_world

FORWARD_FAILURE = "injected forwarding failure"


@pytest_asyncio.fixture
async def world(tmp_path):
    from homeassistant.helpers import frame

    instance = await start_world(str(tmp_path))
    frame.async_setup(instance.hass)
    try:
        yield instance
    finally:
        await stop_world(instance)


def _entry(unique_id: str):
    from homeassistant.config_entries import ConfigEntry

    return ConfigEntry(
        domain=DOMAIN, title="Rollback", data={},
        options={"memory_enabled": False, "diary_enabled": False},
        source="user", unique_id=unique_id, version=1, minor_version=1,
        discovery_keys=MappingProxyType({}), subentries_data=None,
    )


def _loaded_platforms(hass, entry) -> list[tuple[str, int]]:
    """The entity platforms Home Assistant itself reports loaded for the entry."""
    from homeassistant.helpers.entity_platform import async_get_platforms

    return sorted(
        (platform.domain, len(platform.entities))
        for platform in async_get_platforms(hass, DOMAIN)
        if platform.config_entry is not None
        and platform.config_entry.entry_id == entry.entry_id
    )


class _Spies:
    """Call-through counters on the releases rollback must not perform."""

    def __init__(self) -> None:
        self.mcp_teardown = 0
        self.scheduler_unload = 0

    def patches(self):
        spies = self
        mcp_teardown = integration.MCPToolRegistry.async_teardown
        scheduler_unload = integration.Scheduler.async_unload

        async def teardown(this, *args, **kwargs):
            spies.mcp_teardown += 1
            return await mcp_teardown(this, *args, **kwargs)

        def unload(this, *args, **kwargs):
            spies.scheduler_unload += 1
            return scheduler_unload(this, *args, **kwargs)

        return (
            patch.object(integration.MCPToolRegistry, "async_teardown", teardown),
            patch.object(integration.Scheduler, "async_unload", unload),
        )


async def _fail_during_setup(world, entry, unload_platforms, caplog):
    """Add the entry; the second platform forward fails, then rollback runs."""
    from homeassistant.const import Platform

    hass = world.hass
    forward = hass.config_entries.async_forward_entry_setups
    forwarded: list = []

    async def fail_second(config_entry, platforms):
        forwarded.extend(platforms)
        if platforms == [Platform.AI_TASK]:
            assert hass.states.get("conversation.rollback") is not None
            raise RuntimeError(FORWARD_FAILURE)
        await forward(config_entry, platforms)
        await hass.async_block_till_done()

    spies = _Spies()
    teardown_patch, unload_patch = spies.patches()
    caplog.set_level(logging.DEBUG)
    with (
        patch.object(hass.config_entries, "async_forward_entry_setups", fail_second),
        patch.object(hass.config_entries, "async_unload_platforms", unload_platforms),
        teardown_patch,
        unload_patch,
    ):
        await hass.config_entries.async_add(entry)
        await hass.async_block_till_done()
    assert forwarded == [Platform.CONVERSATION, Platform.AI_TASK]
    return spies


def _original_failure_logged(caplog) -> bool:
    """Home Assistant logs the exception that escaped async_setup_entry."""
    return any(
        record.name == "homeassistant.config_entries"
        and record.exc_info is not None
        and isinstance(record.exc_info[1], RuntimeError)
        and str(record.exc_info[1]) == FORWARD_FAILURE
        for record in caplog.records
    )


def _assert_preserved(world, entry, spies, runtime) -> None:
    from homeassistant.config_entries import ConfigEntryState

    hass = world.hass
    assert entry.state is ConfigEntryState.SETUP_ERROR
    # The real core still reports the conversation platform loaded with its entity.
    assert _loaded_platforms(hass, entry) == [("conversation", 1)]
    state = hass.states.get("conversation.rollback")
    assert state is not None and state.state != "unavailable"
    # Its runtime data and every resource acquired before the failure are intact.
    assert hass.data[DOMAIN][entry.entry_id] is runtime
    assert spies.mcp_teardown == 0
    assert spies.scheduler_unload == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["refuses", "raises"])
async def test_unload_failure_preserves_resources_and_original_failure(
    world, caplog, mode
):
    from homeassistant.const import Platform

    hass = world.hass
    entry = _entry(f"unload-{mode}")
    if mode == "refuses":
        unload = AsyncMock(return_value=False)
    else:
        unload = AsyncMock(side_effect=OSError("unload boom"))

    spies = await _fail_during_setup(world, entry, unload, caplog)

    unload.assert_awaited_once_with(entry, [Platform.CONVERSATION, Platform.AI_TASK])
    runtime = hass.data[DOMAIN][entry.entry_id]
    _assert_preserved(world, entry, spies, runtime)
    assert runtime["history"].begin_turn("conversation", "still usable") is not None
    # Home Assistant saw the forwarding failure, not the unload problem; a
    # raising unload is logged but never substituted for it.
    assert _original_failure_logged(caplog)
    expected = "platform rollback failed" if mode == "raises" else "rollback was incomplete"
    assert any(expected in r.getMessage() for r in caplog.records)
    assert any("keeping entry resources" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_retry_releases_kept_resources_once_platforms_unload(world, caplog):
    from homeassistant.config_entries import ConfigEntryState

    hass = world.hass
    entry = _entry("unload-retry")
    spies = await _fail_during_setup(world, entry, AsyncMock(return_value=False), caplog)
    kept = hass.data[DOMAIN][entry.entry_id]
    turn = kept["history"].begin_turn("conversation", "hello")
    assert turn is not None
    _assert_preserved(world, entry, spies, kept)

    # Platforms can unload now: the next setup (a real reload) releases the kept
    # resources exactly once, then sets up cleanly with fresh ones.
    teardown_patch, unload_patch = spies.patches()
    with teardown_patch, unload_patch:
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert spies.mcp_teardown == 1
    assert spies.scheduler_unload == 1
    assert not turn.active
    assert hass.data[DOMAIN][entry.entry_id] is not kept
    # STT registers no entity unless voice ID is enabled, but its platform loads.
    assert _loaded_platforms(hass, entry) == [("ai_task", 1), ("binary_sensor", 2), ("conversation", 1), ("sensor", 4), ("stt", 0)]

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.entry_id not in hass.data[DOMAIN]
    assert _loaded_platforms(hass, entry) == []


@pytest.mark.asyncio
async def test_retry_refuses_while_platforms_still_loaded(world, caplog):
    hass = world.hass
    entry = _entry("unload-still-stuck")
    spies = await _fail_during_setup(world, entry, AsyncMock(return_value=False), caplog)
    kept = hass.data[DOMAIN][entry.entry_id]

    # Unload still refuses: a second setup must neither stack a new runtime on
    # the loaded platform nor release the one it uses.
    teardown_patch, unload_patch = spies.patches()
    with (
        patch.object(
            hass.config_entries, "async_unload_platforms", AsyncMock(return_value=False)
        ),
        teardown_patch,
        unload_patch,
    ):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    _assert_preserved(world, entry, spies, kept)


@pytest.mark.asyncio
async def test_successful_rollback_still_releases_everything(world, caplog):
    """Control: when the platforms do unload, nothing is kept."""
    hass = world.hass
    entry = _entry("unload-ok")
    spies = await _fail_during_setup(
        world, entry, hass.config_entries.async_unload_platforms, caplog
    )
    assert entry.entry_id not in hass.data.get(DOMAIN, {})
    assert spies.mcp_teardown == 1
    assert spies.scheduler_unload == 1
    assert _original_failure_logged(caplog)
    state = hass.states.get("conversation.rollback")
    assert state is None or (state.state == "unavailable" and state.attributes.get("restored"))
    assert _loaded_platforms(hass, entry) == []
