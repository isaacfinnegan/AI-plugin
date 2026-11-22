"""Real-core checks for entry-owned Home Assistant API policy."""

from types import SimpleNamespace

import pytest
import pytest_asyncio

from custom_components.ai_plugin.ha_policy import DEFAULT, POLICY_KEY, REVIEW, sync_issue
from custom_components.ai_plugin.tools.ha_llm import HassToolSource
from real_ha_tests.ha_harness import start_world, stop_world


@pytest_asyncio.fixture
async def world(tmp_path):
    instance = await start_world(str(tmp_path))
    try:
        yield instance
    finally:
        await stop_world(instance)


@pytest.mark.asyncio
async def test_real_issue_and_assist_policy(world):
    from homeassistant.helpers import issue_registry as ir

    entry = SimpleNamespace(entry_id="policy-test", options={POLICY_KEY: dict(REVIEW)})
    sync_issue(world.hass, entry)
    registry = ir.async_get(world.hass)
    assert registry.async_get_issue("ai_plugin", "ha_api_policy_policy-test") is not None
    source = HassToolSource(world.hass, entry)
    assert not await source.async_refresh_tools()
    entry.options[POLICY_KEY] = dict(DEFAULT)
    sync_issue(world.hass, entry)
    assert registry.async_get_issue("ai_plugin", "ha_api_policy_policy-test") is None
    assert await source.async_refresh_tools()
    assert source.tools


@pytest.mark.asyncio
async def test_real_v1_entry_migrates_to_explicit_policy(world):
    from types import MappingProxyType

    from homeassistant.config_entries import ConfigEntry
    from homeassistant.helpers import issue_registry as ir

    from custom_components.ai_plugin import async_migrate_entry
    from custom_components.ai_plugin.const import DOMAIN

    def v1_entry(unique_id):
        return ConfigEntry(
            domain=DOMAIN, title=unique_id, data={}, options={"unrelated": "kept"},
            source="user", unique_id=unique_id, version=1, minor_version=1,
            discovery_keys=MappingProxyType({}), subentries_data=None,
        )

    # No HA MCP server configured: the legacy behaviour was unrestricted Assist.
    entry = v1_entry("migrate-default")
    world.hass.config_entries._entries[entry.entry_id] = entry
    assert await async_migrate_entry(world.hass, entry)
    assert entry.version == 2
    assert entry.options[POLICY_KEY] == DEFAULT and entry.options["unrelated"] == "kept"
    sync_issue(world.hass, entry)
    assert ir.async_get(world.hass).async_get_issue("ai_plugin", f"ha_api_policy_{entry.entry_id}") is None

    # An ambiguous legacy policy (two MCP servers) is not guessed: it needs review.
    first, second = (
        ConfigEntry(
            domain="mcp_server", title=name, data={}, options={}, source="user",
            unique_id=name, version=1, minor_version=1,
            discovery_keys=MappingProxyType({}), subentries_data=None,
        )
        for name in ("one", "two")
    )
    for mcp in (first, second):
        world.hass.config_entries._entries[mcp.entry_id] = mcp
    ambiguous = v1_entry("migrate-review")
    world.hass.config_entries._entries[ambiguous.entry_id] = ambiguous
    assert await async_migrate_entry(world.hass, ambiguous)
    assert ambiguous.options[POLICY_KEY] == REVIEW
    sync_issue(world.hass, ambiguous)
    assert ir.async_get(world.hass).async_get_issue("ai_plugin", f"ha_api_policy_{ambiguous.entry_id}") is not None
    assert not await HassToolSource(world.hass, ambiguous).async_refresh_tools()

    # A future-version entry is refused rather than downgraded.
    future = ConfigEntry(
        domain=DOMAIN, title="future", data={}, options={}, source="user",
        unique_id="future", version=3, minor_version=1,
        discovery_keys=MappingProxyType({}), subentries_data=None,
    )
    assert not await async_migrate_entry(world.hass, future)
    assert future.version == 3 and POLICY_KEY not in future.options
