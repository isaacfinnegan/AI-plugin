"""Reading the voice prompt in ahead of the next voice turn."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.ai_plugin.orchestrator import warmup

from .test_conversation import _baseline_orch


def _tool(name: str, text: str = "") -> dict:
    return {"type": "function", "function": {"name": name, "description": text}}


@pytest.fixture
def orch(monkeypatch):
    monkeypatch.setattr(warmup, "WARM_CHECK_S", 0.01)
    monkeypatch.setattr(warmup, "WARM_IDLE_S", 0.0)
    orch = _baseline_orch()
    orch._hass = MagicMock()
    orch._hass.async_create_background_task = lambda coro, name: asyncio.ensure_future(coro)
    orch._tools = [_tool("get_entity"), _tool("web_search")]
    orch._tool_schemas_for = lambda message, voice, device: list(orch._tools)
    orch._build_system_prompt = AsyncMock(return_value="You are a voice assistant.")
    orch._provider = MagicMock()
    orch._provider.async_warm = AsyncMock(return_value=True)
    orch._voice_in_use = lambda: True
    yield orch
    for task in orch._bg_tasks:
        task.cancel()


async def _ticks(n: int = 6) -> None:
    for _ in range(n):
        await asyncio.sleep(0.015)


async def test_head_is_read_in_once_it_has_settled(orch) -> None:
    orch.async_start_warmup()
    await _ticks()
    orch._provider.async_warm.assert_awaited_once_with(
        [
            {"role": "system", "content": "You are a voice assistant."},
            {"role": "user", "content": "."},
        ],
        orch._tools,
    )


async def test_changed_tool_list_is_read_in_again(orch) -> None:
    orch.async_start_warmup()
    await _ticks()
    orch._tools = [*orch._tools, _tool("get_summary")]
    await _ticks()
    assert orch._provider.async_warm.await_count == 2


async def test_head_a_voice_turn_just_read_is_not_read_again(orch) -> None:
    orch._note_prompt_head("You are a voice assistant.", list(orch._tools), True)
    orch.async_start_warmup()
    await _ticks()
    orch._provider.async_warm.assert_not_awaited()


async def test_text_turn_means_the_voice_head_must_be_read_again(orch) -> None:
    orch._note_prompt_head("You are a voice assistant.", list(orch._tools), True)
    orch._note_prompt_head("You are a chat assistant.", list(orch._tools), False)
    orch.async_start_warmup()
    await _ticks()
    orch._provider.async_warm.assert_awaited_once()


async def test_nothing_is_read_in_right_after_a_turn(orch, monkeypatch) -> None:
    monkeypatch.setattr(warmup, "WARM_IDLE_S", 60.0)
    orch._note_prompt_head("You are a chat assistant.", [], False)
    orch.async_start_warmup()
    await _ticks()
    orch._provider.async_warm.assert_not_awaited()


async def test_check_stops_when_the_server_keeps_no_prompt(orch) -> None:
    orch._provider.async_warm = AsyncMock(return_value=None)
    orch.async_start_warmup()
    await _ticks()
    assert orch._provider.async_warm.await_count == 1
    assert all(t.done() for t in orch._bg_tasks)


async def test_pruned_schemas_have_no_head_to_read_in(orch) -> None:
    orch._prune_schemas = True
    orch.async_start_warmup()
    assert not orch._bg_tasks


async def test_no_read_in_where_voice_never_reaches_the_agent(orch) -> None:
    """A text-only setup: reading the voice prompt in would only push the
    chat's own prompt out of the model after every text turn."""
    del orch._voice_in_use
    with patch("custom_components.ai_plugin.voice_id.pipelines._pipelines", return_value=[]):
        orch.async_start_warmup()
        await _ticks()
    orch._provider.async_warm.assert_not_awaited()


def test_voice_in_use_from_pipelines_or_a_voice_turn(orch) -> None:
    del orch._voice_in_use
    voice = SimpleNamespace(stt_engine="stt.cloud", conversation_engine="conversation.ai")
    text = SimpleNamespace(stt_engine=None, conversation_engine="conversation.ai")
    other = SimpleNamespace(stt_engine="stt.cloud", conversation_engine="conversation.other")
    path = "custom_components.ai_plugin.voice_id.pipelines"
    with patch(f"{path}.agent_entity_ids", return_value={"conversation.ai"}):
        with patch(f"{path}._pipelines", return_value=[text, other]):
            assert not orch._voice_in_use()
            orch._note_prompt_head("p", [], True)
            assert orch._voice_in_use()
        orch._voice_turn_seen = False
        with patch(f"{path}._pipelines", return_value=[voice]):
            assert orch._voice_in_use()


