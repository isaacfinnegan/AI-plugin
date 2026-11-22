"""Direct shortcuts act as the original user, or not at all.

The action, sweep and media shortcuts run before the model and call services
themselves, so they must check the caller's ``control`` permission for every
target and forward the caller's context. Denial is silent for no one: the
user is told, and no service is called.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from homeassistant.core import Context

from custom_components.ai_plugin import shortcuts
from custom_components.ai_plugin.shortcuts import (
    async_try_action_shortcut,
    async_try_domain_sweep_shortcut,
    async_try_media_shortcut,
)
from custom_components.ai_plugin.shortcuts.volume import async_step_volume

from .shortcut_auth import (
    INACTIVE_ID,
    MEMBER_CTX,
    MEMBER_ID,
    READ_ONLY_ID,
    assert_acted_as,
    install_auth,
    make_user,
)
from .test_action_shortcut import TV, _make_hass as _action_hass
from .test_domain_sweep_shortcut import _make_hass as _sweep_hass
from .test_media_shortcut_guards import _make_hass as _media_hass

LIGHTS = [
    "light.bed_left",
    "light.kitchen_ceiling",
    "light.kitchen_counter",
    "light.no_area",
]
PLAYERS = {"media_player.kitchen": "playing", "media_player.bath": "playing"}


# ── one scenario per shortcut ─────────────────────────────────────────────────


def _action(monkeypatch):
    hass, ent_reg, dev_reg = _action_hass([TV()])
    monkeypatch.setattr(shortcuts.registry.er, "async_get", lambda h: ent_reg)
    monkeypatch.setattr(shortcuts.registry.dr, "async_get", lambda h: dev_reg)
    monkeypatch.setattr(shortcuts.registry, "async_should_expose", lambda *_: True)

    async def run(context):
        return await async_try_action_shortcut(hass, "switch TV on", lang="en", context=context)

    return hass, run, ["switch.tv"]


def _sweep(monkeypatch):
    hass, ent_reg, dev_reg, area_reg = _sweep_hass()
    monkeypatch.setattr(shortcuts.registry.er, "async_get", lambda h: ent_reg)
    monkeypatch.setattr(shortcuts.registry.dr, "async_get", lambda h: dev_reg)
    monkeypatch.setattr(shortcuts.registry.ar, "async_get", lambda h: area_reg)
    monkeypatch.setattr(shortcuts.registry.er, "async_entries_for_device", lambda reg, did: [])
    monkeypatch.setattr(shortcuts.registry, "async_should_expose", lambda *_: True)

    async def run(context):
        return await async_try_domain_sweep_shortcut(
            hass, "switch all lights off", lang="en", context=context
        )

    return hass, run, LIGHTS


def _media(monkeypatch):
    hass, ent_reg, dev_reg = _media_hass(PLAYERS)
    area_reg = MagicMock()
    area_reg.async_list_areas.return_value = []
    monkeypatch.setattr(shortcuts.registry.er, "async_get", lambda h: ent_reg)
    monkeypatch.setattr(shortcuts.registry.dr, "async_get", lambda h: dev_reg)
    monkeypatch.setattr(shortcuts.registry.ar, "async_get", lambda h: area_reg)
    monkeypatch.setattr(shortcuts.registry, "async_should_expose", lambda *_: True)

    async def run(context):
        return await async_try_media_shortcut(hass, "pause the music", lang="en", context=context)

    return hass, run, sorted(PLAYERS)


SHORTCUTS = pytest.mark.parametrize(
    "scenario", [_action, _sweep, _media], ids=["action", "sweep", "media"]
)


def _denied(result) -> bool:
    return result is not None and result[0] is True and "denied" in result[1].lower()


# ── allowed: the caller's permission is checked per target and the context is forwarded


@SHORTCUTS
async def test_a_permitted_user_acts_with_their_own_context(monkeypatch, scenario) -> None:
    hass, run, targets = scenario(monkeypatch)
    member = make_user(MEMBER_ID)
    install_auth(hass, member)

    result = await run(MEMBER_CTX)
    assert result is not None and result[0] is True and not _denied(result)
    assert_acted_as(hass, MEMBER_ID)
    hass.auth.async_get_user.assert_awaited_with(MEMBER_ID)
    assert sorted(entity_id for entity_id, _ in member.checked) == targets
    assert {key for _, key in member.checked} == {"control"}


async def test_the_context_reaches_the_speaker_step_on_both_paths() -> None:
    from types import SimpleNamespace

    hass = MagicMock()
    hass.data = {}
    levels = {"media_player.a": 0.4, "media_player.b": None}
    hass.states.get = lambda eid: SimpleNamespace(
        state="playing",
        attributes={} if levels[eid] is None else {"volume_level": levels[eid]},
    )
    hass.services.async_call = AsyncMock()

    await async_step_volume(hass, list(levels), "volume_up", context=MEMBER_CTX)

    services = [call.args[1] for call in hass.services.async_call.await_args_list]
    assert services == ["volume_set", "volume_up"]
    assert_acted_as(hass, MEMBER_ID)


async def test_a_media_volume_shortcut_acts_as_the_user(monkeypatch) -> None:
    from types import SimpleNamespace

    hass, _, _ = _media(monkeypatch)
    hass.states.get.side_effect = lambda eid: SimpleNamespace(
        state="playing", attributes={"volume_level": 0.4}
    )
    install_auth(hass)
    assert await async_try_media_shortcut(hass, "volume up", lang="en", context=MEMBER_CTX) == (True, "")
    assert len(hass.services.async_call.await_args_list) == len(PLAYERS)
    assert_acted_as(hass, MEMBER_ID)


async def test_a_media_volume_shortcut_is_denied_without_a_user(monkeypatch) -> None:
    from types import SimpleNamespace

    hass, _, _ = _media(monkeypatch)
    hass.states.get.side_effect = lambda eid: SimpleNamespace(
        state="playing", attributes={"volume_level": 0.4}
    )
    install_auth(hass)
    assert _denied(await async_try_media_shortcut(hass, "volume up", lang="en", context=Context()))
    hass.services.async_call.assert_not_awaited()


# ── denied: nothing is called, the user is told ───────────────────────────────

CALLERS = pytest.mark.parametrize(
    "context",
    [
        None,
        Context(),
        Context(user_id="user-unknown"),
        Context(user_id=INACTIVE_ID),
        Context(user_id=READ_ONLY_ID),
    ],
    ids=["no-context", "no-user", "unknown-user", "inactive-user", "read-only-user"],
)


@SHORTCUTS
@CALLERS
async def test_a_caller_who_may_not_control_is_denied(monkeypatch, scenario, context) -> None:
    hass, run, _ = scenario(monkeypatch)
    install_auth(
        hass,
        make_user(MEMBER_ID),
        make_user(INACTIVE_ID, active=False),
        make_user(READ_ONLY_ID, controllable=()),
    )

    assert _denied(await run(context))
    hass.services.async_call.assert_not_awaited()


@SHORTCUTS
async def test_an_unavailable_auth_backend_fails_closed(monkeypatch, scenario) -> None:
    hass, run, _ = scenario(monkeypatch)
    hass.auth = MagicMock()
    hass.auth.async_get_user = AsyncMock(side_effect=RuntimeError("auth backend down"))
    hass.services.async_call.reset_mock()

    assert _denied(await run(MEMBER_CTX))
    hass.services.async_call.assert_not_awaited()


@SHORTCUTS
async def test_a_permission_check_that_raises_fails_closed(monkeypatch, scenario) -> None:
    hass, run, _ = scenario(monkeypatch)
    user = make_user(MEMBER_ID)

    def boom(entity_id, key):
        raise RuntimeError("policy unavailable")

    user.permissions.check_entity = boom
    install_auth(hass, user)

    assert _denied(await run(MEMBER_CTX))
    hass.services.async_call.assert_not_awaited()


# ── all or nothing across several targets ─────────────────────────────────────


async def test_a_sweep_with_one_forbidden_light_changes_none(monkeypatch) -> None:
    hass, run, _ = _sweep(monkeypatch)
    install_auth(hass, make_user(MEMBER_ID, controllable=set(LIGHTS) - {"light.bed_left"}))

    assert _denied(await run(MEMBER_CTX))
    hass.services.async_call.assert_not_awaited()


async def test_a_media_command_with_one_forbidden_player_changes_none(monkeypatch) -> None:
    hass, run, _ = _media(monkeypatch)
    install_auth(hass, make_user(MEMBER_ID, controllable={"media_player.kitchen"}))

    assert _denied(await run(MEMBER_CTX))
    hass.services.async_call.assert_not_awaited()


async def test_permission_for_a_different_entity_does_not_authorize_the_action(monkeypatch) -> None:
    hass, run, _ = _action(monkeypatch)
    install_auth(hass, make_user(MEMBER_ID, controllable={"switch.other"}))

    assert _denied(await run(MEMBER_CTX))
    hass.services.async_call.assert_not_awaited()


# ── denial is not reached for non-matches (fall-through stays silent) ─────────


async def test_a_message_that_is_not_a_shortcut_still_falls_through_without_auth(monkeypatch) -> None:
    hass, _, _ = _action(monkeypatch)
    install_auth(hass)
    assert await async_try_action_shortcut(hass, "what time is it", lang="en", context=None) is None
    hass.auth.async_get_user.assert_not_awaited()
