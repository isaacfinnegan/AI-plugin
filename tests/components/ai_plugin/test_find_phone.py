"""Tests for "where is my phone" (shortcuts.phone and its orchestrator wiring).

Covers the per-language request patterns, finding a person's Companion-app
phones through person → tracker → mobile_app entry, the Android and iOS
ring payloads, the repeat rings, whose phone rings (named, speaker, the
only phone in the home, or nobody), and the option gate.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.ai_plugin import shortcuts
from custom_components.ai_plugin.authorization import DENIED
from custom_components.ai_plugin.orchestrator import Orchestrator
from custom_components.ai_plugin.shortcuts import phone as phone_mod
from custom_components.ai_plugin.shortcuts.phone import (
    RING_PHONE_SCHEMA,
    async_ring_phone,
    match_find_phone,
    person_for_user,
    phones_of,
    resolve_owner,
)

from homeassistant.core import Context

from .shortcut_auth import MEMBER_CTX, MEMBER_ID, install_auth, make_user


# ── stubs ─────────────────────────────────────────────────────────────────────


def _state(entity_id, state="home", **attrs):
    return SimpleNamespace(entity_id=entity_id, state=state, attributes=attrs)


BEN = "person.ben"
LENA = "person.lena"
LENA_USER_ID = "u-lena"
BEN_USER_ID = "u-ben"
BEN_CTX = Context(user_id=BEN_USER_ID)
LENA_CTX = Context(user_id=LENA_USER_ID)
BENS_PHONE = "device_tracker.bens_pixel"
LENAS_PHONE = "device_tracker.lenas_iphone"


def _account(user_id, *, admin=False, active=True):
    """A Home Assistant user. Being an administrator grants no delivery: what
    counts is the person linked to the user, or an explicit delivery grant."""
    user = make_user(user_id, active=active)
    user.is_admin = admin
    return user


class _Hass:
    """Two people, each with one Companion-app phone, plus a router tracker."""

    def __init__(
        self,
        *,
        pixel_state="home",
        pixel_attrs=None,
        services=None,
        failing=(),
        keep_tasks=False,
        users=None,
        grants=None,
    ):
        self._states = {
            BEN: _state(
                BEN, friendly_name="Ben Miller", user_id="u-ben",
                device_trackers=["device_tracker.bens_pixel", "device_tracker.router_pixel"],
            ),
            LENA: _state(
                LENA, friendly_name="Lena Miller", user_id="u-lena",
                device_trackers=["device_tracker.lenas_iphone"],
            ),
            "device_tracker.bens_pixel": _state(
                "device_tracker.bens_pixel", pixel_state,
                **(pixel_attrs if pixel_attrs is not None else {"in_zones": ["zone.home"]}),
            ),
            "device_tracker.lenas_iphone": _state("device_tracker.lenas_iphone", "home"),
        }
        self.states = SimpleNamespace(
            get=self._states.get,
            async_all=lambda domain: [
                s for s in self._states.values() if s.entity_id.startswith(domain + ".")
            ],
        )
        entries = {
            "e-pixel": SimpleNamespace(data={"device_name": "Ben's Pixel", "os_name": "Android"}),
            "e-iphone": SimpleNamespace(data={"device_name": "Lena’s iPhone", "os_name": "iOS"}),
        }
        # The integration's own config entry carries the delivery grants.
        own_entry = SimpleNamespace(
            options={"delivery_grants": grants} if grants is not None else {}
        )
        self.config_entries = SimpleNamespace(
            async_get_entry=entries.get,
            async_entries=lambda domain=None: [own_entry] if domain == "ai_plugin" else [],
        )
        known = services if services is not None else {"mobile_app_bens_pixel", "mobile_app_lenas_iphone"}
        self.calls: list[tuple[str, dict]] = []
        self.contexts: list[Context | None] = []

        async def _call(domain, service, data, **kwargs):
            if service in failing:
                raise RuntimeError("push failed")
            self.calls.append((service, data))
            self.contexts.append(kwargs.get("context"))

        self.services = SimpleNamespace(
            has_service=lambda domain, service: domain == "notify" and service in known,
            async_call=_call,
        )
        self.tasks: list = []
        self._keep_tasks = keep_tasks
        # By default there is an administrator (MEMBER_CTX) with no delivery
        # grant, alongside the two household members linked to person.ben and
        # person.lena.
        install_auth(
            self,
            *(
                users
                or (
                    _account(MEMBER_ID, admin=True),
                    _account(BEN_USER_ID),
                    _account(LENA_USER_ID),
                )
            ),
        )

    def async_create_task(self, coro):
        """Record the background rings; run them only where a test awaits them."""
        if not self._keep_tasks:
            coro.close()
        self.tasks.append(coro)


@pytest.fixture(autouse=True)
def _registry(monkeypatch):
    trackers = {
        "device_tracker.bens_pixel": SimpleNamespace(platform="mobile_app", config_entry_id="e-pixel"),
        "device_tracker.lenas_iphone": SimpleNamespace(platform="mobile_app", config_entry_id="e-iphone"),
        "device_tracker.router_pixel": SimpleNamespace(platform="fritz", config_entry_id="e-fritz"),
    }
    reg = SimpleNamespace(async_get=trackers.get)
    monkeypatch.setattr(shortcuts.registry.er, "async_get", lambda hass: reg)


# ── the request patterns ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "msg,lang,owner",
    [
        ("Where is my phone?", "en", ""),
        ("Where's my phone", "en", ""),
        ("where did I leave my phone", "en", ""),
        ("Ring my phone.", "en", ""),
        ("I can't find my phone", "en", ""),
        ("Where's Lena's phone?", "en", "lena"),
        ("where is lenas phone", "en", "lenas"),
        ("Find Lena’s iPhone", "en", "lena"),
        ("Wo ist mein Handy?", "de", ""),
        ("Wo habe ich mein Handy hingelegt", "de", ""),
        ("Lass mein Handy klingeln", "de", ""),
        ("Ich finde mein Handy nicht", "de", ""),
        ("Wo ist das Handy von Lena?", "de", "lena"),
        ("Wo ist Lenas Handy?", "de", "lenas"),
        ("Où est mon téléphone ?", "fr", ""),
        ("Fais sonner mon portable", "fr", ""),
        ("Je ne trouve pas mon téléphone", "fr", ""),
        ("Où est le téléphone de Lena", "fr", "lena"),
        ("¿Dónde está mi móvil?", "es", ""),
        ("Waar is mijn telefoon?", "nl", ""),
        ("Gdzie jest mój telefon?", "pl", ""),
        ("Onde está o meu telemóvel?", "pt", ""),
    ],
)
def test_find_phone_requests_match(msg, lang, owner):
    assert match_find_phone(msg, lang) == owner


@pytest.mark.parametrize(
    "msg,lang",
    [
        ("Where is the phone charger?", "en"),
        ("Where is my car?", "en"),
        ("Call mom", "en"),
        ("Turn on the phone light", "en"),
        ("What is the battery of my phone", "en"),
        ("Wo ist mein Auto?", "de"),
        ("Wie voll ist mein Handy?", "de"),
        ("", "en"),
    ],
)
def test_other_requests_do_not_match(msg, lang):
    assert match_find_phone(msg, lang) is None


def test_a_my_word_captured_as_owner_means_the_speaker():
    # "wo ist mein handy" reaches the named pattern too; "mein" is no name.
    assert match_find_phone("wo liegt mein handy", "de") == ""


# ── finding the phones ────────────────────────────────────────────────────────


def test_phones_come_from_the_persons_companion_app_trackers():
    hass = _Hass()
    phones = phones_of(hass, BEN)
    assert [(p.service, p.apple) for p in phones] == [("mobile_app_bens_pixel", False)]
    assert [(p.service, p.apple) for p in phones_of(hass, LENA)] == [
        ("mobile_app_lenas_iphone", True)
    ]


def test_a_phone_without_a_notify_service_is_skipped():
    hass = _Hass(services={"mobile_app_lenas_iphone"})
    assert phones_of(hass, BEN) == []


def test_unknown_person_has_no_phones():
    assert phones_of(_Hass(), "person.nobody") == []


def test_person_for_user_and_voice_memory_key():
    hass = _Hass()
    assert person_for_user(hass, "u-lena") == LENA
    assert person_for_user(hass, "person_ben") == BEN
    assert person_for_user(hass, "person_ghost") is None
    assert person_for_user(hass, None) is None


# ── whose phone ───────────────────────────────────────────────────────────────


def _finder(name):
    return {"lena": LENA, "ben": BEN}.get(name.casefold())


def test_named_owner_wins_over_the_speaker():
    assert resolve_owner(_Hass(), "lena", speaker_person=BEN, find_person=_finder) == LENA


def test_possessive_is_stripped_when_the_name_alone_does_not_match():
    assert resolve_owner(_Hass(), "lena's", speaker_person=None, find_person=_finder) == LENA


def test_unknown_name_rings_nobody():
    assert resolve_owner(_Hass(), "bob", speaker_person=BEN, find_person=_finder) is None


def test_my_phone_is_the_speakers():
    assert resolve_owner(_Hass(), "", speaker_person=LENA, find_person=_finder) == LENA


def test_unknown_speaker_with_two_phones_in_the_home_rings_nobody():
    assert resolve_owner(_Hass(), "", speaker_person=None, find_person=_finder) is None


def test_unknown_speaker_with_one_phone_in_the_home_rings_it():
    hass = _Hass(services={"mobile_app_bens_pixel"})
    assert resolve_owner(hass, "", speaker_person=None, find_person=_finder) == BEN


# ── ringing ───────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_android_rings_through_the_alarm_stream():
    hass = _Hass()
    reply = await async_ring_phone(hass, BEN, "en", own=True, context=BEN_CTX)
    assert reply == "Ringing your phone."
    service, data = hass.calls[0]
    assert service == "mobile_app_bens_pixel"
    assert data["message"] == "TTS"
    assert data["data"]["media_stream"] == "alarm_stream_max"
    assert data["data"]["tts_text"] == "Here I am!"
    assert data["data"]["priority"] == "high" and data["data"]["ttl"] == 0


@pytest.mark.asyncio
async def test_iphone_rings_with_a_critical_alert():
    hass = _Hass()
    reply = await async_ring_phone(hass, LENA, "de", own=False, context=LENA_CTX)
    assert reply == "Ich lasse das Handy von Lena klingeln."
    service, data = hass.calls[0]
    assert service == "mobile_app_lenas_iphone"
    assert data["data"]["push"]["sound"] == {"name": "default", "critical": 1, "volume": 1.0}
    assert data["message"] == "Hier bin ich!"


@pytest.mark.asyncio
async def test_it_rings_again_in_the_background(monkeypatch):
    sleeps: list[float] = []

    async def _sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(phone_mod.asyncio, "sleep", _sleep)
    hass = _Hass(keep_tasks=True)
    await async_ring_phone(hass, BEN, "en", own=True, context=BEN_CTX)
    assert len(hass.calls) == 1 and len(hass.tasks) == 1
    await hass.tasks[0]
    assert len(hass.calls) == phone_mod.RINGS
    assert sleeps == [phone_mod.RING_GAP_S] * (phone_mod.RINGS - 1)


@pytest.mark.asyncio
async def test_a_phone_seen_elsewhere_says_where():
    hass = _Hass(pixel_state="Office", pixel_attrs={"in_zones": ["zone.office"]})
    reply = await async_ring_phone(hass, BEN, "en", own=True, context=BEN_CTX)
    assert reply == "Ringing your phone. Home Assistant last saw it at Office."


@pytest.mark.asyncio
async def test_a_phone_away_from_any_zone_says_so():
    hass = _Hass(pixel_state="not_home", pixel_attrs={})
    reply = await async_ring_phone(hass, BEN, "en", own=True, context=BEN_CTX)
    assert reply.endswith("last saw it away from home.")


@pytest.mark.asyncio
async def test_a_phone_at_home_adds_nothing():
    hass = _Hass(pixel_state="unknown", pixel_attrs={})
    assert await async_ring_phone(hass, BEN, "en", own=True, context=BEN_CTX) == "Ringing your phone."


@pytest.mark.asyncio
async def test_a_failed_push_is_reported_not_announced():
    hass = _Hass(failing={"mobile_app_bens_pixel"})
    reply = await async_ring_phone(hass, BEN, "en", own=True, context=BEN_CTX)
    assert reply == "I couldn't reach the phone."
    assert hass.tasks == []


@pytest.mark.asyncio
async def test_a_person_without_a_phone_gets_none():
    hass = _Hass(services=set())
    assert await async_ring_phone(hass, BEN, "en", own=True, context=BEN_CTX) is None


# ── orchestrator wiring ───────────────────────────────────────────────────────


def _orch(speaker=None):
    orch = Orchestrator.__new__(Orchestrator)
    orch._hass = _Hass()
    orch._entry = MagicMock()
    # A saved value from when this was an option no longer means anything.
    orch._entry.options = {"find_phone": False}
    orch._voice_id = SimpleNamespace(find_person=_finder)
    orch._turn_speakers = {"sat": speaker} if speaker is not None else {}
    return orch


@pytest.mark.asyncio
async def test_shortcut_rings_the_app_users_phone():
    orch = _orch()
    reply = await orch._find_phone_shortcut("", LENA_USER_ID, None, "en", LENA_CTX)
    assert reply == "Ringing your phone."
    assert orch._hass.calls[0][0] == "mobile_app_lenas_iphone"


@pytest.mark.asyncio
async def test_shortcut_rings_the_recognised_speakers_phone():
    import asyncio

    orch = _orch()
    identity = SimpleNamespace(person_id=BEN)
    task = asyncio.get_running_loop().create_future()
    task.set_result(identity)
    orch._hass = _Hass(grants={MEMBER_ID: {"persons": [BEN]}})
    reply = await orch._find_phone_shortcut("", None, task, "en", MEMBER_CTX)
    assert reply == "Ringing your phone."
    assert orch._hass.calls[0][0] == "mobile_app_bens_pixel"


@pytest.mark.asyncio
async def test_shortcut_hands_an_unknown_speaker_to_the_llm():
    orch = _orch()
    assert await orch._find_phone_shortcut("", None, None, "en", MEMBER_CTX) is None
    assert orch._hass.calls == []


@pytest.mark.asyncio
async def test_tool_rings_the_speaker_recognised_this_turn():
    orch = _orch(speaker=LENA)
    orch._hass = _Hass(grants={MEMBER_ID: {"persons": [LENA]}})
    result = await orch._ring_phone_tool({}, None, "sat", "en", context=MEMBER_CTX)
    assert "Ringing your phone." in result
    assert orch._hass.calls[0][0] == "mobile_app_lenas_iphone"


@pytest.mark.asyncio
async def test_tool_rings_a_named_person():
    orch = _orch(speaker=LENA)
    orch._hass = _Hass(grants={MEMBER_ID: {"persons": [BEN]}})
    result = await orch._ring_phone_tool({"person": "Ben"}, None, "sat", "en", context=MEMBER_CTX)
    assert "Ringing Ben's phone." in result


@pytest.mark.asyncio
async def test_tool_asks_whose_phone_when_nobody_is_known():
    orch = _orch()
    result = await orch._ring_phone_tool({}, None, "sat", "en", context=MEMBER_CTX)
    assert result.startswith("[No phone rang.")
    assert "Ben Miller, Lena Miller" in result
    assert orch._hass.calls == []


def test_the_ring_tool_is_always_offered():
    orch = _orch()
    orch._mcp = orch._web_search = orch._browse_url = orch._memory = orch._ha_local = None
    orch._prune_schemas = False
    names = [s["function"]["name"] for s in orch._tool_schemas_for("hi", False, None)]
    assert names == [RING_PHONE_SCHEMA["function"]["name"]]


@pytest.mark.asyncio
async def test_a_find_my_phone_turn_rings_without_reaching_the_llm():
    """Also for a setup that saved the old option as off."""
    from custom_components.ai_plugin.context_manager import ContextManager

    orch = _orch()
    orch._voice_id = None
    orch._context_mgr = ContextManager(max_tokens=8192)
    orch._summarization_enabled = False
    orch._prune_schemas = False
    orch._bg_tasks = set()
    orch._mcp = orch._memory = orch._web_search = orch._browse_url = orch._ha_local = None
    orch._max_tool_iterations = 5
    orch._last_entities = {}
    orch._conv_locks = {}
    orch._location = SimpleNamespace(async_resolve=AsyncMock(return_value={}))
    orch._provider = MagicMock()
    orch._provider.async_complete = AsyncMock(return_value="No idea.")
    core = "custom_components.ai_plugin.orchestrator.core"
    with patch(f"{core}.try_shortcut", return_value=None), \
         patch(f"{core}.async_try_media_shortcut", AsyncMock(return_value=None)), \
         patch(f"{core}.async_try_domain_sweep_shortcut", AsyncMock(return_value=None)), \
         patch(f"{core}.async_try_action_shortcut", AsyncMock(return_value=None)):
        reply = await orch.async_process(
            "Where is my phone?", "c1", "en", user_id=LENA_USER_ID, context=LENA_CTX
        )
    assert reply == "Ringing your phone."
    assert orch._hass.calls[0][0] == "mobile_app_lenas_iphone"
    orch._provider.async_complete.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_find_my_phone_turn_without_an_authenticated_user_rings_nothing():
    """The turn is answered as denied, nothing rings, and the LLM is not asked."""
    from custom_components.ai_plugin.context_manager import ContextManager

    orch = _orch()
    orch._voice_id = None
    orch._context_mgr = ContextManager(max_tokens=8192)
    orch._summarization_enabled = False
    orch._prune_schemas = False
    orch._bg_tasks = set()
    orch._mcp = orch._memory = orch._web_search = orch._browse_url = orch._ha_local = None
    orch._max_tool_iterations = 5
    orch._last_entities = {}
    orch._conv_locks = {}
    orch._location = SimpleNamespace(async_resolve=AsyncMock(return_value={}))
    orch._provider = MagicMock()
    orch._provider.async_complete = AsyncMock(return_value="No idea.")
    core = "custom_components.ai_plugin.orchestrator.core"
    with patch(f"{core}.try_shortcut", return_value=None), \
         patch(f"{core}.async_try_media_shortcut", AsyncMock(return_value=None)), \
         patch(f"{core}.async_try_domain_sweep_shortcut", AsyncMock(return_value=None)), \
         patch(f"{core}.async_try_action_shortcut", AsyncMock(return_value=None)):
        reply = await orch.async_process(
            "Where is my phone?", "c1", "en", user_id=LENA_USER_ID, context=Context()
        )
    assert reply == DENIED
    _no_side_effects(orch._hass)
    orch._provider.async_complete.assert_not_awaited()


# ── who may ring: the user linked to that person, or an explicit grant ────────
#
# Ringing is a ``notify`` service call, which carries no per-entity permission,
# so the phone's device tracker is no authority for it: authorization is made
# per person from the original Home Assistant user. An administrator has no
# special right to anyone's phone.


def _no_side_effects(hass) -> None:
    assert hass.calls == [] and hass.contexts == [] and hass.tasks == []


@pytest.mark.asyncio
async def test_the_push_and_every_repeat_ring_carry_the_callers_context(monkeypatch):
    async def _sleep(_seconds):
        return None

    monkeypatch.setattr(phone_mod.asyncio, "sleep", _sleep)
    hass = _Hass(keep_tasks=True)
    await async_ring_phone(hass, BEN, "en", own=True, context=BEN_CTX)
    await hass.tasks[0]
    assert len(hass.contexts) == phone_mod.RINGS
    assert all(ctx is BEN_CTX for ctx in hass.contexts)


@pytest.mark.asyncio
async def test_the_user_linked_to_a_person_rings_their_own_phone():
    hass = _Hass()
    reply = await async_ring_phone(hass, BEN, "en", own=True, context=BEN_CTX)
    assert reply == "Ringing your phone."
    assert [service for service, _ in hass.calls] == ["mobile_app_bens_pixel"]
    assert hass.contexts == [BEN_CTX]
    hass.auth.async_get_user.assert_awaited_with(BEN_USER_ID)


@pytest.mark.asyncio
async def test_a_user_may_not_ring_another_persons_phone():
    """Ben is linked to person.ben only: Lena's iPhone stays quiet."""
    hass = _Hass()
    assert await async_ring_phone(hass, LENA, "en", own=False, context=BEN_CTX) == DENIED
    _no_side_effects(hass)


