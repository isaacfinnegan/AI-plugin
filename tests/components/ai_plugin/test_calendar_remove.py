"""Removing an event from a calendar by voice."""

from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from .test_conversation import _baseline_orch  # noqa: F401  # isort: skip (stubs HA first)

from custom_components.ai_plugin.authorization import DENIED
from custom_components.ai_plugin.orchestrator.grounding import _no_write_landed
from custom_components.ai_plugin.shortcuts import registry
from custom_components.ai_plugin.tools.calendar_events import (
    REMOVE_TOOL_NAME,
    _matches,
    async_remove_event,
)

from homeassistant.core import Context

from .shortcut_auth import MEMBER_CTX, MEMBER_ID, install_auth
from .test_calendar_events import _user

TZ = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 11, 10, 15, 0, tzinfo=TZ)


def _event(summary, start, uid="u1", rrule=None, recurrence_id=None):
    return SimpleNamespace(
        summary=summary, start=start, uid=uid, rrule=rrule, recurrence_id=recurrence_id
    )


def _hass(events, features=7, name="Home", user=None):
    hass = MagicMock()
    hass.states.async_all = MagicMock(return_value=[SimpleNamespace(
        entity_id="calendar.home",
        attributes={"friendly_name": name, "supported_features": features},
    )])
    entity = SimpleNamespace(
        entity_id="calendar.home",
        async_get_events=AsyncMock(return_value=list(events)),
        async_delete_event=AsyncMock(),
    )
    hass.data = {"calendar": SimpleNamespace(get_entity={"calendar.home": entity}.get)}
    hass.entity = entity
    return install_auth(hass, user or _user())


VIEWING = _event("House viewing", datetime(2026, 11, 10, 16, 30, tzinfo=TZ))


@pytest.fixture
def exposed():
    """Home Assistant's own exposure check says every entity is exposed to the
    conversation assistant; ``is_exposed`` and the calendar authorization both
    go through it."""
    with patch.object(registry, "async_should_expose", return_value=True) as mock:
        yield mock


async def test_the_named_event_is_removed(exposed) -> None:
    hass = _hass([VIEWING])
    result = await async_remove_event(hass, {"summary": "house viewing", "day": "today"}, NOW, context=MEMBER_CTX)
    assert result == "Removed from Home: House viewing, Tuesday 2026-11-10 at 16:30."
    hass.entity.async_delete_event.assert_awaited_once_with("u1", recurrence_id=None)
    start, end = hass.entity.async_get_events.await_args.args[1:]
    assert start == datetime(2026, 11, 10, 0, 0, tzinfo=TZ)
    assert end == datetime(2026, 11, 11, 0, 0, tzinfo=TZ)


async def test_a_misheard_name_removes_nothing_and_lists_the_day(exposed) -> None:
    """"The house viewing" came out of speech recognition as "the hospital"."""
    hass = _hass([VIEWING])
    result = await async_remove_event(hass, {"summary": "the hospital", "day": "today"}, NOW, context=MEMBER_CTX)
    assert result.startswith("[Not removed: nothing called 'the hospital' on Tuesday 2026-11-10.")
    assert "House viewing, Tuesday 2026-11-10 at 16:30" in result
    assert "remove nothing until they say which" in result
    hass.entity.async_delete_event.assert_not_awaited()


async def test_the_only_event_of_a_day_goes_when_only_the_day_was_named(exposed) -> None:
    hass = _hass([VIEWING])
    result = await async_remove_event(hass, {"summary": "today's appointment", "day": "today"}, NOW, context=MEMBER_CTX)
    assert result.startswith("Removed from Home: House viewing")


async def test_several_matches_ask_which(exposed) -> None:
    hass = _hass([VIEWING, _event("House viewing", datetime(2026, 11, 12, 10, 0, tzinfo=TZ), uid="u2")])
    result = await async_remove_event(hass, {"summary": "house viewing"}, NOW, context=MEMBER_CTX)
    assert result.startswith("[Not removed: several events match:")
    assert "Thursday 2026-11-12 at 10:00" in result
    hass.entity.async_delete_event.assert_not_awaited()


async def test_without_a_day_the_next_two_weeks_are_searched(exposed) -> None:
    hass = _hass([VIEWING])
    await async_remove_event(hass, {"summary": "viewing"}, NOW, context=MEMBER_CTX)
    start, end = hass.entity.async_get_events.await_args.args[1:]
    assert (start, end) == (NOW, datetime(2026, 11, 24, 15, 0, tzinfo=TZ))