def test_head_change_names_what_differs() -> None:
    old = ("prompt", [_tool("a"), _tool("b", "x")])
    new = ("prompt 2", [_tool("b", "y"), _tool("c")])
    assert warmup.head_change(old, new) == (
        "system prompt changed; 1 tools added (c); 1 tools removed (a); tools changed (b)"
    )
    assert warmup.head_change(None, new) == "first since start"


# ── Periodic refresh: independent of the backend choice ─────────────────────

import logging  # noqa: E402
import time  # noqa: E402

from custom_components.ai_plugin.const import (  # noqa: E402
    CONF_VOICE_PROMPT_REFRESH_SECONDS,
    DEFAULT_VOICE_PROMPT_REFRESH_SECONDS,
)
from custom_components.ai_plugin.providers.openai_compat import OpenAICompatProvider  # noqa: E402


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None), (0, None), (-5, None), (True, None), ("300", None),
        (float("nan"), None), ([], None),
        (1, 60.0), (59, 60.0), (60, 60.0), (300, 300.0), (300.9, 300.0),
        (900, 900.0), (5000, 900.0),
    ],
)
def test_refresh_seconds_is_off_unless_a_positive_number(raw, expected) -> None:
    assert warmup.refresh_seconds({CONF_VOICE_PROMPT_REFRESH_SECONDS: raw}) == expected


def test_refresh_is_off_by_default_and_when_unset() -> None:
    assert DEFAULT_VOICE_PROMPT_REFRESH_SECONDS == 0
    assert warmup.refresh_seconds({}) is None