@pytest.mark.asyncio
async def test_an_administrator_may_not_ring_anyones_phone_without_a_grant():
    hass = _Hass()
    assert await async_ring_phone(hass, LENA, "en", own=False, context=MEMBER_CTX) == DENIED
    _no_side_effects(hass)


@pytest.mark.asyncio
async def test_a_grant_lets_that_user_ring_that_persons_phone_only():
    hass = _Hass(grants={BEN_USER_ID: {"persons": [LENA]}})
    assert await async_ring_phone(hass, LENA, "en", own=False, context=BEN_CTX) == "Ringing Lena's phone."
    assert [service for service, _ in hass.calls] == ["mobile_app_lenas_iphone"]
    assert hass.contexts == [BEN_CTX]
    # The grant is Ben's: nobody else gains it, and it names no other person.
    other = _Hass(grants={BEN_USER_ID: {"persons": [LENA]}})
    assert await async_ring_phone(other, LENA, "en", own=False, context=MEMBER_CTX) == DENIED
    _no_side_effects(other)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "grants",
    [
        {BEN_USER_ID: {"persons": "person.lena"}},
        {BEN_USER_ID: {"persons": [None, 7]}},
        {BEN_USER_ID: {"satellites": ["sat"], "broadcast": True}},
        {BEN_USER_ID: "all"},
        {"*": {"persons": [LENA]}},
        ["person.lena"],
    ],
    ids=["string-not-list", "junk-entries", "other-kinds", "not-a-dict", "wildcard", "not-a-table"],
)
async def test_a_malformed_or_unrelated_grant_grants_no_phone(grants):
    hass = _Hass(grants=grants)
    assert await async_ring_phone(hass, LENA, "en", own=False, context=BEN_CTX) == DENIED
    _no_side_effects(hass)


