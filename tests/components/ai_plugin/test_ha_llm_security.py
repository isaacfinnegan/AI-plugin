"""Regression tests for current HA tool policy checks."""

import logging
from types import SimpleNamespace
from unittest.mock import patch

from custom_components.ai_plugin.ha_policy import DEFAULT, POLICY_KEY
from custom_components.ai_plugin.tools import ha_llm
from .test_ha_llm import _Tool, _fake_llm, _source


async def test_forged_or_ambiguous_tool_is_not_called():
    for tools, name in [([_Tool("allowed")], "other"), ([_Tool("same"), _Tool("same")], "same")]:
        fake, seen = _fake_llm(tools)
        with patch.object(ha_llm, "_llm", lambda: fake):
            result = await _source(fake).call_tool(name, {}, user_id="u1")
        assert "denied" in result
        assert "input" not in seen


async def test_read_only_change_denies_write_at_dispatch():
    entry = SimpleNamespace(options={POLICY_KEY: dict(DEFAULT)})
    fake, seen = _fake_llm([_Tool("write")])
    with patch.object(ha_llm, "_llm", lambda: fake), patch.object(
        ha_llm, "_to_openapi", lambda params, ser: dict(params)
    ):
        source = _source(fake, entry)
        await source.async_refresh_tools()
        assert [tool.name for tool in source.tools] == ["write"]
        entry.options[POLICY_KEY] = {**DEFAULT, "read_only": True}
        assert "denied" in await source.call_tool("write", {}, user_id="u1")
    assert "input" not in seen


async def test_unavailable_selected_api_does_not_fallback():
    entry = SimpleNamespace(options={POLICY_KEY: dict(DEFAULT)})
    fake, seen = _fake_llm([])

    async def fail(hass, apis, context):
        seen.setdefault("apis", []).append(apis)
        raise ValueError("unavailable")

    fake.async_get_api = fail
    with patch.object(ha_llm, "_llm", lambda: fake):
        result = await _source(fake, entry).call_tool("write", {}, user_id="u1")
    assert "failed" in result
    assert seen["apis"] == ["assist"]


_CANARIES = ("CANARY-ARG-secret", "CANARY-DEVICE-sat9", "CANARY-USER-u77")


async def test_debug_logs_hold_no_arguments_device_or_user_on_allow(caplog):
    fake, _ = _fake_llm([_Tool("allowed")], result={"ok": True})
    with patch.object(ha_llm, "_llm", lambda: fake), caplog.at_level(logging.DEBUG):
        await _source(fake).call_tool(
            "allowed", {"name": _CANARIES[0]}, device_id=_CANARIES[1], user_id=_CANARIES[2]
        )
    assert any("allowed" in r.getMessage() for r in caplog.records)
    for canary in _CANARIES:
        assert canary not in caplog.text


async def test_debug_logs_hold_no_arguments_device_or_user_on_deny(caplog):
    fake, seen = _fake_llm([_Tool("allowed")])
    with patch.object(ha_llm, "_llm", lambda: fake), caplog.at_level(logging.DEBUG):
        result = await _source(fake).call_tool(
            "forged", {"name": _CANARIES[0]}, device_id=_CANARIES[1], user_id=_CANARIES[2]
        )
    assert "denied" in result and "input" not in seen
    for canary in _CANARIES:
        assert canary not in caplog.text


async def test_userless_call_is_denied_before_any_api_or_tool_runs():
    for kwargs in ({}, {"user_id": ""}, {"device_id": "sat1"}):
        fake, seen = _fake_llm([_Tool("allowed")], result={"ok": True})
        with patch.object(ha_llm, "_llm", lambda: fake):
            result = await _source(fake).call_tool("allowed", {}, **kwargs)
        assert "denied" in result and "no authenticated user" in result
        assert "input" not in seen and "contexts" not in seen


async def test_a_context_with_a_user_is_accepted_without_user_id():
    from custom_components.ai_plugin.tools.ha_llm import Context

    fake, seen = _fake_llm([_Tool("allowed")], result={"ok": True})
    ctx = Context(user_id="u9")
    with patch.object(ha_llm, "_llm", lambda: fake):
        result = await _source(fake).call_tool("allowed", {}, context=ctx)
    assert result == '{"ok": true}'
    assert seen["input"].tool_name == "allowed"


def test_shortcut_exposure_check_fails_closed_on_helper_error(monkeypatch):
    from custom_components.ai_plugin.shortcuts import registry

    def broken(*_args):
        raise RuntimeError("exposure registry unavailable")

    monkeypatch.setattr(registry, "async_should_expose", broken)
    assert registry.is_exposed(object(), "light.kitchen") is False
    monkeypatch.setattr(registry, "async_should_expose", lambda *_: True)
    assert registry.is_exposed(object(), "light.kitchen") is True
    monkeypatch.setattr(registry, "async_should_expose", lambda *_: False)
    assert registry.is_exposed(object(), "light.kitchen") is False