async def test_a_repeating_event_loses_only_this_time(exposed) -> None:
    yoga = _event("Yoga", datetime(2026, 11, 10, 18, 0, tzinfo=TZ), rrule="FREQ=WEEKLY", recurrence_id="20261110T170000Z")
    hass = _hass([yoga])
    result = await async_remove_event(hass, {"summary": "yoga", "day": "today"}, NOW, context=MEMBER_CTX)
    hass.entity.async_delete_event.assert_awaited_once_with("u1", recurrence_id="20261110T170000Z")
    assert result.endswith("(only this time; it still repeats).")


async def test_an_all_day_event(exposed) -> None:
    hass = _hass([_event("Holiday", date(2026, 11, 10))])
    result = await async_remove_event(hass, {"summary": "holiday", "day": "today"}, NOW, context=MEMBER_CTX)
    assert result == "Removed from Home: Holiday, Tuesday 2026-11-10, all day."


async def test_an_empty_day_says_so(exposed) -> None:
    result = await async_remove_event(_hass([]), {"summary": "dentist", "day": "friday"}, NOW, context=MEMBER_CTX)
    assert result == "[Not removed: nothing called 'dentist' on Friday 2026-11-13. The calendar has no events then. Tell the user.]"


async def test_a_calendar_that_cannot_delete_or_is_not_exposed_is_left_alone() -> None:
    with patch.object(registry, "async_should_expose", return_value=True):
        assert "no calendar that allows removing" in await async_remove_event(_hass([VIEWING], features=1), {"summary": "x"}, NOW, context=MEMBER_CTX)
    with patch.object(registry, "async_should_expose", return_value=False):
        hass = _hass([VIEWING])
        assert "no calendar that allows removing" in await async_remove_event(hass, {"summary": "house viewing"}, NOW, context=MEMBER_CTX)
        hass.entity.async_get_events.assert_not_awaited()


async def test_a_bad_day_and_a_failing_delete_go_back_to_the_model(exposed) -> None:
    assert (await async_remove_event(_hass([VIEWING]), {"day": "someday"}, NOW, context=MEMBER_CTX)).startswith("[Not removed: 'day' must be")
    hass = _hass([VIEWING])
    hass.entity.async_delete_event.side_effect = RuntimeError("locked")
    assert await async_remove_event(hass, {"summary": "house viewing", "day": "today"}, NOW, context=MEMBER_CTX) == "[Not removed from Home: locked]"


async def test_an_event_without_an_id_cannot_be_removed(exposed) -> None:
    hass = _hass([_event("Workday", date(2026, 11, 10), uid=None)])
    assert "cannot be removed" in await async_remove_event(hass, {"summary": "workday", "day": "today"}, NOW, context=MEMBER_CTX)


@pytest.mark.parametrize(("asked", "summary", "expected"), [
    ("dentist", "Dentist Dr. Weber", True),
    ("the house viewing", "House viewing", True),
    ("Zahnarzt", "Zahnarzttermin", True),
    ("the hospital", "House viewing", False),
    ("yoga", "Dentist", False),
    ("appointment", "Dentist", True),
])
def test_what_counts_as_naming_the_event(asked, summary, expected) -> None:
    assert _matches(asked, summary) is expected


def test_a_removal_counts_as_an_action_done() -> None:
    call = {"role": "assistant", "tool_calls": [{"id": "1", "function": {"name": REMOVE_TOOL_NAME, "arguments": "{}"}}]}
    ok = {"role": "tool", "tool_call_id": "1", "name": REMOVE_TOOL_NAME, "content": "Removed from Home: X."}
    bad = dict(ok, content="[Not removed: nothing.]")
    assert _no_write_landed([call, ok]) is False
    assert _no_write_landed([call, bad]) is True


async def test_an_event_the_user_did_not_name_is_not_removed(exposed) -> None:
    """The model picked the house viewing for "the hospital" and removed it unasked."""
    hass = _hass([VIEWING])
    result = await async_remove_event(
        hass, {"summary": "House viewing", "day": "today"}, NOW,
        user_message="There the appointment for today, the hospital and cancel it.",
        context=MEMBER_CTX,
    )
    assert result == (
        "[Not removed: the user has not named 'House viewing'. Ask whether they mean "
        "House viewing, Tuesday 2026-11-10 at 16:30; remove it only after they say yes.]"
    )
    hass.entity.async_delete_event.assert_not_awaited()


async def test_a_yes_to_a_reply_that_named_it_removes_it(exposed) -> None:
    hass = _hass([VIEWING])
    result = await async_remove_event(
        hass, {"summary": "House viewing", "day": "today"}, NOW, user_message="Yes.",
        previous_reply="I see a house viewing at 4:30 PM. Would you like me to cancel that one?",
        context=MEMBER_CTX,
    )
    assert result.startswith("Removed from Home: House viewing")