@pytest.mark.asyncio
async def test_a_tracker_permission_is_not_notify_permission():
    """A user who may control the phone's tracker entity still may not ring it."""
    hass = _Hass(users=[make_user(BEN_USER_ID)])
    assert await async_ring_phone(hass, LENA, "en", own=False, context=BEN_CTX) == DENIED
    _no_side_effects(hass)
    user = hass.auth.async_get_user.side_effect(BEN_USER_ID)
    assert user.checked == []  # no entity permission was even consulted


@pytest.mark.asyncio
async def test_the_phone_set_is_frozen_before_the_check_and_not_widened_after(monkeypatch):
    """A phone that appears while the check is running is not rung."""
    hass = _Hass()
    real = phone_mod.phones_of(hass, BEN)
    late = phone_mod.Phone("mobile_app_late", "Late", False, "device_tracker.late")
    calls = {"n": 0}

    def _phones(_hass, _person):
        calls["n"] += 1
        return list(real) if calls["n"] == 1 else [*real, late]

    monkeypatch.setattr(phone_mod, "phones_of", _phones)
    await async_ring_phone(hass, BEN, "en", own=True, context=BEN_CTX)
    assert calls["n"] == 1
    assert [service for service, _ in hass.calls] == ["mobile_app_bens_pixel"]