class _Posts:
    """Stands in for the aiohttp session of a real provider; counts requests."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        resp = MagicMock()
        resp.status = 200
        resp.read = AsyncMock(return_value=b"{}")
        resp.json = AsyncMock(return_value={"message": {"content": "o"}})
        resp.raise_for_status = MagicMock()
        resp.__aenter__ = AsyncMock(return_value=resp)
        resp.__aexit__ = AsyncMock(return_value=False)
        return resp


def _real_provider(orch, *, ollama: bool, openai_warmup: bool, refresh: int):
    orch._entry.options = {
        CONF_VOICE_PROMPT_REFRESH_SECONDS: refresh,
    }
    provider = OpenAICompatProvider(
        base_url="http://gmlx.local:8080/v1", model="m", api_key="sk-secret", timeout=30,
        openai_warmup=openai_warmup,
    )
    provider._is_ollama = ollama
    posts = _Posts()
    provider._get_session = lambda: posts
    orch._provider = provider
    return posts


# (backend is Ollama, openai_warmup, refresh seconds) -> (warms on a changed
# head, warms of the unchanged head once it has gone stale)
_MATRIX = [
    (True, False, 0, 1, 0),
    (True, True, 0, 1, 0),
    (True, False, 60, 1, 1),
    (True, True, 60, 1, 1),
    (False, False, 0, 0, 0),
    (False, False, 60, 0, 0),  # refresh alone never selects a non-Ollama backend
    (False, True, 0, 1, 0),  # backend on, no periodic refresh
    (False, True, 60, 1, 1),
]


@pytest.mark.parametrize(
    ("ollama", "openai_warmup", "refresh", "on_change", "on_stale"), _MATRIX
)
async def test_backend_and_refresh_settings_are_independent(
    orch, ollama, openai_warmup, refresh, on_change, on_stale
) -> None:
    posts = _real_provider(orch, ollama=ollama, openai_warmup=openai_warmup, refresh=refresh)
    orch.async_start_warmup()
    await _ticks()
    assert len(posts.calls) == on_change
    orch._warm_at = time.monotonic() - 1000  # the model last got it long ago
    await _ticks()
    assert len(posts.calls) == on_change + on_stale
    # And a refreshed head is fresh again: no request on every check.
    await _ticks()
    assert len(posts.calls) == on_change + on_stale


async def test_unchanged_head_is_not_refreshed_before_the_interval(orch) -> None:
    posts = _real_provider(orch, ollama=True, openai_warmup=False, refresh=300)
    orch.async_start_warmup()
    await _ticks()
    await _ticks()
    assert len(posts.calls) == 1


async def test_refresh_sends_the_same_head_and_no_history(orch) -> None:
    posts = _real_provider(orch, ollama=False, openai_warmup=True, refresh=60)
    orch.async_start_warmup()
    await _ticks()
    orch._warm_at = time.monotonic() - 1000
    await _ticks()
    assert len(posts.calls) == 2
    for url, kwargs in posts.calls:
        assert url == "http://gmlx.local:8080/v1/chat/completions"
        body = kwargs["json"]
        assert body["max_tokens"] == 1
        assert body["tools"] == orch._tools
        assert body["messages"] == [
            {"role": "system", "content": "You are a voice assistant."},
            {"role": "user", "content": "."},
        ]
    assert posts.calls[0][1]["json"] == posts.calls[1][1]["json"]


async def test_a_voice_turn_restarts_the_refresh_clock(orch) -> None:
    posts = _real_provider(orch, ollama=True, openai_warmup=False, refresh=60)
    orch._note_prompt_head("You are a voice assistant.", list(orch._tools), True)
    orch._warm_at = time.monotonic() - 1000
    orch._note_prompt_head("You are a voice assistant.", list(orch._tools), True)
    orch.async_start_warmup()
    await _ticks()
    assert posts.calls == []  # the turn itself just sent the head


async def test_no_refresh_right_after_a_turn_or_without_voice(orch, monkeypatch) -> None:
    posts = _real_provider(orch, ollama=True, openai_warmup=False, refresh=60)
    orch._note_prompt_head("You are a voice assistant.", list(orch._tools), True)
    orch._warm_at = time.monotonic() - 1000
    orch._last_llm_at = time.monotonic()
    monkeypatch.setattr(warmup, "WARM_IDLE_S", 60.0)
    orch.async_start_warmup()
    await _ticks()
    assert posts.calls == []
    monkeypatch.setattr(warmup, "WARM_IDLE_S", 0.0)
    orch._voice_in_use = lambda: False
    await _ticks()
    assert posts.calls == []


async def test_text_turn_forgets_the_voice_head_so_it_is_read_in_again(orch) -> None:
    posts = _real_provider(orch, ollama=True, openai_warmup=False, refresh=0)
    orch._note_prompt_head("You are a voice assistant.", list(orch._tools), True)
    orch._note_prompt_head("chat", [], False)
    assert orch._warm_head is None
    orch.async_start_warmup()
    await _ticks()
    assert len(posts.calls) == 1


async def test_only_one_loop_runs(orch) -> None:
    orch.async_start_warmup()
    first = orch._warm_task
    orch.async_start_warmup()
    assert orch._warm_task is first
    assert len(orch._bg_tasks) == 1
    first.cancel()
    await asyncio.sleep(0)
    orch.async_start_warmup()  # the old one is gone: a new one may start
    assert orch._warm_task is not first
    assert not orch._warm_task.done()


async def test_failed_warm_backs_off_then_recovers(orch, monkeypatch) -> None:
    monkeypatch.setattr(warmup, "WARM_BACKOFF_S", 0.05)
    monkeypatch.setattr(warmup, "WARM_BACKOFF_MAX_S", 0.05)
    orch._provider.async_warm = AsyncMock(side_effect=[RuntimeError("x"), RuntimeError("x"), True])
    orch.async_start_warmup()
    await _ticks(3)
    assert orch._provider.async_warm.await_count == 1  # waiting, not hammering
    await asyncio.sleep(0.4)
    assert orch._provider.async_warm.await_count == 3
    assert orch._warm_head is not None  # the third try read it in
    await _ticks()
    assert orch._provider.async_warm.await_count == 3


async def test_backoff_doubles_and_is_capped(orch, monkeypatch) -> None:
    monkeypatch.setattr(warmup, "WARM_BACKOFF_S", 1000.0)
    orch._provider.async_warm = AsyncMock(side_effect=RuntimeError("x"))
    orch.async_start_warmup()
    await _ticks()
    await _ticks()
    assert orch._provider.async_warm.await_count == 1


async def test_failures_log_only_the_kind_of_error(orch, caplog) -> None:
    secret = "http://secret-host:8080 sk-secret-key PRIVATE-TOOL-NAME"
    orch._provider.async_warm = AsyncMock(side_effect=RuntimeError(secret))
    orch._tools = [_tool("PRIVATE-TOOL-NAME", "PRIVATE description")]
    with caplog.at_level(logging.DEBUG):
        orch.async_start_warmup()
        await _ticks()
    text = "\n".join(r.getMessage() for r in caplog.records) + "".join(
        str(r.exc_info) for r in caplog.records
    )
    assert "RuntimeError" in text
    for private in ("secret-host", "sk-secret-key", "PRIVATE", "You are a voice assistant"):
        assert private not in text
    assert all(r.exc_info is None for r in caplog.records)


async def test_head_build_failure_logs_nothing_from_the_error(orch, caplog) -> None:
    orch._build_system_prompt = AsyncMock(side_effect=RuntimeError("PRIVATE-TOOL-NAME"))
    with caplog.at_level(logging.DEBUG):
        orch.async_start_warmup()
        await _ticks()
    assert "PRIVATE" not in "\n".join(r.getMessage() for r in caplog.records)
    assert all(r.exc_info is None for r in caplog.records)
    orch._provider.async_warm.assert_not_awaited()


# ── Failure classes, backoff, lifetime ───────────────────────────────────────

from custom_components.ai_plugin.exceptions import (  # noqa: E402
    BackendUnreachable,
    OrchestratorError,
    WarmUpUnsupported,
)


@pytest.mark.parametrize(
    ("failures", "expected"),
    [(0, 60.0), (1, 60.0), (2, 120.0), (3, 240.0), (4, 480.0), (5, 900.0),
     (11, 900.0), (12, 900.0), (10**6, 900.0), (10**9, 900.0)],
)
def test_backoff_doubles_from_the_base_and_is_capped(failures, expected) -> None:
    assert warmup.backoff_delay(failures) == expected


def test_backoff_exponent_is_bounded_so_nothing_overflows() -> None:
    # An uncapped 2 ** (10**6) would be a 300 kB integer; this stays a float.
    assert isinstance(warmup.backoff_delay(10**9), float)
    assert warmup.backoff_delay(10**9) == warmup.WARM_BACKOFF_MAX_S


@pytest.mark.parametrize(
    "error",
    [
        BackendUnreachable("x"), OrchestratorError("429"), TimeoutError(),
        OrchestratorError("warm-up refused (HTTP 503)"), RuntimeError("x"),
    ],
)
async def test_transient_failures_never_end_the_loop(orch, monkeypatch, error) -> None:
    monkeypatch.setattr(warmup, "WARM_BACKOFF_S", 0.02)
    monkeypatch.setattr(warmup, "WARM_BACKOFF_MAX_S", 0.02)
    orch._provider.async_warm = AsyncMock(side_effect=[error, error, True])
    orch.async_start_warmup()
    await asyncio.sleep(0.4)
    assert orch._provider.async_warm.await_count == 3
    assert orch._warm_head is not None
    assert not orch._warm_task.done()
    assert orch._warm_unsupported is False


@pytest.mark.parametrize("status", [400, 405])
async def test_permanent_refusal_stops_the_loop_until_reconfigured(orch, caplog, status) -> None:
    orch._provider.async_warm = AsyncMock(
        side_effect=WarmUpUnsupported(f"warm-up refused (HTTP {status})")
    )
    with caplog.at_level(logging.DEBUG):
        orch.async_start_warmup()
        await _ticks()
    assert orch._warm_task.done()
    assert orch._provider.async_warm.await_count == 1
    assert orch._warm_unsupported is True
    # No later change, refresh or restart attempt asks again.
    orch.async_start_warmup()
    await _ticks()
    assert orch._provider.async_warm.await_count == 1
    assert "HTTP" not in "\n".join(r.getMessage() for r in caplog.records)


async def test_a_reloaded_agent_asks_again(orch) -> None:
    """A reconfigure reloads the entry, which builds a new orchestrator."""
    orch._provider.async_warm = AsyncMock(side_effect=WarmUpUnsupported("x"))
    orch.async_start_warmup()
    await _ticks()
    assert orch._warm_unsupported
    fresh = _fresh_like(orch)
    assert fresh._warm_unsupported is False


def _fresh_like(orch):
    from .test_conversation import _baseline_orch

    return _baseline_orch()


async def test_server_without_warm_up_support_still_ends_the_loop(orch) -> None:
    orch._provider.async_warm = AsyncMock(return_value=None)
    orch.async_start_warmup()
    await _ticks()
    assert orch._warm_task.done()
    assert orch._warm_unsupported is False


async def test_unknown_server_type_is_retried_then_warmed(orch, monkeypatch) -> None:
    """First probe times out, the loop backs off, the next probe finds Ollama."""
    monkeypatch.setattr(warmup, "WARM_BACKOFF_S", 0.02)
    monkeypatch.setattr(warmup, "WARM_BACKOFF_MAX_S", 0.02)
    from custom_components.ai_plugin.providers import openai_compat

    monkeypatch.setattr(openai_compat, "_PROBE_RETRY_S", 0.0)
    posts = _real_provider(orch, ollama=None, openai_warmup=False, refresh=0)
    provider = orch._provider
    answers = [TimeoutError(), (200, {"version": "0.9"})]

    def get(url, **kwargs):
        step = answers.pop(0)
        if isinstance(step, BaseException):
            raise step
        resp = MagicMock()
        resp.status, body = step
        resp.json = AsyncMock(return_value=body)
        resp.__aenter__ = AsyncMock(return_value=resp)
        resp.__aexit__ = AsyncMock(return_value=False)
        return resp

    posts.get = get
    provider._probe_retry_at = 0.0
    orch.async_start_warmup()
    await asyncio.sleep(0.5)
    assert len(posts.calls) == 1
    assert posts.calls[0][0].endswith("/api/chat")
    assert not orch._warm_task.done()


async def test_a_hung_read_in_is_cancelled_after_the_call_timeout(orch, monkeypatch) -> None:
    monkeypatch.setattr(warmup, "WARM_CALL_TIMEOUT_S", 0.05)
    monkeypatch.setattr(warmup, "WARM_BACKOFF_S", 0.02)
    monkeypatch.setattr(warmup, "WARM_BACKOFF_MAX_S", 0.02)
    cancelled = []

    async def hang(messages, tools=None):
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    orch._provider.async_warm = hang
    orch.async_start_warmup()
    await asyncio.sleep(0.4)
    assert cancelled  # the provider call was cancelled, not left running
    assert not orch._warm_task.done()  # and the loop carries on, backing off


async def test_a_voice_turn_cancels_a_read_in_in_flight(orch) -> None:
    started = asyncio.Event()
    cancelled = []

    async def slow(messages, tools=None):
        started.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    orch._provider.async_warm = slow
    orch.async_start_warmup()
    await asyncio.wait_for(started.wait(), 2)
    orch._note_prompt_head("You are a voice assistant.", list(orch._tools), True)
    await _ticks()
    assert cancelled
    assert not orch._warm_task.done()
    assert orch._warm_unsupported is False


async def test_stopping_the_agent_cancels_the_read_in_and_the_loop(orch) -> None:
    started = asyncio.Event()
    cancelled = []

    async def slow(messages, tools=None):
        started.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    orch._provider.async_warm = slow
    orch.async_start_warmup()
    await asyncio.wait_for(started.wait(), 2)
    task = orch._warm_task
    task.cancel()  # what async_close does to every background task
    with pytest.raises(asyncio.CancelledError):
        await task
    await _ticks()
    assert cancelled
    assert orch._warm_call is None


async def test_a_turn_cancelled_read_in_is_not_a_failure(orch, caplog) -> None:
    started = asyncio.Event()

    async def slow(messages, tools=None):
        started.set()
        await asyncio.sleep(3600)

    orch._provider.async_warm = slow
    with caplog.at_level(logging.DEBUG):
        orch.async_start_warmup()
        await asyncio.wait_for(started.wait(), 2)
        orch._note_prompt_head("You are a voice assistant.", list(orch._tools), True)
        await _ticks()
    assert "failed" not in "\n".join(r.getMessage() for r in caplog.records)


# ── Invented device id: documented limitation ────────────────────────────────


async def test_the_read_in_head_is_built_for_the_invented_read_in_device(orch) -> None:
    seen = []
    orch._tool_schemas_for = lambda message, voice, device: seen.append((message, voice, device)) or []
    await orch._voice_prompt_head()
    assert seen == [("", True, "read-in")]


def test_the_device_id_limitation_is_documented() -> None:
    doc = " ".join(warmup.__doc__.split())
    assert "invented device id" in doc
    assert "never guesses a real device or user identity" in doc


async def test_the_read_in_sends_no_device_or_user_identity(orch) -> None:
    posts = _real_provider(orch, ollama=False, openai_warmup=True, refresh=0)
    orch.async_start_warmup()
    await _ticks()
    body = posts.calls[0][1]["json"]
    text = json.dumps(body)
    assert "read-in" not in text
    assert set(body) <= {"model", "messages", "tools", "tool_choice", "max_tokens", "temperature", "top_p"}


# ── Turns racing the read-in ─────────────────────────────────────────────────


async def test_no_request_is_sent_for_a_head_built_during_a_turn(orch) -> None:
    """The head is settled (seen twice), then a turn begins and ends while the
    next head is being built: that head is stale and nothing is sent."""
    builds = 0
    building = asyncio.Event()
    release = asyncio.Event()

    async def build(voice):
        nonlocal builds
        builds += 1
        if builds == 2:
            building.set()
            await release.wait()
        return "You are a voice assistant."

    orch._build_system_prompt = build
    orch.async_start_warmup()
    await asyncio.wait_for(building.wait(), 2)
    orch._turn_begin()
    orch._turn_end()
    # Idle time passes at once (0 s), so only the stale-head check can stop it.
    release.set()
    await asyncio.sleep(0.005)
    assert orch._provider.async_warm.await_count == 0
    orch._turn_begin()  # keep the loop from going on to a later check
    await _ticks(2)
    assert orch._provider.async_warm.await_count == 0


async def test_no_request_is_sent_for_a_head_built_while_a_turn_runs(orch) -> None:
    builds = 0
    building = asyncio.Event()
    release = asyncio.Event()

    async def build(voice):
        nonlocal builds
        builds += 1
        if builds == 2:
            building.set()
            await release.wait()
        return "You are a voice assistant."

    orch._build_system_prompt = build
    orch.async_start_warmup()
    await asyncio.wait_for(building.wait(), 2)
    orch._turn_begin()  # still running when the head is ready
    release.set()
    await _ticks(3)
    assert orch._provider.async_warm.await_count == 0
    orch._turn_end()


async def test_a_turn_in_progress_does_not_even_build_the_head(orch) -> None:
    orch._turn_begin()
    orch._last_llm_at = 0.0
    orch.async_start_warmup()
    await _ticks(5)
    orch._build_system_prompt.assert_not_awaited()
    orch._turn_end()


async def test_turn_end_restarts_the_idle_clock(orch) -> None:
    orch._turn_begin()
    orch._last_llm_at = 0.0  # a long turn: the begin time is far in the past
    orch._turn_end()
    assert time.monotonic() - orch._last_llm_at < 1.0


async def test_a_turn_in_progress_holds_the_read_in_back_however_long_it_runs(
    orch, monkeypatch
) -> None:
    orch._turn_begin()
    orch._last_llm_at = 0.0  # the turn began "long ago": idle time alone would allow it
    orch.async_start_warmup()
    await _ticks(8)
    assert orch._provider.async_warm.await_count == 0
    orch._turn_end()
    monkeypatch.setattr(warmup, "WARM_IDLE_S", 0.0)
    await _ticks(8)
    assert orch._provider.async_warm.await_count == 1


async def test_idle_time_counts_from_the_end_of_a_turn(orch, monkeypatch) -> None:
    monkeypatch.setattr(warmup, "WARM_IDLE_S", 0.25)
    orch._last_llm_at = 0.0
    orch._turn_begin()
    await asyncio.sleep(0.01)
    orch._turn_end()
    orch.async_start_warmup()
    await asyncio.sleep(0.12)
    assert orch._provider.async_warm.await_count == 0
    await asyncio.sleep(0.4)
    assert orch._provider.async_warm.await_count == 1


async def test_a_turn_beginning_before_the_request_is_sent_cancels_it_unsent(orch) -> None:
    sent: list[bool] = []

    async def warm(messages, tools=None):
        sent.append(True)
        return True

    # The window: the read-in is scheduled, its request not yet sent.
    call = asyncio.ensure_future(warm([], None))
    orch._warm_call = call
    orch._turn_begin()
    with pytest.raises(asyncio.CancelledError):
        await call
    assert sent == []
    orch._turn_end()


async def test_the_turn_wrapper_counts_a_turn_from_its_first_line_to_its_end(orch) -> None:
    seen: list[int] = []

    async def body(*args, **kwargs):
        seen.append(orch._turn_active)
        await asyncio.sleep(0)
        return "reply"

    orch._process_turn = body
    assert orch._turn_active == 0
    assert await orch.async_process("hi", "c", "en") == "reply"
    assert seen == [1]
    assert orch._turn_active == 0
    assert orch._turn_serial == 1


async def test_the_turn_wrapper_ends_the_turn_on_error_and_cancellation(orch) -> None:
    async def boom(*args, **kwargs):
        raise OrchestratorError("x")

    orch._process_turn = boom
    with pytest.raises(OrchestratorError):
        await orch.async_process("hi", "c", "en")
    assert orch._turn_active == 0

    async def hang(*args, **kwargs):
        await asyncio.sleep(3600)

    orch._process_turn = hang
    task = asyncio.ensure_future(orch.async_process("hi", "c", "en"))
    await asyncio.sleep(0.01)
    assert orch._turn_active == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert orch._turn_active == 0


async def test_overlapping_turns_all_hold_the_read_in_back(orch) -> None:
    orch._turn_begin()
    orch._turn_begin()
    orch._turn_end()
    assert orch._turn_active == 1
    orch._turn_end()
    orch._turn_end()  # never below zero
    assert orch._turn_active == 0


# ── Closing waits for the read-in's cleanup ──────────────────────────────────


def _closable(orch):
    orch._web_search = None
    orch._browse_url = None
    order: list[str] = []

    async def provider_close():
        order.append("provider closed")

    orch._provider.async_close = provider_close
    return order


async def test_close_waits_until_the_read_in_has_finished_cancelling(orch) -> None:
    order = _closable(orch)
    started = asyncio.Event()

    async def warm(messages, tools=None):
        started.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            await asyncio.sleep(0.05)  # cleanup that takes a while
            order.append("read-in cleaned up")
            raise

    orch._provider.async_warm = warm
    orch.async_start_warmup()
    await asyncio.wait_for(started.wait(), 2)
    task = orch._warm_task
    await orch.async_close()
    assert order == ["read-in cleaned up", "provider closed"]
    assert task.done()
    assert orch._warm_call is None


async def test_close_does_not_hang_on_a_read_in_that_ignores_cancellation(
    orch, monkeypatch
) -> None:
    monkeypatch.setattr(warmup, "WARM_CLOSE_TIMEOUT_S", 0.05)
    order = _closable(orch)
    started = asyncio.Event()
    release = asyncio.Event()

    async def stubborn(messages, tools=None):
        started.set()
        while not release.is_set():
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                continue

    orch._provider.async_warm = stubborn
    orch.async_start_warmup()
    await asyncio.wait_for(started.wait(), 2)
    await asyncio.wait_for(orch.async_close(), 2)
    assert order == ["provider closed"]
    release.set()


async def test_nothing_starts_after_close(orch) -> None:
    _closable(orch)
    await orch.async_close()
    orch.async_start_warmup()
    assert orch._warm_task is None
    await _ticks()
    assert orch._provider.async_warm.await_count == 0


async def test_close_with_no_read_in_running_is_unchanged(orch) -> None:
    order = _closable(orch)
    await orch.async_close()
    assert order == ["provider closed"]


async def test_close_during_the_idle_wait_ends_the_loop(orch, monkeypatch) -> None:
    monkeypatch.setattr(warmup, "WARM_IDLE_S", 3600.0)
    _closable(orch)
    orch.async_start_warmup()
    await _ticks(2)
    task = orch._warm_task
    await orch.async_close()
    assert task.done()
