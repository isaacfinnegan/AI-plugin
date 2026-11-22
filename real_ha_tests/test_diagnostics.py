"""Diagnostics privacy contract against real Home Assistant, not stubs."""

import json
from types import SimpleNamespace

import pytest

from custom_components.ai_plugin.const import DOMAIN
from custom_components.ai_plugin.diagnostics import async_get_config_entry_diagnostics
from custom_components.ai_plugin.history import HistoryStore
from real_ha_tests.ha_harness import EXPECTED_VERSION


@pytest.mark.asyncio
async def test_diagnostics_allowlist_and_canaries():
    canaries = [
        "SECRET_CANARY", "PROMPT_CANARY", "RESPONSE_CANARY", "https://private.invalid",
        "USER_ID_CANARY", "EXCEPTION_CANARY", "TOOL_ARGUMENT_CANARY", "TOOL_RESULT_CANARY",
    ]
    history = HistoryStore()
    turn = history.begin_turn(canaries[4], canaries[1])
    assert turn is not None
    turn.complete(canaries[2])
    entry = SimpleNamespace(
        entry_id=canaries[4],
        data={"nested": {"api_key": canaries[0]}, "extra": canaries[3]},
        options={
            "memory_enabled": True,
            "diary_enabled": False,
            "voice_id_enabled": canaries[0],
            "web_search_enabled": True,
            "unrelated": {"prompt": canaries[1], "url": canaries[3]},
        },
    )
    runtime = {
        "history": history, "memory": object(), "mcp": object(),
        "nested": {"exception": RuntimeError(canaries[5]), "tools": canaries[6:]},
    }
    hass = SimpleNamespace(data={DOMAIN: {entry.entry_id: runtime}})
    result = await async_get_config_entry_diagnostics(hass, entry)
    serialized = json.dumps(result, sort_keys=True)
    assert all(canary not in serialized for canary in canaries)
    assert result == {
        "home_assistant_version": EXPECTED_VERSION,
        "features": {
            "diary_enabled": False, "memory_enabled": True,
            "voice_id_enabled": None, "web_search_enabled": True,
        },
        "runtime": {
            "entry_data_present": True,
            "components_present": {
                "mcp": True, "memory": True, "ha_local": False,
                "voice_id": False, "scheduler": False, "diary": False,
                "history": True,
            },
            "component_count": 3,
        },
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("domain_data", [None, {}, {"entry": None}, {"entry": {}}])
async def test_diagnostics_unloaded_and_partial(domain_data):
    entry = SimpleNamespace(entry_id="entry", options={}, data={})
    result = await async_get_config_entry_diagnostics(
        SimpleNamespace(data={DOMAIN: domain_data}), entry
    )
    assert result["runtime"]["entry_data_present"] is (domain_data == {"entry": {}})
    assert result["runtime"]["component_count"] == 0
    assert not any(result["runtime"]["components_present"].values())
    json.dumps(result)