async def test_naming_it_now_is_enough(exposed) -> None:
    hass = _hass([VIEWING])
    result = await async_remove_event(
        hass, {"summary": "House viewing"}, NOW, user_message="Cancel the viewing today.",
        context=MEMBER_CTX,
    )
    assert result.startswith("Removed from Home: House viewing")


async def test_the_orchestrator_hands_over_the_message_and_the_reply_before() -> None:
    from custom_components.ai_plugin.orchestrator import core

    orch = _baseline_orch()
    orch._hass = None
    orch._scheduler = MagicMock()
    orch._scheduler.now = MagicMock(return_value=NOW)
    remove = AsyncMock(return_value="Removed")
    token = core._PREVIOUS_REPLY.set("Shall I cancel the house viewing?")
    try:
        with patch.object(core, "async_remove_event", remove):
            assert await orch._dispatch_tool(REMOVE_TOOL_NAME, {"summary": "x"}, None, user_message="Yes.", context=MEMBER_CTX) == "Removed"
    finally:
        core._PREVIOUS_REPLY.reset(token)
    # The original Home Assistant user's context travels with the call, so the
    # tool can check that user's permissions.
    assert remove.await_args.kwargs == {
        "user_message": "Yes.",
        "previous_reply": "Shall I cancel the house viewing?",
        "context": MEMBER_CTX,
    }
    assert orch._is_lookup_tool(REMOVE_TOOL_NAME) is False


SATURDAY_TEN = _event("Test appointment", datetime(2026, 11, 14, 10, 0, tzinfo=TZ), uid="u10")
SATURDAY_MIDNIGHT = _event("Test 2", datetime(2026, 11, 14, 0, 0, tzinfo=TZ), uid="u0")


@pytest.mark.parametrize(
    "arguments",
    [
        # 2026-11-12: "Delete the test appointment" matched "Test 2" as well.
        {"summary": "the test appointment", "day": "saturday"},
        # The answer to "which one?": "The one at 10."
        {"summary": "test", "day": "saturday", "at": "10:00"},
        {"day": "saturday", "at": "10"},
    ],
)
async def test_the_time_or_the_whole_name_picks_one_of_several(exposed, arguments) -> None:
    hass = _hass([SATURDAY_MIDNIGHT, SATURDAY_TEN])
    result = await async_remove_event(
        hass, arguments, NOW, user_message="The one at 10.",
        previous_reply="Which one, the test appointment at 10:00 or Test 2 at midnight?",
        context=MEMBER_CTX,
    )
    assert result.startswith("Removed from Home: Test appointment, Saturday 2026-11-14 at 10:00")
    hass.entity.async_delete_event.assert_awaited_once_with("u10", recurrence_id=None)


async def test_a_time_that_matches_none_still_asks(exposed) -> None:
    hass = _hass([SATURDAY_MIDNIGHT, SATURDAY_TEN])
    result = await async_remove_event(hass, {"summary": "test", "day": "saturday", "at": "15:00"}, NOW, context=MEMBER_CTX)
    assert result.startswith("[Not removed: several events match:")
    assert "call again with its time as 'at'" in result
    hass.entity.async_delete_event.assert_not_awaited()


# ── who may remove: read before any fetch, control before the delete ──────────


def _two_calendars(user):
    """Two deletable calendars, each with its own events and permissions."""
    hass = MagicMock()
    hass.states.async_all = MagicMock(return_value=[
        SimpleNamespace(
            entity_id=eid, attributes={"friendly_name": name, "supported_features": 7}
        )
        for eid, name in (("calendar.home", "Home"), ("calendar.work", "Work"))
    ])
    entities = {
        eid: SimpleNamespace(
            entity_id=eid,
            async_get_events=AsyncMock(return_value=[event]),
            async_delete_event=AsyncMock(),
        )
        for eid, event in (
            ("calendar.home", VIEWING),
            ("calendar.work", _event("Standup", datetime(2026, 11, 10, 9, 0, tzinfo=TZ), uid="w1")),
        )
    }
    hass.data = {"calendar": SimpleNamespace(get_entity=entities.get)}
    hass.entities = entities
    return install_auth(hass, user)


def _nothing_touched(hass) -> None:
    for entity in hass.entities.values():
        entity.async_get_events.assert_not_awaited()
        entity.async_delete_event.assert_not_awaited()


async def test_read_then_control_are_checked_on_the_calendar_it_removes_from(exposed) -> None:
    user = _user()
    hass = _hass([VIEWING], user=user)
    result = await async_remove_event(
        hass, {"summary": "house viewing", "day": "today"}, NOW, context=MEMBER_CTX
    )
    assert result.startswith("Removed from Home")
    assert user.checked == [("calendar.home", "read"), ("calendar.home", "control")]
    hass.auth.async_get_user.assert_awaited_with(MEMBER_ID)