@pytest.mark.asyncio
async def test_a_user_linked_to_nobody_rings_nothing():
    hass = _Hass(users=[_account(MEMBER_ID)])
    assert await async_ring_phone(hass, BEN, "en", own=True, context=MEMBER_CTX) == DENIED
    _no_side_effects(hass)


@pytest.mark.asyncio
async def test_a_person_state_that_names_no_user_lets_no_one_ring_it():
    hass = _Hass()
    hass._states[BEN].attributes.pop("user_id")
    assert await async_ring_phone(hass, BEN, "en", own=True, context=BEN_CTX) == DENIED
    _no_side_effects(hass)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "context",
    [None, Context(), Context(user_id="user-unknown")],
    ids=["no-context", "no-user", "unknown-user"],
)
async def test_without_an_authenticated_known_user_no_phone_rings(context):
    hass = _Hass()
    assert await async_ring_phone(hass, BEN, "en", own=True, context=context) == DENIED
    _no_side_effects(hass)


@pytest.mark.asyncio
@pytest.mark.parametrize("admin", [False, True], ids=["member", "administrator"])
async def test_an_inactive_user_rings_nothing(admin):
    hass = _Hass(users=[_account(BEN_USER_ID, admin=admin, active=False)])
    assert await async_ring_phone(hass, BEN, "en", own=True, context=BEN_CTX) == DENIED
    _no_side_effects(hass)


