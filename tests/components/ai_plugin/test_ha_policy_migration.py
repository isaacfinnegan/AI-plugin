"""Entry-owned HA policy migration and dispatch regressions."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from custom_components.ai_plugin import async_migrate_entry
from custom_components.ai_plugin.ha_policy import DEFAULT, POLICY_KEY, REVIEW, legacy_policy
from custom_components.ai_plugin.tools import ha_llm
from .test_ha_llm import _Tool, _fake_llm


def hass_with(entries):
    hass = MagicMock()
    hass.config_entries.async_entries.return_value = entries
    return hass


def mcp(data=None, options=None):
    return SimpleNamespace(data=data or {}, options=options or {})


@pytest.mark.parametrize(("entries", "expected"), [
    ([], DEFAULT),
    ([mcp()], DEFAULT),
    ([mcp({"llm_hass_api": "stateless_assist", "read_only": True})],
     {"status": "active", "api": "assist", "read_only": True}),
    ([mcp({"llm_hass_api": ["assist"]})], DEFAULT),
    ([mcp({"llm_hass_api": "homeassistant"})], REVIEW),
    ([mcp({"llm_hass_api": ["assist", "other"]})], REVIEW),
    ([mcp({"read_only": "false"})], REVIEW),
    ([mcp(), mcp()], REVIEW),
])
def test_migration_policy(entries, expected):
    assert legacy_policy(hass_with(entries)) == expected


async def test_migrate_preserves_options_and_versions():
    hass = hass_with([mcp({"read_only": True})])
    entry = SimpleNamespace(version=1, options={"unrelated": "kept"})
    assert await async_migrate_entry(hass, entry)
    hass.config_entries.async_update_entry.assert_called_once_with(
        entry, options={"unrelated": "kept", POLICY_KEY: {
            "status": "active", "api": "assist", "read_only": True}}, version=2
    )


async def test_invalid_policy_revokes_cached_tools_and_calls():
    fake, seen = _fake_llm([_Tool("write")], result={"ok": True})
    entry = SimpleNamespace(options={POLICY_KEY: dict(DEFAULT)})
    with patch.object(ha_llm, "_llm", lambda: fake), patch.object(
        ha_llm, "_to_openapi", lambda params, ser: dict(params)
    ):
        source = ha_llm.HassToolSource(hass_with([]), entry)
        await source.async_refresh_tools()
        assert source.tools
        entry.options[POLICY_KEY] = dict(REVIEW)
        await source.async_refresh_tools()
        assert not source.tools
        assert "failed" in await source.call_tool("write", {}, user_id="u1")
    assert "input" not in seen


async def test_read_only_changed_before_dispatch():
    fake, seen = _fake_llm([_Tool("write")])
    entry = SimpleNamespace(options={POLICY_KEY: dict(DEFAULT)})
    with patch.object(ha_llm, "_llm", lambda: fake):
        source = ha_llm.HassToolSource(hass_with([]), entry)
        entry.options[POLICY_KEY] = {**DEFAULT, "read_only": True}
        assert "denied" in await source.call_tool("write", {}, user_id="u1")
    assert "input" not in seen



def test_issue_lifecycle(monkeypatch):
    from homeassistant import helpers
    from custom_components.ai_plugin.ha_policy import sync_issue

    registry = SimpleNamespace(
        IssueSeverity=SimpleNamespace(WARNING="warning"),
        async_create_issue=MagicMock(), async_delete_issue=MagicMock(),
    )
    monkeypatch.setattr(helpers, "issue_registry", registry)
    hass = hass_with([])
    entry = SimpleNamespace(entry_id="entry", options={POLICY_KEY: dict(REVIEW)})
    sync_issue(hass, entry)
    registry.async_create_issue.assert_called_once()
    entry.options[POLICY_KEY] = dict(DEFAULT)
    sync_issue(hass, entry)
    registry.async_delete_issue.assert_called_once_with(hass, "ai_plugin", "ha_api_policy_entry")
