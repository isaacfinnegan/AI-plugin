"""Authorization contracts exercised against an isolated real HA core."""

import json
import logging

import pytest
import pytest_asyncio
from homeassistant.core import Context
from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import llm

from custom_components.ai_plugin.tools.ha_llm import llm_context
from custom_components.ai_plugin.shortcuts import registry
from real_ha_tests.ha_harness import make_tool_source, start_world, stop_world, tool_named


@pytest_asyncio.fixture
async def world(tmp_path):
    instance = await start_world(str(tmp_path))
    try:
        yield instance
    finally:
        await stop_world(instance)


def test_context_preserves_original_identity_and_parent():
    original = Context(user_id="actual-user", parent_id="parent")
    built = llm_context(user_id="other-user", device_id="satellite", context=original)
    assert built.context is original
    assert built.context.user_id == "actual-user"
    assert built.context.parent_id == "parent"
    assert built.device_id == "satellite"
    assert llm_context(user_id="fallback").context.user_id == "fallback"


@pytest.mark.asyncio
async def test_real_api_authorization_and_discovery(world):
    source = make_tool_source(world)
    assert await source.async_refresh_tools()
    assert source.ok
    tool_named(source.tools, "HassTurnOn")
    for user in (world.admin, world.member, world.read_only, None):
        uid = user.id if user else None
        api = await llm.async_get_api(world.hass, "assist", world.llm_ctx(uid))
        tool_named(api.tools, "HassTurnOn")


@pytest.mark.skipif(
    not hasattr(llm, "LLM_API_HOME_ASSISTANT"),
    reason="admin-only built-in LLM API (requires_admin) was added after 2025.7",
)
@pytest.mark.asyncio
async def test_real_admin_only_api_is_denied_to_non_admins(world):
    for user in (world.member, None):
        uid = user.id if user else None
        with pytest.raises(Unauthorized):
            await llm.async_get_api(world.hass, "homeassistant", world.llm_ctx(uid))
    api = await llm.async_get_api(world.hass, "homeassistant", world.llm_ctx(world.admin.id))
    assert api.tools


@pytest.mark.asyncio
async def test_permissions_and_real_tool_result(world):
    source = make_tool_source(world)
    await source.async_refresh_tools()
    name = tool_named(source.tools, "HassTurnOn")
    for user in (world.admin, world.member):
        result = await source.call_tool(name, {"name": "Kitchen"}, user_id=user.id)
        assert json.loads(result)["data"]["success"][0]["id"] == "light.kitchen"
    assert world.light.calls == ["on", "on"]
    for uid in (world.read_only.id, "unknown-user"):
        result = await source.call_tool(name, {"name": "Kitchen"}, user_id=uid)
        assert "failed" in result
        assert world.light.calls == ["on", "on"]
    assert "denied" in await source.call_tool("not_a_tool", {}, user_id=world.admin.id)


@pytest.mark.asyncio
async def test_exposure_is_enforced_by_real_assist(world):
    source = make_tool_source(world)
    await source.async_refresh_tools()
    async_expose_entity(world.hass, "conversation", "light.kitchen", False)
    name = tool_named(source.tools, "HassTurnOn")
    result = await source.call_tool(name, {"name": "Kitchen"}, user_id=world.admin.id)
    assert not world.light.calls
    assert "light.kitchen" not in result or "failed" in result


@pytest.mark.asyncio
async def test_source_log_does_not_include_arguments_or_identity(world, caplog):
    source = make_tool_source(world)
    await source.async_refresh_tools()
    caplog.set_level(logging.DEBUG, logger="custom_components.ai_plugin.tools.ha_llm")
    await source.call_tool("missing", {"secret": "ARG_CANARY"}, user_id="USER_CANARY", device_id="DEVICE_CANARY")
    text = " ".join(record.getMessage() for record in caplog.records if record.name == "custom_components.ai_plugin.tools.ha_llm")
    assert all(secret not in text for secret in ("ARG_CANARY", "USER_CANARY", "DEVICE_CANARY"))


@pytest.mark.asyncio
async def test_userless_assist_action_is_denied(world):
    source = make_tool_source(world)
    await source.async_refresh_tools()
    name = tool_named(source.tools, "HassTurnOn")
    result = await source.call_tool(name, {"name": "Kitchen"})
    assert "denied" in result
    assert world.light.calls == []


@pytest.mark.asyncio
async def test_shortcut_exposure_failure_is_closed(world, monkeypatch):
    def broken(*args):
        raise RuntimeError("exposure registry unavailable")
    monkeypatch.setattr(registry, "async_should_expose", broken)
    assert registry.is_exposed(world.hass, "light.kitchen") is False