@pytest.mark.asyncio
async def test_a_failing_user_lookup_denies_instead_of_ringing():
    hass = _Hass()
    hass.auth.async_get_user.side_effect = RuntimeError("auth unavailable")
    assert await async_ring_phone(hass, BEN, "en", own=True, context=BEN_CTX) == DENIED
    _no_side_effects(hass)


@pytest.mark.asyncio
async def test_a_person_without_a_phone_is_only_reported_to_their_own_user():
    """Nothing to ring is no denial for the owner, but a stranger learns nothing."""
    hass = _Hass(services=set())
    assert await async_ring_phone(hass, BEN, "en", own=True, context=BEN_CTX) is None
    assert await async_ring_phone(hass, BEN, "en", own=False, context=LENA_CTX) == DENIED
    _no_side_effects(hass)


@pytest.mark.asyncio
async def test_a_failed_push_to_an_authorised_phone_is_still_reported_not_denied():
    hass = _Hass(failing={"mobile_app_bens_pixel"})
    assert await async_ring_phone(hass, BEN, "en", own=True, context=BEN_CTX) == "I couldn't reach the phone."


@pytest.mark.asyncio
async def test_shortcut_rings_the_app_users_own_phone_as_that_user():
    orch = _orch()
    orch._hass = _Hass()
    reply = await orch._find_phone_shortcut("", LENA_USER_ID, None, "en", LENA_CTX)
    assert reply == "Ringing your phone."
    assert orch._hass.contexts == [LENA_CTX]


