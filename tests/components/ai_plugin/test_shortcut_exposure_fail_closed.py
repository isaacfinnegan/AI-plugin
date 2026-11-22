"""Shortcut exposure gate fails closed.

``registry.is_exposed`` answers "may the conversation agent see this entity".
When that cannot be established (helper missing on the core, helper raising)
the answer is no, and no shortcut or calendar tool acts on the entity.
"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from .test_conversation import _baseline_orch  # noqa: F401  # isort: skip (stubs HA first)

from custom_components.ai_plugin.shortcuts import (
    async_try_action_shortcut,
    async_try_domain_sweep_shortcut,
    async_try_media_shortcut,
    registry,
)
from custom_components.ai_plugin.tools.calendar_events import (
    async_add_event,
    async_remove_event,
)

from .shortcut_auth import MEMBER_CTX
from .test_action_shortcut import TV, _make_hass as _action_hass
from .test_calendar_events import _home as _add_home
from .test_calendar_remove import VIEWING, _hass as _remove_hass
from .test_domain_sweep_shortcut import _make_hass as _sweep_hass
from .test_media_shortcut_guards import _make_hass as _media_hass

TZ = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 11, 10, 15, 0, tzinfo=TZ)


def _raises(*_args):
    raise RuntimeError("exposure registry unavailable")


# What "not established as exposed" looks like, as the replacement for
# ``registry.async_should_expose``.
UNKNOWN = pytest.mark.parametrize(
    "helper",
    [None, _raises, lambda *_: False],
    ids=["absent", "raising", "false"],
)


# ── the gate itself ───────────────────────────────────────────────────────────


@UNKNOWN
def test_unestablished_exposure_is_not_exposed(monkeypatch, helper) -> None:
    monkeypatch.setattr(registry, "async_should_expose", helper)
    assert registry.is_exposed(object(), "light.kitchen") is False


def test_established_exposure_is_exposed(monkeypatch) -> None:
    monkeypatch.setattr(registry, "async_should_expose", lambda *_: True)
    assert registry.is_exposed(object(), "light.kitchen") is True


def test_the_helper_is_asked_about_the_conversation_assistant(monkeypatch) -> None:
    seen = []
    monkeypatch.setattr(registry, "async_should_expose", lambda *args: seen.append(args) or True)
    hass = object()
    assert registry.is_exposed(hass, "light.kitchen") is True
    assert seen == [(hass, "conversation", "light.kitchen")]


def test_the_raising_helper_is_not_propagated(monkeypatch) -> None:
    monkeypatch.setattr(registry, "async_should_expose", _raises)
    registry.is_exposed(object(), "light.kitchen")  # must not raise


# ── direct callers: area entities ─────────────────────────────────────────────


def _area_registries(monkeypatch, entity_ids, area_id="a_kit"):
    ent_reg = MagicMock()
    ent_reg.entities = {
        eid: SimpleNamespace(entity_id=eid, area_id=area_id, device_id=None)
        for eid in entity_ids
    }
    monkeypatch.setattr(registry.er, "async_get", lambda h: ent_reg)
    monkeypatch.setattr(registry.dr, "async_get", lambda h: MagicMock())


@UNKNOWN
def test_area_entities_are_left_out(monkeypatch, helper) -> None:
    _area_registries(monkeypatch, ["sensor.kitchen_temp"])
    monkeypatch.setattr(registry, "async_should_expose", helper)
    assert registry._entities_in_area(MagicMock(), "a_kit") == []


def test_area_entities_are_listed_when_exposed(monkeypatch) -> None:
    _area_registries(monkeypatch, ["sensor.kitchen_temp"])
    monkeypatch.setattr(registry, "async_should_expose", lambda *_: True)
    found = registry._entities_in_area(MagicMock(), "a_kit")
    assert [e.entity_id for e in found] == ["sensor.kitchen_temp"]


# ── direct callers: shortcuts never call a service ────────────────────────────


@UNKNOWN
async def test_action_shortcut_calls_no_service(monkeypatch, helper) -> None:
    hass, ent_reg, dev_reg = _action_hass([TV()])
    monkeypatch.setattr(registry.er, "async_get", lambda h: ent_reg)
    monkeypatch.setattr(registry.dr, "async_get", lambda h: dev_reg)
    monkeypatch.setattr(registry, "async_should_expose", helper)
    assert await async_try_action_shortcut(hass, "switch TV on", lang="en", context=MEMBER_CTX) is None
    hass.services.async_call.assert_not_awaited()


@UNKNOWN
async def test_sweep_shortcut_calls_no_service(monkeypatch, helper) -> None:
    hass, ent_reg, dev_reg, area_reg = _sweep_hass()
    monkeypatch.setattr(registry.er, "async_get", lambda h: ent_reg)
    monkeypatch.setattr(registry.dr, "async_get", lambda h: dev_reg)
    monkeypatch.setattr(registry.ar, "async_get", lambda h: area_reg)
    monkeypatch.setattr(registry, "async_should_expose", helper)
    assert await async_try_domain_sweep_shortcut(hass, "switch all lights off", lang="en", context=MEMBER_CTX) is None
    hass.services.async_call.assert_not_awaited()


@UNKNOWN
async def test_media_shortcut_calls_no_service(monkeypatch, helper) -> None:
    hass, ent_reg, dev_reg = _media_hass({"media_player.kitchen": "playing"})
    area_reg = MagicMock()
    area_reg.async_list_areas.return_value = []
    monkeypatch.setattr(registry.er, "async_get", lambda h: ent_reg)
    monkeypatch.setattr(registry.dr, "async_get", lambda h: dev_reg)
    monkeypatch.setattr(registry.ar, "async_get", lambda h: area_reg)
    monkeypatch.setattr(registry, "async_should_expose", helper)
    assert await async_try_media_shortcut(hass, "pause the music", lang="en", context=MEMBER_CTX) is None
    hass.services.async_call.assert_not_awaited()


async def test_media_shortcut_still_acts_when_exposed(monkeypatch) -> None:
    """The same setup with exposure established acts, so the tests above
    prove the gate and not a broken fixture."""
    hass, ent_reg, dev_reg = _media_hass({"media_player.kitchen": "playing"})
    area_reg = MagicMock()
    area_reg.async_list_areas.return_value = []
    monkeypatch.setattr(registry.er, "async_get", lambda h: ent_reg)
    monkeypatch.setattr(registry.dr, "async_get", lambda h: dev_reg)
    monkeypatch.setattr(registry.ar, "async_get", lambda h: area_reg)
    monkeypatch.setattr(registry, "async_should_expose", lambda *_: True)
    assert await async_try_media_shortcut(hass, "pause the music", lang="en", context=MEMBER_CTX) == (True, "")
    hass.services.async_call.assert_awaited_once()


# ── direct callers: calendar tools ────────────────────────────────────────────


@UNKNOWN
async def test_calendar_add_finds_no_calendar(monkeypatch, helper) -> None:
    monkeypatch.setattr(registry, "async_should_expose", helper)
    hass = _add_home()
    result = await async_add_event(hass, {"summary": "Dentist", "day": "friday", "at": "10:00"}, NOW, context=MEMBER_CTX)
    assert "no calendar that accepts new events" in result
    hass.entities["calendar.home"].async_create_event.assert_not_awaited()


@UNKNOWN
async def test_calendar_remove_finds_no_calendar(monkeypatch, helper) -> None:
    monkeypatch.setattr(registry, "async_should_expose", helper)
    hass = _remove_hass([VIEWING])
    result = await async_remove_event(hass, {"summary": "house viewing", "day": "today"}, NOW, context=MEMBER_CTX)
    assert "no calendar that allows removing" in result
    hass.entity.async_get_events.assert_not_awaited()
    hass.entity.async_delete_event.assert_not_awaited()


async def test_calendar_tools_work_when_exposed(monkeypatch) -> None:
    monkeypatch.setattr(registry, "async_should_expose", lambda *_: True)
    hass = _add_home()
    result = await async_add_event(hass, {"summary": "Dentist", "day": "friday", "at": "10:00"}, NOW, context=MEMBER_CTX)
    assert result.startswith("Added to Home")
    hass = _remove_hass([VIEWING])
    result = await async_remove_event(hass, {"summary": "house viewing", "day": "today"}, NOW, context=MEMBER_CTX)
    assert result.startswith("Removed from Home")
