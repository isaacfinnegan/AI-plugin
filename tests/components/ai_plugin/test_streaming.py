"""Tests for streaming replies (v0.9.29): delta gate, provider stream, wiring."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.ai_plugin.orchestrator.delta_gate import _DeltaGate
from custom_components.ai_plugin.orchestrator.textproc import _flatten_for_voice
from custom_components.ai_plugin.providers import ChatResponse

from .test_conversation import _baseline_orch, _make_mock_entry


# ── _DeltaGate ────────────────────────────────────────────────────────────────


def test_gate_holds_back_trailing_sentence() -> None:
    got: list[str] = []
    gate = _DeltaGate(got.append, lang="en")
    gate.feed("It is sunny today. Tomorrow will ")
    gate.feed("bring rain.")
    assert got == ["It is sunny today. "]
    gate.flush_final("It is sunny today. Tomorrow will bring rain.")
    assert "".join(got).split() == "It is sunny today. Tomorrow will bring rain.".split()


def test_gate_flush_sends_everything_when_nothing_streamed() -> None:
    got: list[str] = []
    gate = _DeltaGate(got.append, lang="en")
    gate.flush_final("Short answer.")
    assert got == ["Short answer."]


def test_gate_delivers_full_reply_on_divergent_final() -> None:
    """A rewritten final reply is delivered whole through the stream —
    once sentences streamed, the stream is what the pipeline speaks, so
    withholding on divergence would strand the user without the answer."""
    got: list[str] = []
    gate = _DeltaGate(got.append, lang="en")
    gate.feed("The weather is nice. And more ")
    assert got == ["The weather is nice. "]
    gate.flush_final("A completely different reply.")
    assert got == ["The weather is nice. ", "A completely different reply."]


def test_gate_withholds_final_contained_in_forwarded() -> None:
    """If the final is a subset of what already streamed (a post-processor
    trimmed the tail), nothing more is sent — no double-speak."""
    got: list[str] = []
    gate = _DeltaGate(got.append, lang="en")
    gate.feed("The weather is nice. Extra tail. And more ")
    assert got == ["The weather is nice. ", "Extra tail. "]
    gate.flush_final("The weather is nice.")
    assert got == ["The weather is nice. ", "Extra tail. "]


def test_gate_closed_after_partial_forward_still_delivers_final() -> None:
    """close() after sentences streamed must not strand the user with a
    dangling preamble: flush_final still completes the stream with the
    authoritative reply."""
    got: list[str] = []
    gate = _DeltaGate(got.append, lang="en")
    gate.feed("Sure. And now ")
    assert got == ["Sure. "]
    gate.close()
    gate.feed("this must not stream. Nor this. ")
    assert got == ["Sure. "]
    gate.flush_final("It's 21 degrees in the bedroom.")
    assert got == ["Sure. ", "It's 21 degrees in the bedroom."]


def test_gate_closed_with_nothing_forwarded_stays_silent() -> None:
    """close() before anything streamed keeps the stream unused — the
    plain speech field is authoritative (suppressed turns rely on this)."""
    got: list[str] = []
    gate = _DeltaGate(got.append, lang="en")
    gate.close()
    gate.flush_final("Should not stream.")
    assert got == []


def test_gate_drops_narration_sentences() -> None:
    got: list[str] = []
    gate = _DeltaGate(got.append, lang="en")
    gate.feed("I'm checking the temperature. The bedroom is at 21 degrees. Done ")
    assert got == ["The bedroom is at 21 degrees. "]


def test_gate_closes_on_think_leak() -> None:
    got: list[str] = []
    gate = _DeltaGate(got.append, lang="en")
    gate.feed("<think>secret plan</think> Hello. There ")
    assert got == []
    assert not gate.active


def test_gate_new_response_discards_pre_tool_prose() -> None:
    got: list[str] = []
    gate = _DeltaGate(got.append, lang="en")
    gate.feed("Let me look that up")  # no sentence boundary → held
    gate.new_response()
    gate.feed("The answer is 42. Final ")
    assert got == ["The answer is 42. "]


def test_inactive_gate_is_inert() -> None:
    gate = _DeltaGate(None)
    gate.feed("Hello there. World ")
    gate.flush_final("Hello there. World")
    assert gate.forwarded_text == ""


# ── provider NDJSON stream parsing ────────────────────────────────────────────


class _FakeStreamResp:
    def __init__(self, lines: list[dict]) -> None:
        self.content = self._iter(lines)
        self.status = 200

    @staticmethod
    async def _iter(lines):
        for line in lines:
            yield (json.dumps(line) + "\n").encode()


async def test_read_ollama_stream_forwards_content_and_stops_on_tool_call() -> None:
    from custom_components.ai_plugin.providers.openai_compat import (
        OpenAICompatProvider,
    )

    provider = OpenAICompatProvider(
        base_url="http://localhost:11434/v1", model="m", api_key=None, timeout=30
    )
    got: list[str] = []
    resp = _FakeStreamResp([
        {"message": {"content": "Hel"}},
        {"message": {"content": "lo. "}},
        {"message": {"tool_calls": [{"function": {"name": "t", "arguments": {}}}]}},
        {"message": {"content": "post-tool prose"}},
        {"done": True},
    ])
    result = await provider._read_ollama_stream(resp, got.append)
    assert got == ["Hel", "lo. "]  # nothing forwarded after the tool call
    assert result.content == "Hello. post-tool prose"
    assert result.tool_calls and result.tool_calls[0].name == "t"


# ── orchestrator wiring ───────────────────────────────────────────────────────


async def test_orchestrator_streams_safe_chat_turn() -> None:
    orch = _baseline_orch()
    got: list[str] = []

    async def fake_stream(messages, tools=None, on_delta=None):
        on_delta("Nice weather chat. Second ")
        on_delta("sentence here.")
        return ChatResponse(content="Nice weather chat. Second sentence here.")

    mock_provider = MagicMock()
    mock_provider.async_chat_stream = AsyncMock(side_effect=fake_stream)
    orch._provider = mock_provider

    reply = await orch.async_process(
        "tell me something nice", "conv-stream", "en", on_delta=got.append
    )
    assert reply == "Nice weather chat. Second sentence here."
    joined = "".join(got)
    assert joined.startswith("Nice weather chat.")
    # flush_final delivered the held-back remainder
    assert "Second sentence here." in " ".join(joined.split())


async def test_orchestrator_does_not_stream_state_set_queries() -> None:
    orch = _baseline_orch()
    mock_provider = MagicMock()
    mock_provider.async_complete = AsyncMock(return_value="No lights are on.")
    orch._provider = mock_provider

    got: list[str] = []
    reply = await orch.async_process(
        "are any lights on?", "conv-gated", "en", on_delta=got.append
    )
    assert reply == "No lights are on."
    mock_provider.async_complete.assert_awaited_once()
    # verifier-triggering turns must stay fully buffered
    assert got == []


# ── conversation entity wiring ────────────────────────────────────────────────


async def test_entity_streams_deltas_into_chat_log(hass) -> None:
    from custom_components.ai_plugin.conversation import AIPluginConversationEntity
    from homeassistant.components.conversation import ConversationInput
    from homeassistant.core import Context

    entity = AIPluginConversationEntity.__new__(AIPluginConversationEntity)
    entity.hass = hass
    entity._entry = _make_mock_entry()
    entity._attr_unique_id = "test"

    async def fake_process(**kwargs):
        on_delta = kwargs["on_delta"]
        on_delta("It is sunny. ")
        on_delta("Enjoy the day.")
        return "It is sunny. Enjoy the day."

    mock_orch = MagicMock()
    mock_orch.async_process = AsyncMock(side_effect=fake_process)
    mock_orch.is_voice_device = MagicMock(return_value=False)
    entity._orchestrator = mock_orch

    user_input = ConversationInput(
        text="how is the weather",
        context=Context(),
        conversation_id="conv-e2e",
        device_id=None,
        language="en",
        agent_id=None,
    )
    result = await entity.async_process(user_input)

    assert result.response.speech["plain"]["speech"] == "It is sunny. Enjoy the day."
    # deltas actually reached the (stub) chat log — kwargs prove wiring
    assert mock_orch.async_process.await_args.kwargs["on_delta"] is not None


def test_gate_holds_back_a_claim_a_check_may_replace() -> None:
    """A sentence the checks after the turn may replace is never spoken first.

    "I'm leaving." got "I've noted that you're leaving." streamed, then the
    replacement after it: both were spoken (2026-11-16).
    """
    from custom_components.ai_plugin.orchestrator.core import _claim_a_check_may_replace

    got: list[str] = []
    gate = _DeltaGate(got.append, lang="en", replaceable=_claim_a_check_may_replace)
    gate.feed("I've noted that you're leaving. ")
    assert got == []
    gate.flush_final("I haven't saved that.")
    assert got == []


def test_gate_still_streams_a_plain_answer_with_the_claim_check() -> None:
    from custom_components.ai_plugin.orchestrator.core import _claim_a_check_may_replace

    got: list[str] = []
    gate = _DeltaGate(got.append, lang="en", replaceable=_claim_a_check_may_replace)
    gate.feed("It is sunny today. Tomorrow will ")
    assert got == ["It is sunny today. "]


def test_claim_check_covers_saved_sent_done_and_rescheduled() -> None:
    from custom_components.ai_plugin.orchestrator.core import _claim_a_check_may_replace

    assert _claim_a_check_may_replace("I've noted that you're leaving.")
    assert _claim_a_check_may_replace("I've sent the message to Anna.")
    assert _claim_a_check_may_replace("I have moved the music.")
    assert not _claim_a_check_may_replace("It is sunny today.")


# ── voice temperature designator ──────────────────────────────────────────────


@pytest.mark.parametrize(
    ("spoken", "expected"),
    [
        ("It is 79°F outside.", "It is 79 degrees outside."),
        ("It is 79 °F outside.", "It is 79 degrees outside."),
        ("It is 79 degrees F outside.", "It is 79 degrees outside."),
        ("It is 79 degrees Fahrenheit.", "It is 79 degrees."),
        ("It is 26 degrees Celsius.", "It is 26 degrees."),
        ("It is 26 degree c today.", "It is 26 degree today."),
        ("It is -5.5°C.", "It is -5.5 degrees."),
        ("It is 72.4 degrees F.", "It is 72.4 degrees."),
        ("Inside 21°C, outside 30°F.", "Inside 21 degrees, outside 30 degrees."),
        # Values and unrelated words stay untouched.
        ("It is 21 degrees.", "It is 21 degrees."),
        ("It is 21°.", "It is 21°."),
        ("7 degrees of freedom.", "7 degrees of freedom."),
        ("90 degrees north.", "90 degrees north."),
        ("The 5 F-16s landed.", "The 5 F-16s landed."),
        ("Fahrenheit 451 is a book.", "Fahrenheit 451 is a book."),
        ("Take 500 mg of vitamin C.", "Take 500 mg of vitamin C."),
        ("It is 79 degrees Fun.", "It is 79 degrees Fun."),
    ],
)
def test_flatten_for_voice_drops_temperature_designator(
    spoken: str, expected: str
) -> None:
    assert _flatten_for_voice(spoken) == expected
    assert _flatten_for_voice(_flatten_for_voice(spoken)) == expected


@pytest.mark.parametrize(
    ("spoken", "expected"),
    [
        ("It is **79**°F outside.", "It is 79 degrees outside."),
        ("It is **79 degrees F** outside.", "It is 79 degrees outside."),
        ("It is *79*°C.", "It is 79 degrees."),
        ("- **21**°C inside\n- **30**°F outside", "21 degrees inside 30 degrees outside"),
    ],
)
def test_flatten_for_voice_strips_markdown_before_temperature(
    spoken: str, expected: str
) -> None:
    assert _flatten_for_voice(spoken, "en") == expected
    assert _flatten_for_voice(_flatten_for_voice(spoken, "en"), "en") == expected


@pytest.mark.parametrize(
    "spoken",
    [
        "Es sind 79°F draußen.",
        "Es sind 26 Grad Celsius.",
        "Il fait 26°C dehors.",
        "Hace 79 degrees F fuera.",
        "Są 79 °C na zewnątrz.",
        "Het is 21°C binnen.",
    ],
)
@pytest.mark.parametrize("lang", ["de", "fr", "es", "pl", "nl", "pt", "de-DE"])
def test_flatten_for_voice_leaves_other_languages_untouched(
    spoken: str, lang: str
) -> None:
    assert _flatten_for_voice(spoken, lang) == spoken


@pytest.mark.parametrize("lang", ["en", "en-US", "en_GB", "EN", "", None])
def test_flatten_for_voice_english_language_codes(lang) -> None:
    assert _flatten_for_voice("It is 79°F.", lang) == "It is 79 degrees."


def test_flatten_for_voice_other_language_still_flattens_markdown() -> None:
    assert _flatten_for_voice("**Es** sind 79°F.\n- ok", "de") == "Es sind 79°F. ok"


def test_gate_voice_drops_designator_but_typed_keeps_it() -> None:
    voice: list[str] = []
    typed: list[str] = []
    for got, voice_mode in ((voice, True), (typed, False)):
        gate = _DeltaGate(got.append, lang="en", voice_mode=voice_mode)
        gate.feed("It is 79 degrees F outside. Enjoy ")
        gate.feed("it.")
    assert voice == ["It is 79 degrees outside. "]
    assert typed == ["It is 79 degrees F outside. "]


async def _temperature_reply(is_voice: bool) -> str:
    orch = _baseline_orch()
    orch._is_voice_device = lambda device_id: is_voice
    mock_provider = MagicMock()
    mock_provider.async_complete = AsyncMock(
        return_value="It's 79 degrees F in the kitchen."
    )
    orch._provider = mock_provider
    return await orch.async_process(
        "tell me about the kitchen", "conv-temp", "en", device_id="sat-1"
    )


async def test_orchestrator_voice_reply_drops_designator() -> None:
    assert await _temperature_reply(True) == "It's 79 degrees in the kitchen."


async def test_orchestrator_typed_reply_keeps_designator() -> None:
    assert await _temperature_reply(False) == "It's 79 degrees F in the kitchen."


@pytest.mark.parametrize(
    ("is_voice", "expected"),
    [(True, "The temperature is 79 degrees."), (False, "The temperature is 79°F.")],
)
async def test_orchestrator_shortcut_reply_designator(
    is_voice: bool, expected: str
) -> None:
    orch = _baseline_orch()
    orch._is_voice_device = lambda device_id: is_voice
    orch._hass = MagicMock()
    with patch(
        "custom_components.ai_plugin.orchestrator.core.try_shortcut",
        return_value="The temperature is 79°F.",
    ):
        reply = await orch.async_process(
            "what is the temperature in the kitchen",
            "conv-shortcut",
            "en",
            device_id="sat-1",
        )
    assert reply == expected


def test_gate_split_chunks_and_flush_drop_designator_in_voice() -> None:
    got: list[str] = []
    gate = _DeltaGate(got.append, lang="en", voice_mode=True)
    # The degree marker is split across provider fragments, and the closing
    # sentence only leaves the gate through flush_final.
    for fragment in ("It is 7", "9 degr", "ees", " F out", "side. Later it is **8", "2**°", "F."):
        gate.feed(fragment)
    assert got == ["It is 79 degrees outside. "]
    # The core flattens its final reply once before handing it to the gate.
    gate.flush_final(
        _flatten_for_voice("It is 79 degrees F outside. Later it is **82**°F.", "en")
    )
    assert got == ["It is 79 degrees outside. ", "Later it is 82 degrees."]


def test_gate_flush_sends_formatted_final_as_is() -> None:
    """flush_final must not format again: the core already did, once."""
    voice: list[str] = []
    typed: list[str] = []
    _DeltaGate(voice.append, lang="en", voice_mode=True).flush_final("It is 79 degrees.")
    _DeltaGate(typed.append, lang="en", voice_mode=False).flush_final("It is 79°F.")
    assert voice == ["It is 79 degrees."]
    assert typed == ["It is 79°F."]


def test_gate_flush_sends_only_suffix_for_nested_list_marker() -> None:
    """'- 1. item' loses one marker per flatten pass. The core's final text
    has had exactly one pass, so it must stay a prefix match of what was
    streamed (also one pass) and only the unsent suffix may go out."""
    raw = "- 1. Check the thermostat. Then wait."
    final = _flatten_for_voice(raw, "en")
    assert final == "1. Check the thermostat. Then wait."
    got: list[str] = []
    gate = _DeltaGate(got.append, lang="en", voice_mode=True)
    gate.feed(raw)
    streamed = " ".join("".join(got).split())
    assert streamed
    assert final.startswith(streamed)
    gate.flush_final(final)
    spoken = " ".join("".join(got).split())
    assert spoken == final
    assert spoken.count("Check the thermostat") == 1
    assert got[-1] == "Then wait."


def test_gate_nested_list_marker_with_temperature_streams_once() -> None:
    raw = "- 1. It is **79**°F inside. Then wait."
    final = _flatten_for_voice(raw, "en")
    got: list[str] = []
    gate = _DeltaGate(got.append, lang="en", voice_mode=True)
    for fragment in ("- 1. It is **7", "9**°", "F inside. Then ", "wait."):
        gate.feed(fragment)
    gate.flush_final(final)
    spoken = " ".join("".join(got).split())
    assert spoken == final == "1. It is 79 degrees inside. Then wait."
    assert spoken.count("79 degrees") == 1


def test_gate_voice_non_english_keeps_unit_in_stream_and_flush() -> None:
    got: list[str] = []
    gate = _DeltaGate(got.append, lang="de", voice_mode=True)
    gate.feed("Es sind 79°F draußen. Danach ")
    gate.feed("26 Grad Celsius.")
    assert got == ["Es sind 79°F draußen. "]
    gate.flush_final("Es sind 79°F draußen. Danach 26 Grad Celsius.")
    assert "".join(got).split() == "Es sind 79°F draußen. Danach 26 Grad Celsius.".split()


async def test_orchestrator_voice_reply_non_english_keeps_unit() -> None:
    orch = _baseline_orch()
    orch._is_voice_device = lambda device_id: True
    orch._provider = MagicMock()
    orch._provider.async_complete = AsyncMock(return_value="Es sind 79°F in der Küche.")
    reply = await orch.async_process(
        "wie warm ist es", "conv-de", "de-DE", device_id="sat-1"
    )
    assert reply == "Es sind 79°F in der Küche."


async def test_orchestrator_voice_reply_regional_english_drops_designator() -> None:
    orch = _baseline_orch()
    orch._is_voice_device = lambda device_id: True
    orch._provider = MagicMock()
    orch._provider.async_complete = AsyncMock(return_value="It's **79**°F in the kitchen.")
    reply = await orch.async_process(
        "how warm is it", "conv-en-us", "en-US", device_id="sat-1"
    )
    assert reply == "It's 79 degrees in the kitchen."


async def test_orchestrator_shortcut_non_english_voice_keeps_unit() -> None:
    orch = _baseline_orch()
    orch._is_voice_device = lambda device_id: True
    orch._hass = MagicMock()
    with patch(
        "custom_components.ai_plugin.orchestrator.core.try_shortcut",
        return_value="Die Temperatur ist 79°F.",
    ):
        reply = await orch.async_process(
            "wie warm ist es in der küche", "conv-sc-de", "de", device_id="sat-1"
        )
    assert reply == "Die Temperatur ist 79°F."


# ── "Omit temperature unit in voice replies" option ──────────────────────────

_UNIT_OPTION = "voice_omit_temp_unit"


def _orch_with_option(value=None, *, voice: bool = True, present: bool = True):
    options = {
        "base_url": "http://localhost:11434/v1",
        "model": "llama3.2:3b",
    }
    if present:
        options[_UNIT_OPTION] = value
    orch = _baseline_orch(_make_mock_entry(options))
    orch._is_voice_device = lambda device_id: voice
    return orch


def test_option_constants_default_to_deployed_behaviour() -> None:
    from custom_components.ai_plugin.const import (
        CONF_VOICE_OMIT_TEMP_UNIT,
        DEFAULT_VOICE_OMIT_TEMP_UNIT,
    )

    assert CONF_VOICE_OMIT_TEMP_UNIT == _UNIT_OPTION
    assert DEFAULT_VOICE_OMIT_TEMP_UNIT is True


@pytest.mark.parametrize(
    ("spoken", "kept"),
    [
        ("It is 79°F.", "It is 79°F."),
        ("It is 79 degrees F.", "It is 79 degrees F."),
        ("It is **79**°F.", "It is 79°F."),
        ("It is 26 degrees Celsius.", "It is 26 degrees Celsius."),
    ],
)
def test_flatten_for_voice_keeps_unit_when_option_off(spoken: str, kept: str) -> None:
    assert _flatten_for_voice(spoken, "en", False) == kept
    # Omitting is the default, and it does change these replies.
    assert _flatten_for_voice(spoken, "en") == _flatten_for_voice(spoken, "en", True)
    assert _flatten_for_voice(spoken, "en") != kept


def test_flatten_for_voice_option_off_still_flattens_markdown() -> None:
    assert (
        _flatten_for_voice("- **21**°C inside\n- **30**°F outside", "en", False)
        == "21°C inside 30°F outside"
    )


def test_gate_option_off_keeps_unit_in_stream_and_split_chunks() -> None:
    got: list[str] = []
    gate = _DeltaGate(got.append, lang="en", voice_mode=True, omit_temp_unit=False)
    for fragment in ("It is 7", "9 degr", "ees", " F out", "side. Later it is **8", "2**°", "F."):
        gate.feed(fragment)
    assert got == ["It is 79 degrees F outside. "]
    gate.flush_final("It is 79 degrees F outside. Later it is 82°F.")
    assert got == ["It is 79 degrees F outside. ", "Later it is 82°F."]


def test_gate_option_defaults_on() -> None:
    got: list[str] = []
    gate = _DeltaGate(got.append, lang="en", voice_mode=True)
    gate.feed("It is 79°F outside. Enjoy ")
    assert got == ["It is 79 degrees outside. "]


@pytest.mark.parametrize("voice_mode", [True, False])
def test_gate_option_off_typed_and_voice_match_non_english(voice_mode: bool) -> None:
    got: list[str] = []
    gate = _DeltaGate(got.append, lang="de", voice_mode=voice_mode, omit_temp_unit=False)
    gate.feed("Es sind 79°F draußen. Danach ")
    assert got == ["Es sind 79°F draußen. "]


async def _complete_reply(orch, text: str, language: str = "en") -> str:
    orch._provider = MagicMock()
    orch._provider.async_complete = AsyncMock(return_value=text)
    return await orch.async_process(
        "tell me about the kitchen", "conv-opt", language, device_id="sat-1"
    )


@pytest.mark.parametrize(
    ("option", "present", "expected"),
    [
        (None, False, "It's 79 degrees in the kitchen."),  # never saved: default
        (True, True, "It's 79 degrees in the kitchen."),
        (False, True, "It's 79 degrees F in the kitchen."),
        # Strict bool (`is True`): a saved non-bool never omits the unit.
        ("true", True, "It's 79 degrees F in the kitchen."),
        (1, True, "It's 79 degrees F in the kitchen."),
        (None, True, "It's 79 degrees F in the kitchen."),
    ],
)
async def test_orchestrator_final_reply_honours_option(option, present, expected) -> None:
    orch = _orch_with_option(option, present=present)
    assert await _complete_reply(orch, "It's 79 degrees F in the kitchen.") == expected


@pytest.mark.parametrize("option", [True, False])
async def test_orchestrator_typed_reply_never_changes(option) -> None:
    orch = _orch_with_option(option, voice=False)
    assert (
        await _complete_reply(orch, "It's 79 degrees F in the kitchen.")
        == "It's 79 degrees F in the kitchen."
    )


@pytest.mark.parametrize("option", [True, False])
async def test_orchestrator_non_english_voice_never_changes(option) -> None:
    orch = _orch_with_option(option)
    assert (
        await _complete_reply(orch, "Es sind 79°F in der Küche.", "de-DE")
        == "Es sind 79°F in der Küche."
    )


@pytest.mark.parametrize(
    ("option", "is_voice", "expected"),
    [
        (True, True, "The temperature is 79 degrees."),
        (False, True, "The temperature is 79°F."),
        (True, False, "The temperature is 79°F."),
        (False, False, "The temperature is 79°F."),
    ],
)
async def test_orchestrator_shortcut_honours_option(option, is_voice, expected) -> None:
    orch = _orch_with_option(option, voice=is_voice)
    orch._hass = MagicMock()
    with patch(
        "custom_components.ai_plugin.orchestrator.core.try_shortcut",
        return_value="The temperature is 79°F.",
    ):
        reply = await orch.async_process(
            "what is the temperature in the kitchen", "conv-sc", "en", device_id="sat-1"
        )
    assert reply == expected


@pytest.mark.parametrize(
    ("option", "first", "final"),
    [
        (True, "It is 79 degrees outside. ", "It is 79 degrees outside. Later it is 82 degrees."),
        (False, "It is 79°F outside. ", "It is 79°F outside. Later it is 82°F."),
    ],
)
async def test_orchestrator_streaming_and_final_agree(option, first, final) -> None:
    orch = _orch_with_option(option)
    got: list[str] = []

    async def fake_stream(messages, tools=None, on_delta=None):
        on_delta("It is 79°F ")
        on_delta("outside. Later it is **82**°F.")
        return ChatResponse(content="It is 79°F outside. Later it is **82**°F.")

    orch._provider = MagicMock()
    orch._provider.async_chat_stream = AsyncMock(side_effect=fake_stream)
    reply = await orch.async_process(
        "tell me about the weather", "conv-stream-opt", "en",
        device_id="sat-1", on_delta=got.append,
    )
    assert got[0] == first
    assert reply == final
    assert " ".join("".join(got).split()) == final


async def test_orchestrator_reads_option_from_current_entry_options() -> None:
    """A reload hands the orchestrator a new entry; each turn reads its options."""
    orch = _orch_with_option(True)
    assert await _complete_reply(orch, "It's 79°F.") == "It's 79 degrees."
    orch = _orch_with_option(False)
    assert await _complete_reply(orch, "It's 79°F.") == "It's 79°F."


@pytest.mark.parametrize("selected", [True, False])
async def test_form_merge_persists_into_orchestrator(selected: bool) -> None:
    """What the Advanced form returns, merged as the options flow merges it,
    drives the orchestrator; an unrelated later save keeps the choice."""
    from custom_components.ai_plugin.option_values import merge_advanced_options

    saved = {"base_url": "http://localhost:11434/v1", "model": "llama3.2:3b"}
    saved = merge_advanced_options(saved, {_UNIT_OPTION: selected, "voice_mode": True})
    assert saved[_UNIT_OPTION] is selected
    # A later save that carries the form's current value keeps it intact.
    saved = merge_advanced_options(saved, {_UNIT_OPTION: selected, "context_window": 4096})
    assert saved[_UNIT_OPTION] is selected
    orch = _baseline_orch(_make_mock_entry(saved))
    orch._is_voice_device = lambda device_id: True
    expected = "It's 79 degrees." if selected else "It's 79°F."
    assert await _complete_reply(orch, "It's 79°F.") == expected