@pytest.mark.asyncio
async def test_shortcut_denied_when_the_app_user_asks_for_someone_elses_phone():
    orch = _orch()
    orch._hass = _Hass()
    orch._find_person = lambda name: BEN
    reply = await orch._find_phone_shortcut("Ben", LENA_USER_ID, None, "en", LENA_CTX)
    assert reply == DENIED
    _no_side_effects(orch._hass)


@pytest.mark.asyncio
async def test_the_phone_rung_is_the_speakers_but_the_authorising_user_is_the_caller():
    """A recognised voice picks whose phone; it never lends that person's rights."""
    import asyncio

    orch = _orch()
    orch._hass = _Hass(users=[_account(MEMBER_ID)])
    identity = SimpleNamespace(person_id=BEN)
    task = asyncio.get_running_loop().create_future()
    task.set_result(identity)
    assert await orch._find_phone_shortcut("", None, task, "en", MEMBER_CTX) == DENIED
    _no_side_effects(orch._hass)


@pytest.mark.asyncio
async def test_tool_denied_rings_nothing_and_does_not_claim_a_ring():
    orch = _orch(speaker=LENA)
    orch._hass = _Hass(users=[_account(MEMBER_ID)])
    result = await orch._ring_phone_tool({}, None, "sat", "en", context=MEMBER_CTX)
    assert DENIED in result
    _no_side_effects(orch._hass)