async def test_a_user_who_cannot_read_a_calendar_removes_nothing_and_learns_nothing(exposed) -> None:
    hass = _hass([VIEWING], user=_user(read=set(), control=None))
    result = await async_remove_event(
        hass, {"summary": "house viewing", "day": "today"}, NOW, context=MEMBER_CTX
    )
    assert result == DENIED
    assert "viewing" not in result.lower()
    hass.entity.async_get_events.assert_not_awaited()
    hass.entity.async_delete_event.assert_not_awaited()


async def test_a_user_who_can_read_but_not_control_sees_the_event_and_deletes_nothing(exposed) -> None:
    """Read opens the lookup; control alone opens the delete."""
    user = _user(read=None, control=set())
    hass = _hass([VIEWING], user=user)
    result = await async_remove_event(
        hass, {"summary": "house viewing", "day": "today"}, NOW, context=MEMBER_CTX
    )
    assert result == DENIED
    hass.entity.async_get_events.assert_awaited_once()
    hass.entity.async_delete_event.assert_not_awaited()
    assert ("calendar.home", "control") in user.checked


async def test_every_candidate_calendar_must_be_readable_before_any_is_searched(exposed) -> None:
    """Unreadable Work denies the whole call: not even readable Home is queried."""
    hass = _two_calendars(_user(read={"calendar.home"}, control=None))
    result = await async_remove_event(
        hass, {"summary": "house viewing", "day": "today"}, NOW, context=MEMBER_CTX
    )
    assert result == DENIED
    _nothing_touched(hass)


async def test_control_is_checked_on_the_calendar_holding_the_event_not_the_others(exposed) -> None:
    """The viewing is on Home; control of Work alone does not let it go."""
    hass = _two_calendars(_user(read=None, control={"calendar.work"}))
    result = await async_remove_event(
        hass, {"summary": "house viewing", "day": "today"}, NOW, context=MEMBER_CTX
    )
    assert result == DENIED
    for entity in hass.entities.values():
        entity.async_delete_event.assert_not_awaited()
    # Control of Home is what lets the same removal through.
    hass = _two_calendars(_user(read=None, control={"calendar.home"}))
    result = await async_remove_event(
        hass, {"summary": "house viewing", "day": "today"}, NOW, context=MEMBER_CTX
    )
    assert result.startswith("Removed from Home")
    hass.entities["calendar.home"].async_delete_event.assert_awaited_once_with("u1", recurrence_id=None)
    hass.entities["calendar.work"].async_delete_event.assert_not_awaited()


async def test_a_calendar_assist_may_not_see_is_not_searched_even_if_the_user_may_read_it(exposed) -> None:
    hass = _hass([VIEWING])
    exposed.side_effect = lambda *_: False
    result = await async_remove_event(
        hass, {"summary": "house viewing", "day": "today"}, NOW, context=MEMBER_CTX
    )
    assert "no calendar that allows removing" in result
    hass.entity.async_get_events.assert_not_awaited()
    hass.entity.async_delete_event.assert_not_awaited()


async def test_exposure_lost_between_lookup_and_delete_denies_the_delete(exposed) -> None:
    """Exposure is re-checked with the control permission, right before the write."""
    hass = _hass([VIEWING])
    answers = iter([True, True, False])  # listing, read, then control
    exposed.side_effect = lambda *_: next(answers, False)
    result = await async_remove_event(
        hass, {"summary": "house viewing", "day": "today"}, NOW, context=MEMBER_CTX
    )
    assert result == DENIED
    hass.entity.async_delete_event.assert_not_awaited()


@pytest.mark.parametrize(
    "context",
    [None, Context(), Context(user_id="user-unknown")],
    ids=["no-context", "no-user", "unknown-user"],
)
async def test_without_an_authenticated_known_user_nothing_is_read_or_removed(exposed, context) -> None:
    hass = _hass([VIEWING])
    result = await async_remove_event(
        hass, {"summary": "house viewing", "day": "today"}, NOW, context=context
    )
    assert result == DENIED
    hass.entity.async_get_events.assert_not_awaited()
    hass.entity.async_delete_event.assert_not_awaited()


async def test_an_inactive_user_removes_nothing(exposed) -> None:
    hass = _hass([VIEWING], user=_user(active=False))
    result = await async_remove_event(
        hass, {"summary": "house viewing", "day": "today"}, NOW, context=MEMBER_CTX
    )
    assert result == DENIED
    hass.entity.async_get_events.assert_not_awaited()
    hass.entity.async_delete_event.assert_not_awaited()
