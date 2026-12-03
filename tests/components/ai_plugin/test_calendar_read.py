"""Reading the calendars for the exact days asked.

Home Assistant's own calendar tool reads "today" (from now) or "the next seven
days", one calendar at a time. Asked what was on tomorrow, the model fetched
today and read it out as tomorrow's (2026-12-03). These tests pin the days.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from .test_conversation import _baseline_orch  # noqa: F401  # isort: skip (stubs HA first)

from custom_components.ai_plugin.shortcuts import registry
from custom_components.ai_plugin.tools.calendar_events import (
    READ_TOOL_NAME,
    async_read_events,
)

TZ = ZoneInfo("Pacific/Honolulu")
# Thursday morning, after the first event of the day.
NOW = datetime(2026, 12, 3, 11, 0, tzinfo=TZ)


def _event(summary, start, end=None, location=None):
    if end is None:
        end = start + (timedelta(hours=1) if isinstance(start, datetime) else timedelta(days=1))
    return SimpleNamespace(summary=summary, start=start, end=end, location=location)


ISAAC = [
    _event("Kailua Neighborhood Board", date(2026, 12, 3)),
    _event("Call Apria", datetime(2026, 12, 3, 10, 0, tzinfo=TZ), datetime(2026, 12, 3, 10, 30, tzinfo=TZ)),
    _event("Kanaka Fyah", datetime(2026, 12, 4, 18, 0, tzinfo=TZ), location="Waikiki Shell"),
]
TRICIA = [
    _event("Appt w/ Dr. Lotfi-Fard", datetime(2026, 12, 4, 12, 15, tzinfo=TZ)),
]


def _calendar_entity(events):
    async def get_events(hass, start, end):
        out = []
        for e in events:
            s = e.start if isinstance(e.start, datetime) else datetime.combine(e.start, datetime.min.time(), TZ)
            en = e.end if isinstance(e.end, datetime) else datetime.combine(e.end, datetime.min.time(), TZ)
            if s < end and en > start:
                out.append(e)
        return out

    return SimpleNamespace(async_get_events=AsyncMock(side_effect=get_events))


def _hass(calendars: dict[str, tuple[str, list]]):
    hass = MagicMock()
    hass.states.async_all = MagicMock(return_value=[
        SimpleNamespace(entity_id=eid, attributes={"friendly_name": name})
        for eid, (name, _) in calendars.items()
    ])
    entities = {eid: _calendar_entity(events) for eid, (_, events) in calendars.items()}
    hass.data = {"calendar": SimpleNamespace(get_entity=entities.get)}
    hass.entities = entities
    return hass


def _home():
    return _hass({
        "calendar.isaac": ("Isaac", ISAAC),
        "calendar.tricia": ("Tricia", TRICIA),
    })


@pytest.fixture
def exposed():
    with patch.object(registry, "is_exposed", return_value=True) as mock:
        yield mock


async def test_tomorrow_is_tomorrow_from_every_calendar(exposed) -> None:
    result = await async_read_events(_home(), {"day": "tomorrow"}, NOW)
    assert "Friday 2026-12-04" in result
    assert "Kanaka Fyah" in result and "Waikiki Shell" in result
    assert "Lotfi-Fard" in result
    # Today's events must not turn up as tomorrow's.
    assert "Neighborhood Board" not in result and "Apria" not in result
    # Sorted by time, each with its calendar.
    assert result.index("12:15") < result.index("18:00")
    assert "[Tricia]" in result and "[Isaac]" in result


async def test_today_is_the_whole_day_not_from_now(exposed) -> None:
    """The 10:00 call is over at 11:00 but still part of "what's on today"."""
    result = await async_read_events(_home(), {"day": "today"}, NOW)
    assert "Thursday 2026-12-03" in result
    assert "all day: Kailua Neighborhood Board" in result
    assert "10:00-10:30: Call Apria" in result
    assert "Kanaka" not in result and "Lotfi" not in result
    # All-day first.
    assert result.index("Neighborhood") < result.index("Apria")


async def test_default_is_today(exposed) -> None:
    assert await async_read_events(_home(), {}, NOW) == await async_read_events(
        _home(), {"day": "today"}, NOW
    )


async def test_a_span_of_days(exposed) -> None:
    result = await async_read_events(_home(), {"day": "today", "days": 2}, NOW)
    assert "Thursday 2026-12-03 to Friday 2026-12-04" in result
    for name in ("Neighborhood", "Apria", "Lotfi-Fard", "Kanaka"):
        assert name in result


async def test_a_weekday(exposed) -> None:
    result = await async_read_events(_home(), {"day": "friday"}, NOW)
    assert "Friday 2026-12-04" in result and "Kanaka" in result


async def test_an_empty_day_says_so(exposed) -> None:
    result = await async_read_events(_home(), {"day": "2026-12-10"}, NOW)
    assert result == "Nothing on the calendars (Isaac, Tricia) for Thursday 2026-12-10."


async def test_a_named_calendar_only(exposed) -> None:
    result = await async_read_events(_home(), {"day": "tomorrow", "calendar": "tricia"}, NOW)
    assert "Lotfi-Fard" in result and "Kanaka" not in result
    # One calendar: no per-event calendar tag.
    assert "[Tricia]" not in result


async def test_an_unknown_calendar_lists_the_real_ones(exposed) -> None:
    result = await async_read_events(_home(), {"calendar": "work"}, NOW)
    assert result == "[No calendar called 'work'. The calendars are: Isaac, Tricia.]"


async def test_only_exposed_calendars_are_read(exposed) -> None:
    exposed.side_effect = lambda hass, eid: eid == "calendar.isaac"
    hass = _home()
    result = await async_read_events(hass, {"day": "tomorrow"}, NOW)
    assert "Kanaka" in result and "Lotfi" not in result
    hass.entities["calendar.tricia"].async_get_events.assert_not_awaited()


async def test_no_exposed_calendar(exposed) -> None:
    exposed.return_value = False
    result = await async_read_events(_home(), {}, NOW)
    assert "exposed to Assist" in result


async def test_a_bad_day_goes_back_to_the_model(exposed) -> None:
    result = await async_read_events(_home(), {"day": "someday"}, NOW)
    assert result.startswith("[Not read:")


@pytest.mark.parametrize(("days", "span_end"), [(0, "2026-12-03"), (-3, "2026-12-03"), ("x", "2026-12-03"), (99, "2027-01-02")])
async def test_days_is_bounded(exposed, days, span_end) -> None:
    hass = _home()
    result = await async_read_events(hass, {"day": "today", "days": days}, NOW)
    end = hass.entities["calendar.isaac"].async_get_events.await_args.args[2]
    assert end.date().isoformat() == (
        "2026-12-04" if span_end == "2026-12-03" else "2027-01-03"
    )
    assert "Thursday 2026-12-03" in result


async def test_a_calendar_that_fails_is_named_and_the_rest_still_read(exposed) -> None:
    hass = _home()
    hass.entities["calendar.tricia"].async_get_events.side_effect = RuntimeError("google down")
    result = await async_read_events(hass, {"day": "tomorrow"}, NOW)
    assert "Kanaka" in result
    assert "[Could not read: Tricia.]" in result


async def test_utc_events_are_placed_on_the_local_day(exposed) -> None:
    """03:30 UTC Friday is 17:30 Thursday in Honolulu."""
    hass = _hass({"calendar.isaac": ("Isaac", [
        _event("Late call", datetime(2026, 12, 4, 3, 30, tzinfo=timezone.utc)),
    ])})
    result = await async_read_events(hass, {"day": "today"}, NOW)
    assert "Thursday 2026-12-03 17:30" in result


async def test_a_multi_day_all_day_event_says_until(exposed) -> None:
    hass = _hass({"calendar.isaac": ("Isaac", [
        _event("Trip", date(2026, 12, 4), date(2026, 12, 7)),
    ])})
    result = await async_read_events(hass, {"day": "friday"}, NOW)
    assert "all day (until Sunday 2026-12-06): Trip" in result


# ── the tool list ────────────────────────────────────────────────────────────


def _schema(name: str) -> dict:
    return {"type": "function", "function": {"name": name}}


def _orch(options=None):
    from custom_components.ai_plugin.orchestrator.core import Orchestrator

    orch = Orchestrator.__new__(Orchestrator)
    orch._mcp = MagicMock()
    orch._mcp.get_tool_schemas.return_value = [_schema("HassTurnOn"), _schema("get_events")]
    orch._web_search = orch._browse_url = orch._memory = orch._voice_id = None
    orch._ha_local = None
    orch._scheduler = MagicMock()
    orch._hass = None
    orch._prune_schemas = False
    orch._can_ring_phones = lambda: False
    orch._entry = SimpleNamespace(options=options or {})
    return orch


def _names(orch) -> list[str]:
    return [s["function"]["name"] for s in orch._tool_schemas_for("hi", True, None)]


def test_our_read_replaces_home_assistants() -> None:
    names = _names(_orch())
    assert READ_TOOL_NAME in names
    assert "get_events" not in names
    assert "HassTurnOn" in names


def test_with_the_calendar_switched_off_home_assistants_read_stays() -> None:
    names = _names(_orch({"tool_calendar": False}))
    assert READ_TOOL_NAME not in names
    assert "get_events" in names


async def test_the_dispatcher_routes_the_read(exposed) -> None:
    orch = _orch()
    orch._hass = _home()
    orch._scheduler.now = MagicMock(return_value=NOW)
    result = await orch._dispatch_tool(READ_TOOL_NAME, {"day": "tomorrow"})
    assert "Kanaka" in result and "Apria" not in result