@pytest.mark.asyncio
async def test_tool_with_no_context_rings_nothing():
    orch = _orch(speaker=LENA)
    orch._hass = _Hass()
    result = await orch._ring_phone_tool({}, None, "sat", "en")
    assert DENIED in result
    _no_side_effects(orch._hass)


# ── who may ring ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_user_rings_only_their_own_persons_phone():
    hass = _Hass()
    assert await async_ring_phone(hass, BEN, "en", own=True, context=BEN_CTX) == "Ringing your phone."
    reply = await async_ring_phone(hass, LENA, "en", own=False, context=BEN_CTX)
    assert reply == DENIED
    assert [service for service, _ in hass.calls] == ["mobile_app_bens_pixel"]


@pytest.mark.asyncio
@pytest.mark.parametrize("context", [None, Context(), Context(user_id="ghost")])
async def test_a_caller_without_an_active_user_rings_nothing(context):
    hass = _Hass()
    assert await async_ring_phone(hass, BEN, "en", own=True, context=context) == DENIED
    assert hass.calls == []


@pytest.mark.asyncio
async def test_an_inactive_administrator_rings_nothing():
    hass = _Hass(users=(_account(MEMBER_ID, admin=True, active=False),))
    assert await async_ring_phone(hass, BEN, "en", own=True, context=MEMBER_CTX) == DENIED
    assert hass.calls == []
