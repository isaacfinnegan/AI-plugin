"""Keep the voice prompt read in by the model between turns.

Every voice turn starts with the same ~10k tokens: the static system
prompt and the tool schemas. Ollama keeps what it last read and only
reads what is new, so a turn normally starts in well under a second. It
has to read everything again (7-8 s on the voice model) whenever that
head changed since the last turn: after a restart, when an MCP server
connects late or reconnects with other tools, or after something else
used the model with a different prompt. Here a background check notices
such a change while nobody is talking and has the model read the new
head in ahead of the next voice turn.

A server can also drop what it read after a while, or when something else
used it, without the head changing. With "Re-send voice prompt every"
(voice_prompt_refresh_seconds, off by default) the same loop sends the
unchanged head again once that long has passed since the model last got it.
Equal heads alone never mean "still loaded". That setting is independent of
which backends are warmed at all (Ollama always; another OpenAI-compatible
server only with openai_warmup): it never selects one.

Failures. A server whose type could not be probed yet, a timeout, a
connection failure, 429 or a 5xx status are retried with a doubling,
capped backoff. A refusal that will not change (HTTP 400 or 405) stops the
loop until the agent is reconfigured, which reloads it. A server that
keeps nothing between requests also stops it.

Limitation: the head is built for the invented device id "read-in", since a
read-in belongs to no satellite. Which tools a turn gets can depend on
whether it has a device id at all (voice enrolment is offered only to a
turn that has one), so a voice turn without a device id (for example a
text-to-speech test call) carries a different head than the one read in
here; its first request then reads the prompt itself. The warm-up never
guesses a real device or user identity.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from ..const import (
    CONF_VOICE_PROMPT_REFRESH_SECONDS,
    DEFAULT_VOICE_PROMPT_REFRESH_SECONDS,
    VOICE_PROMPT_REFRESH_MAX_S,
    VOICE_PROMPT_REFRESH_MIN_S,
)

from ..exceptions import WarmUpUnsupported

_LOGGER = logging.getLogger(__name__)

# How often the head is checked. A change must be seen on two checks in a
# row before it is read in, so MCP servers that are still connecting after
# a restart do not cause one read-in each.
WARM_CHECK_S = 30.0
# No read-in within this long after a turn: a follow-up may still come,
# and it must not queue behind a read-in.
WARM_IDLE_S = 60.0
# After a failed read-in the next try waits this long, doubling per
# failure up to the cap, so an unreachable server is not asked every check.
WARM_BACKOFF_S = 60.0
WARM_BACKOFF_MAX_S = 900.0
# Longest a whole read-in call may take, the type probe and request
# together. It is cancelled after that, whatever the provider is doing.
WARM_CALL_TIMEOUT_S = 45.0
# Longest closing the agent waits for a read-in to finish being cancelled.
WARM_CLOSE_TIMEOUT_S = 5.0
# Backoff doubles at most this many times: the exponent stays small however
# long the server stays down.
_BACKOFF_MAX_DOUBLINGS = 10


def refresh_seconds(options: Any) -> float | None:
    """The configured refresh interval, or None when it is off.

    Anything that is not a positive whole number (missing, 0, negative,
    boolean, text) means off. Too small a value is raised to the minimum and
    too large a one lowered to the maximum.
    """
    raw = options.get(
        CONF_VOICE_PROMPT_REFRESH_SECONDS, DEFAULT_VOICE_PROMPT_REFRESH_SECONDS
    )
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    if raw != raw or raw <= 0:  # NaN, 0, negative
        return None
    return float(
        min(max(int(raw), VOICE_PROMPT_REFRESH_MIN_S), VOICE_PROMPT_REFRESH_MAX_S)
    )


def backoff_delay(failures: int) -> float:
    """Seconds to wait after the given number of failures in a row: doubles
    from WARM_BACKOFF_S up to WARM_BACKOFF_MAX_S. The exponent is capped, so
    no number of failures can build an enormous integer or overflow."""
    doublings = max(0, min(failures - 1, _BACKOFF_MAX_DOUBLINGS))
    return min(WARM_BACKOFF_S * 2**doublings, WARM_BACKOFF_MAX_S)


def _consume(task: asyncio.Future) -> None:
    """Mark a finished read-in's outcome as seen, so nothing is reported as
    never retrieved when the loop moved on (timeout or cancel)."""
    if not task.cancelled():
        task.exception()


def _head_key(system_prompt: str, tools: list[dict]) -> str:
    return json.dumps([system_prompt, tools], sort_keys=True, default=str)


def _tool_name(schema: dict) -> str:
    return str((schema.get("function") or {}).get("name") or "?")


def head_change(old: tuple | None, new: tuple) -> str:
    """Say what differs between two (system prompt, tools) heads."""
    if old is None:
        return "first since start"
    parts = []
    if old[0] != new[0]:
        parts.append("system prompt changed")
    before = {_tool_name(t): json.dumps(t, sort_keys=True, default=str) for t in old[1]}
    after = {_tool_name(t): json.dumps(t, sort_keys=True, default=str) for t in new[1]}
    if added := sorted(after.keys() - before.keys()):
        parts.append(f"{len(added)} tools added ({', '.join(added[:6])})")
    if removed := sorted(before.keys() - after.keys()):
        parts.append(f"{len(removed)} tools removed ({', '.join(removed[:6])})")
    if changed := sorted(n for n in after.keys() & before.keys() if after[n] != before[n]):
        parts.append(f"tools changed ({', '.join(changed[:6])})")
    return "; ".join(parts) or "tool order changed"


class PromptWarmupMixin:
    """Read-in of the voice prompt head. Mixed into Orchestrator."""

    # (key, system prompt, tools) of the head the model last read for a
    # voice turn, or None when that is unknown or another prompt came since.
    _warm_head: tuple | None = None
    _last_llm_at: float = 0.0
    # time.monotonic() when the model was last sent the head in _warm_head.
    _warm_at: float = 0.0
    _voice_turn_seen: bool = False
    _warm_task: Any = None
    # The read-in request in flight, so a real turn can cancel it.
    _warm_call: Any = None
    # Set when the server refused a read-in for good: no loop is started.
    _warm_unsupported: bool = False
    # Set by async_close: no loop is started or goes on after it.
    _warm_closed: bool = False
    # Turns running now, and how many have begun: a turn that began (and
    # maybe ended) while a head was being built makes that head stale.
    _turn_active: int = 0
    _turn_serial: int = 0

    def _turn_begin(self) -> None:
        """A turn starts, before it awaits anything. Synchronous, so no read-in
        can be between its last check and its request without being cancelled
        here: a read-in not yet sent never is, and one in flight is cut off."""
        self._turn_active += 1
        self._turn_serial += 1
        self._last_llm_at = time.monotonic()
        if self._warm_call is not None and not self._warm_call.done():
            self._warm_call.cancel()

    def _turn_end(self) -> None:
        """A turn is over. Idle time counts from here, however long it ran."""
        self._turn_active = max(0, self._turn_active - 1)
        self._last_llm_at = time.monotonic()

    async def _async_stop_warmup(self) -> None:
        """Stop the loop and any read-in in flight, and wait until both have
        really ended (bounded, so closing never hangs on a stuck server)."""
        self._warm_closed = True
        task = self._warm_task
        if task is None or task.done():
            return
        task.cancel()
        await asyncio.wait({task}, timeout=WARM_CLOSE_TIMEOUT_S)

    def async_start_warmup(self) -> None:
        """Start the background check; it stops with async_close. One loop
        per agent: a second call while it runs does nothing."""
        if (
            self._hass is None
            or self._prune_schemas
            or self._warm_unsupported
            or self._warm_closed
        ):
            # Pruned schemas differ per message: there is no stable head.
            return
        if self._warm_task is not None and not self._warm_task.done():
            return
        task = self._hass.async_create_background_task(
            self._keep_voice_prompt_warm(), "ai_plugin voice prompt read-in"
        )
        self._warm_task = task
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    def _note_prompt_head(
        self, system_prompt: str, tools: list[dict], voice_mode: bool
    ) -> None:
        """Record the head a turn is about to send to the model."""
        self._last_llm_at = time.monotonic()
        if self._warm_call is not None and not self._warm_call.done():
            # The turn sends the prompt itself: do not make it share the
            # server with a read-in.
            self._warm_call.cancel()
        if not voice_mode:
            # The model now holds the text prompt, not the voice one.
            self._warm_head = None
            return
        self._voice_turn_seen = True
        self._warm_at = self._last_llm_at
        key = _head_key(system_prompt, tools)
        warm = self._warm_head
        if warm is None or warm[0] != key:
            _LOGGER.debug(
                "AI Plugin: voice prompt not read in yet (%s) — this turn reads it all",
                head_change(warm[1:] if warm else None, (system_prompt, tools)),
            )
        self._warm_head = (key, system_prompt, tools)

    def _voice_in_use(self) -> bool:
        """Whether voice turns can reach this agent: one came since start, or
        an Assist pipeline with speech-to-text uses it. Without either, a
        read-in only pushes the text chat's prompt out of the model."""
        if self._voice_turn_seen:
            return True
        try:
            from ..voice_id.pipelines import _pipelines, agent_entity_ids  # noqa: PLC0415

            agents = agent_entity_ids(self._hass, self._entry)
            return any(
                p.stt_engine and p.conversation_engine in agents
                for p in _pipelines(self._hass)
            )
        except Exception:  # noqa: BLE001 — unknown: keep reading in, as before
            _LOGGER.debug("AI Plugin: pipeline check for the read-in failed", exc_info=True)
            return True

    async def _voice_prompt_head(self) -> tuple[str, list[dict]]:
        system_prompt = await self._build_system_prompt(True)
        # Any device id: satellite turns always carry one.
        return system_prompt, self._tool_schemas_for("", True, "read-in")

    async def _keep_voice_prompt_warm(self) -> None:
        pending: str | None = None
        failures = 0
        retry_at = 0.0
        while True:
            await asyncio.sleep(WARM_CHECK_S)
            now = time.monotonic()
            if (
                self._turn_active
                or now - self._last_llm_at < WARM_IDLE_S
                or now < retry_at
            ):
                continue
            if not self._voice_in_use():
                continue
            serial = self._turn_serial
            try:
                system_prompt, tools = await self._voice_prompt_head()
            except Exception:  # noqa: BLE001
                # Nothing from the failure is logged: it may name tools.
                _LOGGER.debug("AI Plugin: voice prompt head could not be built")
                continue
            if self._turn_active or self._turn_serial != serial:
                continue  # a turn began while the head was being built
            key = _head_key(system_prompt, tools)
            warm = self._warm_head
            refresh = refresh_seconds(self._entry.options)
            unchanged = warm is not None and warm[0] == key
            stale = (
                unchanged
                and refresh is not None
                and time.monotonic() - self._warm_at >= refresh
            )
            if unchanged and not stale:
                pending = None
                continue
            if not unchanged:
                if pending != key:
                    pending = key
                    continue
            # Nothing awaits between the last check above and the task being
            # recorded: a turn can only begin before it (and is seen) or after
            # (and cancels the task before it has sent anything).
            started = time.monotonic()
            call = asyncio.ensure_future(
                self._provider.async_warm(
                    [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": "."},
                    ],
                    tools,
                )
            )
            call.add_done_callback(_consume)
            self._warm_call = call
            try:
                finished, _ = await asyncio.wait({call}, timeout=WARM_CALL_TIMEOUT_S)
            finally:
                # Also when this loop itself is cancelled (shutdown): the
                # request is cancelled and its cleanup finished before the
                # loop ends, so closing can wait for exactly that.
                self._warm_call = None
                if not call.done():
                    call.cancel()
                    await asyncio.wait({call}, timeout=WARM_CLOSE_TIMEOUT_S)
            failure: BaseException | None
            if not finished:
                failure = TimeoutError()
            elif call.cancelled():
                continue  # a turn took over the server: nothing failed
            else:
                failure = call.exception()
            if isinstance(failure, WarmUpUnsupported):
                self._warm_unsupported = True
                _LOGGER.debug(
                    "AI Plugin: the server refused the voice prompt read-in for good; "
                    "stopped until the agent is reconfigured"
                )
                return
            if failure is not None:
                # Only the kind of failure is logged: never its text, which
                # can carry the server address, and never the request.
                failures += 1
                delay = backoff_delay(failures)
                retry_at = time.monotonic() + delay
                _LOGGER.debug(
                    "AI Plugin: voice prompt read-in failed (%s); next try in %.0f s",
                    type(failure).__name__,
                    delay,
                )
                continue
            done = call.result()
            failures = 0
            retry_at = 0.0
            if done is None:
                return  # this server keeps no prompt between requests
            if self._last_llm_at > started or self._turn_serial != serial:
                continue  # a turn ran meanwhile and recorded its own head
            if stale:
                _LOGGER.debug(
                    "AI Plugin: refreshed the voice prompt in %.1f s",
                    time.monotonic() - started,
                )
            else:
                _LOGGER.debug(
                    "AI Plugin: read in the voice prompt ahead of the next turn in %.1f s (%s)",
                    time.monotonic() - started,
                    head_change(warm[1:] if warm else None, (system_prompt, tools)),
                )
            self._warm_head = (key, system_prompt, tools)
            self._warm_at = started
            pending = None
