"""Calendar actions require original-user entity permissions."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.ai_plugin import calendar_authorization
from custom_components.ai_plugin.authorization import DENIED
from custom_components.ai_plugin.tools import calendar_events


@pytest.mark.parametrize("allowed", [False, True])
async def test_calendar_create_checks_control_before_write(monkeypatch, allowed):
    monkeypatch.setattr(calendar_authorization, "is_exposed", lambda *_: True)
    monkeypatch.setattr(calendar_events, "_writable_calendars", lambda _: [("calendar.one", "One")])
    entity = SimpleNamespace(async_create_event=AsyncMock())
    user = SimpleNamespace(
        is_active=True,
        permissions=SimpleNamespace(check_entity=lambda eid, perm: allowed and perm == "control"),
    )
    hass = SimpleNamespace(
        auth=SimpleNamespace(async_get_user=AsyncMock(return_value=user)),
        data={"calendar": SimpleNamespace(get_entity=lambda _: entity)},
    )
    result = await calendar_events.async_add_event(
        hass, {"summary": "Appointment", "day": "2026-12-01"},
        datetime(2026, 11, 21, tzinfo=timezone.utc), context=SimpleNamespace(user_id="u"),
    )
    if allowed:
        assert result.startswith("Added")
        entity.async_create_event.assert_awaited_once()
    else:
        assert result == DENIED
        entity.async_create_event.assert_not_awaited()


async def test_calendar_delete_checks_read_before_any_event_fetch(monkeypatch):
    monkeypatch.setattr(calendar_authorization, "is_exposed", lambda *_: True)
    monkeypatch.setattr(calendar_events, "_deletable_calendars", lambda _: [("calendar.one", "One")])
    entity = SimpleNamespace(async_get_events=AsyncMock(), async_delete_event=AsyncMock())
    user = SimpleNamespace(is_active=True, permissions=SimpleNamespace(check_entity=lambda *_: False))
    hass = SimpleNamespace(
        auth=SimpleNamespace(async_get_user=AsyncMock(return_value=user)),
        data={"calendar": SimpleNamespace(get_entity=lambda _: entity)},
    )
    result = await calendar_events.async_remove_event(
        hass, {}, datetime(2026, 11, 21, tzinfo=timezone.utc), context=SimpleNamespace(user_id="u")
    )
    assert result == DENIED
    entity.async_get_events.assert_not_awaited()
    entity.async_delete_event.assert_not_awaited()
