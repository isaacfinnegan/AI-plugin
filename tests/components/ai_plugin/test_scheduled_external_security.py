"""Security boundaries for scheduled actions and external MCP backends."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.ai_plugin.scheduler.engine import (
    KIND_ALARM,
    KIND_COMMAND,
    KIND_REMINDER,
    Job,
    Scheduler,
)
from custom_components.ai_plugin.scheduler.tools import async_call_tool
from custom_components.ai_plugin.tools.mcp_client import MCPToolRegistry, _MCPServerConnection


async def test_scheduled_action_rejected_at_tool_and_storage_boundaries():
    scheduler = Scheduler(MagicMock(), "security")
    scheduler._store.async_save = AsyncMock()
    result = await async_call_tool(
        scheduler, scheduler._hass, "schedule_action", {"command": "turn on lights", "in_minutes": 5},
        device_id="sat", user_id="admin", person_id=None, language="en",
    )
    assert "Not scheduled" in result
    assert not scheduler.jobs()
    with pytest.raises(ValueError, match="authorization"):
        await scheduler.async_add(KIND_COMMAND, datetime.now(UTC), text="turn on lights")
    scheduler._store.async_save.assert_not_awaited()


async def test_legacy_command_never_runs_even_with_persisted_user_id():
    scheduler = Scheduler(MagicMock(), "security")
    runner = AsyncMock()
    scheduler.set_command_runner(runner)
    job = Job(id="old", kind=KIND_COMMAND, due=datetime.now(UTC), text="turn on lights", user_id="admin")
    await scheduler._async_fire(job)
    runner.assert_not_awaited()


async def test_alarm_and_reminder_are_dispatched_as_delivery_not_commands():
    scheduler = Scheduler(MagicMock(), "security")
    runner = AsyncMock()
    scheduler.set_command_runner(runner)
    alarm = Job(id="a", kind=KIND_ALARM, due=datetime.now(UTC), text="alarm")
    reminder = Job(id="r", kind=KIND_REMINDER, due=datetime.now(UTC), text="turn on lights")
    with patch.object(scheduler, "_start_ringing") as ring, patch.object(
        scheduler, "_async_remind", new_callable=AsyncMock
    ) as remind:
        await scheduler._async_fire(alarm)
        await scheduler._async_fire(reminder)
    ring.assert_called_once_with(alarm)
    remind.assert_awaited_once_with(reminder)
    runner.assert_not_awaited()


async def test_resolved_external_backend_denied_even_for_ha_named_tool():
    registry = MCPToolRegistry([])
    external = _MCPServerConnection({"url": "http://remote/api/mcp", "token": "secret"})
    external.call_tool = AsyncMock(return_value="executed")
    registry._tool_index["HassTurnOn"] = (external, "intent__HassTurnOn")
    result = await registry.call_tool("HassTurnOn", {}, user_id="admin", context=SimpleNamespace(user_id="admin"))
    assert "denied" in result
    external.call_tool.assert_not_awaited()


async def test_builtin_backend_still_receives_original_context():
    registry = MCPToolRegistry([])
    builtin = SimpleNamespace(call_tool=AsyncMock(return_value="ok"))
    registry._tool_index["HassTurnOn"] = (builtin, "intent__HassTurnOn")
    context = SimpleNamespace(user_id="user")
    assert await registry.call_tool("HassTurnOn", {}, user_id="user", context=context) == "ok"
    builtin.call_tool.assert_awaited_once_with(
        "intent__HassTurnOn", {}, device_id=None, user_id="user", context=context
    )


@pytest.mark.parametrize("user", [None, SimpleNamespace(is_active=False, is_admin=True),
                                    SimpleNamespace(is_active=True, is_admin=False)])
async def test_external_grant_rejects_unknown_inactive_or_nonadmin(user):
    hass = SimpleNamespace(auth=SimpleNamespace(async_get_user=AsyncMock(return_value=user)))
    registry = MCPToolRegistry([], builtin=SimpleNamespace(_hass=hass))
    external = _MCPServerConnection({"url": "http://remote", "authorized_admin_tools": ["ns__write"]})
    external._tools = [SimpleNamespace(name="ns__write")]
    external.call_tool = AsyncMock(return_value="executed")
    registry._tool_index["write"] = (external, "ns__write")
    assert "denied" in await registry.call_tool("write", {}, context=SimpleNamespace(user_id="u"))
    external.call_tool.assert_not_awaited()


async def test_external_grant_requires_real_tool_name_and_authenticated_admin():
    hass = SimpleNamespace(auth=SimpleNamespace(async_get_user=AsyncMock(
        return_value=SimpleNamespace(is_active=True, is_admin=True)
    )))
    registry = MCPToolRegistry([], builtin=SimpleNamespace(_hass=hass))
    external = _MCPServerConnection({"url": "http://remote", "authorized_admin_tools": ["ns__write"]})
    external._tools = [SimpleNamespace(name="ns__write")]
    external.call_tool = AsyncMock(return_value="executed")
    registry._tool_index["write"] = (external, "ns__write")
    assert "denied" in await registry.call_tool("write", {}, user_id="u")
    assert await registry.call_tool("write", {}, context=SimpleNamespace(user_id="u")) == "executed"
    external.call_tool.assert_awaited_once()


async def test_external_grant_revoked_during_authentication():
    external = _MCPServerConnection({"url": "http://remote", "authorized_admin_tools": ["ns__write"]})
    external._tools = [SimpleNamespace(name="ns__write")]
    external.call_tool = AsyncMock()

    async def revoke(_):
        external._config["authorized_admin_tools"] = []
        return SimpleNamespace(is_active=True, is_admin=True)

    hass = SimpleNamespace(auth=SimpleNamespace(async_get_user=revoke))
    registry = MCPToolRegistry([], builtin=SimpleNamespace(_hass=hass))
    registry._tool_index["write"] = (external, "ns__write")
    assert "denied" in await registry.call_tool("write", {}, context=SimpleNamespace(user_id="u"))
    external.call_tool.assert_not_awaited()
