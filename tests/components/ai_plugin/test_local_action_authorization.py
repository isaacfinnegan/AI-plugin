"""Exact-leaf authorization: what is authorized is exactly what is dispatched."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from homeassistant.core import Context

from custom_components.ai_plugin import shortcuts
from custom_components.ai_plugin.authorization import (
    async_authorize_targets,
    async_can_ring_phone,
)
from custom_components.ai_plugin.shortcuts import (
    async_try_action_shortcut,
    async_try_domain_sweep_shortcut,
)

from .shortcut_auth import MEMBER_CTX, MEMBER_ID, install_auth, make_user

CTX = SimpleNamespace(user_id="user")


def _hass(states: dict, *, user=None, controllable=None):
    """A hass whose states are ``states`` and whose caller may control
    ``controllable`` (None = everything)."""
    permissions = SimpleNamespace(
        check_entity=lambda eid, key: key == "control"
        and (controllable is None or eid in controllable)
    )
    user = user or SimpleNamespace(is_active=True, permissions=permissions)
    return SimpleNamespace(
        auth=SimpleNamespace(async_get_user=AsyncMock(return_value=user)),
        states=SimpleNamespace(get=states.get),
    )


def _leaf(**attrs):
    return SimpleNamespace(state="off", attributes=attrs)


# ── positive ─────────────────────────────────────────────────────────────────


async def test_explicit_leaves_are_authorized():
    hass = _hass({"light.one": _leaf(), "light.two": _leaf()})
    assert await async_authorize_targets(
        hass, CTX, ["light.one", "light.two"], lambda _: True
    )


async def test_a_generator_is_frozen_once_and_checked_whole():
    """The IDs are consumed once; a one-shot iterable cannot be checked as one
    thing and dispatched as another."""
    hass = _hass({"light.one": _leaf(), "light.two": _leaf()})
    ids = (eid for eid in ("light.one", "light.two"))
    assert await async_authorize_targets(hass, CTX, ids, lambda _: True)
    checked = [call.args for call in hass.auth.async_get_user.await_args_list]
    assert checked == [("user",)]


async def test_every_authorized_id_is_permission_checked():
    user = make_user("user")
    hass = _hass({"light.one": _leaf(), "light.two": _leaf()}, user=user)
    assert await async_authorize_targets(
        hass, CTX, ("light.one", "light.two"), lambda _: True
    )
    assert user.checked == [("light.one", "control"), ("light.two", "control")]


# ── negative ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("user", [None, SimpleNamespace(is_active=False)])
async def test_unknown_or_inactive_user_is_denied(user):
    hass = _hass({"light.one": _leaf()})
    hass.auth.async_get_user = AsyncMock(return_value=user)
    assert not await async_authorize_targets(hass, CTX, ["light.one"], lambda _: True)


async def test_userless_denied():
    hass = _hass({"light.one": _leaf()})
    assert not await async_authorize_targets(hass, None, ["light.one"], lambda _: True)
    hass.auth.async_get_user.assert_not_awaited()


async def test_empty_targets_are_denied():
    hass = _hass({})
    assert not await async_authorize_targets(hass, CTX, [], lambda _: True)


@pytest.mark.parametrize("bad", ["light", "", None, 3])
async def test_malformed_ids_are_denied(bad):
    hass = _hass({"light.one": _leaf()})
    assert not await async_authorize_targets(
        hass, CTX, ["light.one", bad], lambda _: True
    )


async def test_a_group_is_denied_even_if_every_member_is_controllable():
    states = {
        "group.lights": _leaf(entity_id=["light.one", "light.two"]),
        "light.one": _leaf(),
        "light.two": _leaf(),
    }
    hass = _hass(states)
    assert not await async_authorize_targets(
        hass, CTX, ["group.lights"], lambda _: True
    )
    # The members themselves are still fine on their own.
    assert await async_authorize_targets(
        hass, CTX, ["light.one", "light.two"], lambda _: True
    )


@pytest.mark.parametrize(
    "attrs",
    [
        {"entity_id": ["light.one"]},
        {"group_members": ["media_player.a"]},
        {"mass_player_type": "group"},
    ],
)
async def test_group_semantics_in_attributes_are_denied(attrs):
    hass = _hass({"media_player.x": _leaf(**attrs)})
    assert not await async_authorize_targets(
        hass, CTX, ["media_player.x"], lambda _: True
    )


async def test_a_plain_player_type_is_not_a_group():
    hass = _hass({"media_player.x": _leaf(mass_player_type="player")})
    assert await async_authorize_targets(hass, CTX, ["media_player.x"], lambda _: True)


async def test_an_unexposed_target_denies_the_whole_set():
    hass = _hass({"light.one": _leaf(), "light.two": _leaf()})
    assert not await async_authorize_targets(
        hass, CTX, ["light.one", "light.two"], lambda eid: eid != "light.two"
    )


async def test_a_missing_state_is_denied():
    hass = _hass({"light.one": _leaf()})
    assert not await async_authorize_targets(
        hass, CTX, ["light.one", "light.gone"], lambda _: True
    )


async def test_one_forbidden_target_denies_all():
    hass = _hass(
        {"light.one": _leaf(), "light.two": _leaf()}, controllable={"light.one"}
    )
    assert not await async_authorize_targets(
        hass, CTX, ["light.one", "light.two"], lambda _: True
    )


async def test_an_exposure_check_that_raises_fails_closed():
    def boom(_):
        raise RuntimeError("no exposure")

    hass = _hass({"light.one": _leaf()})
    assert not await async_authorize_targets(hass, CTX, ["light.one"], boom)


# ── the shortcuts dispatch exactly what they authorized ──────────────────────


def _shortcut_hass(monkeypatch, entities, states):
    ent_reg = SimpleNamespace(entities=entities)
    dev_reg = SimpleNamespace(async_get=lambda _: None)
    hass = SimpleNamespace(
        states=SimpleNamespace(get=states.get),
        services=SimpleNamespace(async_call=AsyncMock()),
    )
    install_auth(hass)
    monkeypatch.setattr(shortcuts.registry.er, "async_get", lambda h: ent_reg)
    monkeypatch.setattr(shortcuts.registry.dr, "async_get", lambda h: dev_reg)
    monkeypatch.setattr(shortcuts.registry, "async_should_expose", lambda h, a, e: True)
    return hass


def _entry(entity_id, **kw):
    return SimpleNamespace(
        entity_id=entity_id, name=kw.pop("name", None), original_name=None,
        aliases=set(kw.pop("aliases", ())), area_id=None, device_id=None, **kw,
    )


@pytest.mark.asyncio
async def test_the_action_shortcut_refuses_a_named_group(monkeypatch):
    hass = _shortcut_hass(
        monkeypatch,
        {"light.all": _entry("light.all", name="Everything")},
        {"light.all": _leaf(entity_id=["light.a", "light.b"])},
    )
    result = await async_try_action_shortcut(
        hass, "turn on everything", lang="en", context=MEMBER_CTX
    )
    assert result is not None and result[0] is True and result[1]
    hass.services.async_call.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_sweep_with_one_group_among_the_lights_acts_on_nothing(monkeypatch):
    entities = {eid: _entry(eid) for eid in ("light.a", "light.b", "light.all")}
    states = {
        "light.a": _leaf(),
        "light.b": _leaf(),
        "light.all": _leaf(entity_id=["light.a", "light.b"]),
    }
    hass = _shortcut_hass(monkeypatch, entities, states)
    result = await async_try_domain_sweep_shortcut(
        hass, "turn off all lights", lang="en", context=MEMBER_CTX
    )
    assert result is not None and result[0] is True
    hass.services.async_call.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_sweep_dispatches_exactly_the_checked_leaves(monkeypatch):
    entities = {eid: _entry(eid) for eid in ("light.b", "light.a")}
    states = {eid: _leaf() for eid in entities}
    hass = _shortcut_hass(monkeypatch, entities, states)
    user = make_user(MEMBER_ID)
    install_auth(hass, user)
    assert await async_try_domain_sweep_shortcut(
        hass, "turn off all lights", lang="en", context=MEMBER_CTX
    ) is not None
    call = hass.services.async_call.await_args
    dispatched = call.args[2]["entity_id"]
    assert dispatched == ["light.a", "light.b"]
    assert [eid for eid, _ in user.checked] == dispatched
    assert call.kwargs["context"] is MEMBER_CTX


# ── phones are a notify service, not an entity ───────────────────────────────


def _phone_hass(user, person_attrs=None):
    state = SimpleNamespace(attributes=person_attrs or {})
    hass = SimpleNamespace(
        auth=SimpleNamespace(async_get_user=AsyncMock(return_value=user)),
        states=SimpleNamespace(get=lambda eid: state if eid == "person.ben" else None),
    )
    return hass


def _account(*, admin=False, active=True):
    return SimpleNamespace(is_active=active, is_admin=admin)


async def test_an_admin_may_ring_any_phone():
    assert await async_can_ring_phone(
        _phone_hass(_account(admin=True)), Context(user_id="u"), "person.ben"
    )


async def test_a_user_may_ring_their_own_persons_phone():
    hass = _phone_hass(_account(), {"user_id": "u"})
    assert await async_can_ring_phone(hass, Context(user_id="u"), "person.ben")


async def test_tracker_control_permission_does_not_let_a_member_ring_another_phone():
    hass = _phone_hass(_account(), {"user_id": "someone-else"})
    assert not await async_can_ring_phone(hass, Context(user_id="u"), "person.ben")


@pytest.mark.parametrize(
    "user, context, person",
    [
        (_account(admin=True), None, "person.ben"),
        (_account(admin=True), Context(), "person.ben"),
        (None, Context(user_id="u"), "person.ben"),
        (_account(admin=True, active=False), Context(user_id="u"), "person.ben"),
        (_account(admin=True), Context(user_id="u"), "device_tracker.pixel"),
        (_account(admin=True), Context(user_id="u"), None),
    ],
)
async def test_userless_inactive_unknown_or_non_person_is_denied(user, context, person):
    assert not await async_can_ring_phone(_phone_hass(user), context, person)


async def test_a_failing_auth_backend_denies_the_ring():
    hass = _phone_hass(_account(admin=True))
    hass.auth.async_get_user = AsyncMock(side_effect=RuntimeError("down"))
    assert not await async_can_ring_phone(hass, Context(user_id="u"), "person.ben")
