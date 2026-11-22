"""Direct shortcut authorization against real Home Assistant permissions."""

import pytest
import pytest_asyncio
from homeassistant.core import Context

from custom_components.ai_plugin.authorization import async_can_control_entities
from custom_components.ai_plugin.shortcuts.actions import async_try_action_shortcut
from real_ha_tests.ha_harness import start_world, stop_world


@pytest_asyncio.fixture
async def world(tmp_path):
    instance = await start_world(str(tmp_path))
    try:
        yield instance
    finally:
        await stop_world(instance)


@pytest.mark.asyncio
async def test_real_control_permission(world):
    for user in (world.admin, world.member):
        assert await async_can_control_entities(world.hass, Context(user_id=user.id), ["light.kitchen"])
    for context in (None, Context(), Context(user_id="missing"), Context(user_id=world.read_only.id)):
        assert not await async_can_control_entities(world.hass, context, ["light.kitchen"])
    assert not await async_can_control_entities(world.hass, Context(user_id=world.admin.id), [])


@pytest.mark.asyncio
async def test_action_shortcut_denies_userless_and_read_only(world):
    for context in (None, Context(user_id=world.read_only.id)):
        result = await async_try_action_shortcut(world.hass, "turn kitchen on", context=context)
        assert result is not None and "denied" in result[1].lower()
        assert not world.light.calls
    result = await async_try_action_shortcut(world.hass, "turn kitchen on", context=Context(user_id=world.member.id))
    assert result == (True, "")
    assert world.light.calls == ["on"]
