"""Operator view of recent Assist conversations: a bounded, in-memory store.

This is **not** model memory. Nothing here is ever fed back to the model, and
nothing is persisted: a restart or an entry unload leaves it empty. It exists
so an authorised Home Assistant administrator can see what was asked, what was
delivered (or interrupted) and how long each processing step took.

Design rules (see docs/plans/2026-11-20-gitnexus-plan-assist-conversation-history.md):

* One store per config entry, owned by ``hass.data[DOMAIN][entry_id]``. It is
  used from the event loop only; every operation is synchronous, bounded and
  free of I/O, so it can sit on the response path.
* Turns are grouped by the effective history id (internally a digest; callers
  only ever see opaque group and turn ids).
* A turn is ``active`` and then ends exactly once as ``completed``, ``failed``
  or ``cancelled``. Text released while streaming (``partial``) is kept apart
  from the authoritative ``final`` reply and never concatenated with it.
* Caps are enforced by deterministic eviction (least recently active group,
  oldest turn), even for active turns. A handle looks its turn up on every
  write, so an evicted or cleared turn turns later writes into no-ops and the
  handle never keeps an evicted record alive.
* ``clear`` bumps a generation counter: writers created before it are stale and
  cannot resurrect a cleared transcript.
* Events carry only allow-listed kinds, branch labels, categories, outcomes and
  error codes. Payloads, URLs, headers, raw exceptions, credentials and tool
  arguments or results are never stored.
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import logging
import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from .exceptions import OrchestratorError

_LOGGER = logging.getLogger(__name__)

# ── Defaults (plan §6.2; confirm with the owner before release) ──────────────
MAX_GROUPS = 32
MAX_TURNS_PER_GROUP = 16
MAX_EVENTS_PER_TURN = 64
MAX_TEXT_BYTES = 4096
MAX_LIST_LIMIT = 32

# ── Turn states ──────────────────────────────────────────────────────────────
STATE_ACTIVE = "active"
STATE_COMPLETED = "completed"
STATE_FAILED = "failed"
STATE_CANCELLED = "cancelled"

# ── Allow-lists for event fields. Anything else is recorded as "other". ──────
EVENT_KINDS = frozenset({
    "route",
    "filler",
    "provider_start",
    "provider_end",
    "tool_start",
    "tool_end",
    "retry",
    "fallback",
    "error",
})
BRANCHES = frozenset({
    "direct_timer",
    "direct_enrollment",
    "direct_alarm",
    "direct_broadcast",
    "direct_message",
    "direct_shortcut",
    "direct_refusal",
    "direct_media",
    "direct_sweep",
    "direct_action",
    "direct_phone",
    "direct_diary",
    "llm",
    "stream",
    "buffered",
    "tool_loop",
    "raw_tool_recovery",
    "grounding_state",
    "grounding_fuzzy",
    "grounding_online",
    "grounding_action",
    "cover_fallback",
})
CATEGORIES = frozenset({
    "openai_compat",
    "local",
    "memory",
    "scheduler",
    "web",
    "mcp",
})
OUTCOMES = frozenset({"ok", "error", "cancelled"})
ERROR_CODES = frozenset({
    "orchestrator_error",
    "timeout",
    "connection",
    "exception",
    "cancelled",
})
OTHER = "other"

# Tool names may originate from external servers and can contain secrets.
# Only explicitly reviewed names may be retained.
KNOWN_TOOL_NAMES = frozenset({"get_entity", "search_entities", "list_entities", "list_areas"})


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _pick(value: Any, allowed: frozenset[str]) -> str | None:
    """``value`` if allow-listed, ``"other"`` if present but unknown."""
    if value is None:
        return None
    return value if isinstance(value, str) and value in allowed else OTHER


def _tool_name(value: Any) -> str | None:
    if value is None:
        return None
    return value if isinstance(value, str) and value in KNOWN_TOOL_NAMES else OTHER


def truncate_utf8(text: Any, limit: int) -> tuple[str, bool]:
    """``text`` cut to at most ``limit`` UTF-8 bytes on a character boundary."""
    if not isinstance(text, str):
        return "", False
    # Every character is at least one byte, so the first ``limit`` characters
    # contain every byte that can survive: no need to encode a huge string.
    head = text[:limit]
    raw = head.encode("utf-8", "replace")
    if len(raw) <= limit and len(head) == len(text):
        return head, False
    return raw[:limit].decode("utf-8", "ignore"), True


def error_code(exc: BaseException | None) -> str:
    """A fixed, safe label for an exception; never its message."""
    if exc is None:
        return "exception"
    if isinstance(exc, asyncio.CancelledError):
        return "cancelled"
    if isinstance(exc, OrchestratorError):
        return "orchestrator_error"
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, OSError):
        return "connection"
    return "exception"


def provider_category(provider: Any) -> str:
    """The category of a provider object (a known class, else ``other``)."""
    name = type(provider).__name__
    return "openai_compat" if name == "OpenAICompatProvider" else OTHER


@dataclass(frozen=True)
class HistoryLimits:
    """Bounds for one store. Frozen so a running store cannot be re-tuned."""

    max_groups: int = MAX_GROUPS
    max_turns: int = MAX_TURNS_PER_GROUP
    max_events: int = MAX_EVENTS_PER_TURN
    max_text_bytes: int = MAX_TEXT_BYTES


class _Event:
    __slots__ = (
        "seq", "kind", "t_ms", "branch", "category", "tool", "outcome",
        "error", "span", "duration_ms",
    )

    def __init__(self, seq, kind, t_ms, branch, category, tool, outcome, error,
                 span, duration_ms):
        self.seq = seq
        self.kind = kind
        self.t_ms = t_ms
        self.branch = branch
        self.category = category
        self.tool = tool
        self.outcome = outcome
        self.error = error
        self.span = span
        self.duration_ms = duration_ms

    def snapshot(self) -> dict[str, Any]:
        out: dict[str, Any] = {"seq": self.seq, "kind": self.kind, "t_ms": self.t_ms}
        for key in ("branch", "category", "tool", "outcome", "error", "span",
                    "duration_ms"):
            value = getattr(self, key)
            if value is not None:
                out[key] = value
        return out


class _Turn:
    __slots__ = (
        "tid", "gkey", "seq", "started_utc", "started_mono", "ended_ms", "state",
        "prompt", "prompt_truncated", "partial", "partial_bytes",
        "partial_truncated", "final", "final_truncated", "error", "events",
        "events_dropped", "next_event_seq", "next_span",
    )

    def __init__(self, tid, gkey, seq, started_utc, started_mono, prompt,
                 prompt_truncated):
        self.tid = tid
        self.gkey = gkey
        self.seq = seq
        self.started_utc = started_utc
        self.started_mono = started_mono
        self.ended_ms: int | None = None
        self.state = STATE_ACTIVE
        self.prompt = prompt
        self.prompt_truncated = prompt_truncated
        self.partial = ""
        self.partial_bytes = 0
        self.partial_truncated = False
        self.final: str | None = None
        self.final_truncated = False
        self.error: str | None = None
        self.events: list[_Event] = []
        self.events_dropped = 0
        self.next_event_seq = 0
        self.next_span = 0


class _Group:
    __slots__ = ("gid", "created_utc", "activity_utc", "activity", "turns")

    def __init__(self, gid, created_utc, activity):
        self.gid = gid
        self.created_utc = created_utc
        self.activity_utc = created_utc
        self.activity = activity
        self.turns: list[_Turn] = []


_ACTIVE: contextvars.ContextVar["TurnHandle | None"] = contextvars.ContextVar(
    "ai_plugin_history_turn", default=None
)


class HistoryStore:
    """Bounded recent-conversation store for one config entry."""

    def __init__(
        self,
        limits: HistoryLimits | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        utcnow: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._limits = limits or HistoryLimits()
        self._clock = clock
        self._utcnow = utcnow
        self._groups: OrderedDict[str, _Group] = OrderedDict()
        self._turns: dict[str, _Turn] = {}
        self._generation = 0
        self._tick = 0
        self._turn_seq = 0
        self._closed = False

    # ── lifecycle ────────────────────────────────────────────────────────────

    @property
    def limits(self) -> HistoryLimits:
        return self._limits

    def clear(self) -> int:
        """Drop everything and invalidate every outstanding handle.

        Idempotent. Returns how many groups were dropped. This only touches
        this store: never model history, the diary or HA's ChatLog.
        """
        dropped = len(self._groups)
        self._generation += 1
        self._groups = OrderedDict()
        self._turns = {}
        return dropped

    def discard(self) -> None:
        """Entry unload: clear and refuse new turns."""
        self.clear()
        self._closed = True

    # ── writing ──────────────────────────────────────────────────────────────

    def begin_turn(self, history_id: str, prompt: str) -> "TurnHandle | None":
        """Start recording a turn; ``None`` when the store is discarded."""
        if self._closed:
            return None
        gkey = hashlib.sha256(str(history_id).encode("utf-8", "replace")).hexdigest()[:32]
        now = self._utcnow()
        group = self._groups.get(gkey)
        if group is None:
            group = _Group(self._new_id(), now.isoformat(timespec="milliseconds"),
                           self._next_tick())
            self._groups[gkey] = group
            while len(self._groups) > self._limits.max_groups:
                self._evict_group(next(iter(self._groups)))
        prompt_text, prompt_truncated = truncate_utf8(prompt, self._limits.max_text_bytes)
        self._turn_seq += 1
        turn = _Turn(
            self._new_id(), gkey, self._turn_seq,
            now.isoformat(timespec="milliseconds"), self._clock(),
            prompt_text, prompt_truncated,
        )
        group.turns.append(turn)
        self._turns[turn.tid] = turn
        while len(group.turns) > self._limits.max_turns:
            old = group.turns.pop(0)
            self._turns.pop(old.tid, None)
        self._touch(gkey, group, now)
        return TurnHandle(self, self._generation, turn.tid)

    def _new_id(self) -> str:
        while True:
            value = secrets.token_urlsafe(9)
            if value not in self._turns and all(
                g.gid != value for g in self._groups.values()
            ):
                return value

    def _next_tick(self) -> int:
        self._tick += 1
        return self._tick

    def _touch(self, gkey: str, group: _Group, now: datetime | None = None) -> None:
        group.activity = self._next_tick()
        group.activity_utc = (now or self._utcnow()).isoformat(timespec="milliseconds")
        # Keep the dict ordered least- to most-recently active, so eviction is
        # the first key: deterministic, no scan.
        self._groups.move_to_end(gkey)

    def _evict_group(self, gkey: str) -> None:
        group = self._groups.pop(gkey, None)
        if group is not None:
            for turn in group.turns:
                self._turns.pop(turn.tid, None)

    def _writable(self, handle: "TurnHandle") -> _Turn | None:
        """The live, still-active turn a handle may write to, else ``None``."""
        if handle._generation != self._generation:
            return None
        turn = self._turns.get(handle._tid)
        if turn is None or turn.state != STATE_ACTIVE:
            return None
        return turn

    def _elapsed_ms(self, turn: _Turn) -> int:
        return max(0, int((self._clock() - turn.started_mono) * 1000))

    def _finish(self, turn: _Turn, state: str) -> None:
        turn.state = state
        turn.ended_ms = self._elapsed_ms(turn)
        group = self._groups.get(turn.gkey)
        if group is not None:
            self._touch(turn.gkey, group)

    # ── reading (always copies) ──────────────────────────────────────────────

    def list_groups(self, limit: int = 20) -> list[dict[str, Any]]:
        """Most recently active first; summaries only, no transcript."""
        limit = max(1, min(int(limit), MAX_LIST_LIMIT))
        out: list[dict[str, Any]] = []
        for group in reversed(self._groups.values()):
            if len(out) >= limit:
                break
            last = group.turns[-1] if group.turns else None
            out.append({
                "group_id": group.gid,
                "started": group.created_utc,
                "last_activity": group.activity_utc,
                "turn_count": len(group.turns),
                "active_turns": sum(1 for t in group.turns if t.state == STATE_ACTIVE),
                "last_state": last.state if last else None,
            })
        return out

    def get_group(self, group_id: str) -> dict[str, Any] | None:
        """One group with a snapshot of each turn, or ``None`` if absent."""
        for group in self._groups.values():
            if group.gid == group_id:
                return {
                    "group_id": group.gid,
                    "started": group.created_utc,
                    "last_activity": group.activity_utc,
                    "turns": [self._snapshot(t) for t in group.turns],
                }
        return None

    def _snapshot(self, turn: _Turn) -> dict[str, Any]:
        elapsed = turn.ended_ms if turn.ended_ms is not None else self._elapsed_ms(turn)
        return {
            "turn_id": turn.tid,
            "started": turn.started_utc,
            "elapsed_ms": elapsed,
            "state": turn.state,
            "prompt": turn.prompt,
            "prompt_truncated": turn.prompt_truncated,
            "partial": turn.partial,
            "partial_truncated": turn.partial_truncated,
            "final": turn.final,
            "final_truncated": turn.final_truncated,
            "error": turn.error,
            "events": [e.snapshot() for e in turn.events],
            "events_dropped": turn.events_dropped,
        }


class TurnHandle:
    """Writer for one turn. Holds ids only, never the record itself.

    Every method is a no-op once the turn has ended, was evicted, or the
    store was cleared since the handle was created, and none of them raises.
    """

    __slots__ = ("_store", "_generation", "_tid")

    def __init__(self, store: HistoryStore, generation: int, tid: str) -> None:
        self._store = store
        self._generation = generation
        self._tid = tid

    @property
    def active(self) -> bool:
        return self._store._writable(self) is not None

    # ── context (task-local) ────────────────────────────────────────────────

    def activate(self) -> contextvars.Token:
        return _ACTIVE.set(self)

    @staticmethod
    def deactivate(token: contextvars.Token) -> None:
        try:
            _ACTIVE.reset(token)
        except ValueError:  # token from another context: nothing to restore
            _ACTIVE.set(None)

    # ── content ─────────────────────────────────────────────────────────────

    def add_partial(self, text: str) -> None:
        """Presentation-approved text released to the user while streaming."""
        try:
            turn = self._store._writable(self)
            if turn is None or turn.partial_truncated or not isinstance(text, str):
                return
            room = self._store._limits.max_text_bytes - turn.partial_bytes
            piece, cut = truncate_utf8(text, room)
            turn.partial += piece
            turn.partial_bytes += len(piece.encode("utf-8", "replace"))
            if cut:
                turn.partial_truncated = True
        except Exception:  # noqa: BLE001 — recording never affects the turn
            _LOGGER.debug("AI Plugin history: partial not recorded", exc_info=True)

    def complete(self, final: str) -> None:
        self._end(STATE_COMPLETED, final=final)

    def fail(self, code: str, final: str | None = None) -> None:
        self._end(STATE_FAILED, final=final, code=code)

    def cancel(self) -> None:
        self._end(STATE_CANCELLED, code="cancelled")

    def _end(self, state: str, *, final: str | None = None, code: str | None = None) -> None:
        try:
            store = self._store
            turn = store._writable(self)
            if turn is None:
                return
            if final is not None:
                turn.final, turn.final_truncated = truncate_utf8(
                    final, store._limits.max_text_bytes
                )
            if code is not None:
                turn.error = _pick(code, ERROR_CODES)
            store._finish(turn, state)
        except Exception:  # noqa: BLE001
            _LOGGER.debug("AI Plugin history: turn not finished", exc_info=True)

    # ── events ──────────────────────────────────────────────────────────────

    def elapsed_ms(self) -> int | None:
        turn = self._store._writable(self)
        return None if turn is None else self._store._elapsed_ms(turn)

    def begin_span(self) -> int | None:
        """A turn-local id to pair a start event with its end event."""
        turn = self._store._writable(self)
        if turn is None:
            return None
        turn.next_span += 1
        return turn.next_span

    def event(
        self,
        kind: str,
        *,
        branch: str | None = None,
        category: str | None = None,
        tool: str | None = None,
        outcome: str | None = None,
        error: str | None = None,
        span: int | None = None,
        duration_ms: int | None = None,
    ) -> None:
        try:
            store = self._store
            turn = store._writable(self)
            if turn is None:
                return
            if len(turn.events) >= store._limits.max_events:
                turn.events_dropped += 1  # counted, nothing allocated
                return
            turn.next_event_seq += 1
            turn.events.append(_Event(
                turn.next_event_seq,
                _pick(kind, EVENT_KINDS),
                store._elapsed_ms(turn),
                _pick(branch, BRANCHES),
                _pick(category, CATEGORIES),
                _tool_name(tool),
                _pick(outcome, OUTCOMES),
                _pick(error, ERROR_CODES),
                span if isinstance(span, int) else None,
                duration_ms if isinstance(duration_ms, int) else None,
            ))
        except Exception:  # noqa: BLE001
            _LOGGER.debug("AI Plugin history: event not recorded", exc_info=True)


# ── Module-level helpers for code that has no handle of its own ──────────────
# They read the task-local handle, so they cost one ContextVar read and do
# nothing when no turn is being recorded (the common case with no store).


def current_turn() -> TurnHandle | None:
    return _ACTIVE.get()


def record_route(branch: str) -> None:
    """Note which path the turn took (a routing decision, at the decision)."""
    handle = _ACTIVE.get()
    if handle is not None:
        handle.event("route", branch=branch)


def record_event(kind: str, **fields: Any) -> None:
    handle = _ACTIVE.get()
    if handle is not None:
        handle.event(kind, **fields)


class span:  # noqa: N801 — used as ``with span("provider", ...)``
    """Record the start and end of an attempt, paired by a local span id.

    ``kind`` is ``"provider"`` or ``"tool"``. The end event carries the
    outcome, a fixed error code (never the exception text) and the monotonic
    duration. It never suppresses or alters the exception that passes through.
    """

    __slots__ = ("_kind", "_fields", "_handle", "_id", "_t0")

    def __init__(self, kind: str, **fields: Any) -> None:
        self._kind = kind
        self._fields = fields
        self._handle: TurnHandle | None = None
        self._id: int | None = None
        self._t0: int | None = None

    def __enter__(self) -> "span":
        try:
            handle = _ACTIVE.get()
            if handle is not None:
                self._handle = handle
                self._id = handle.begin_span()
                self._t0 = handle.elapsed_ms()
                handle.event(f"{self._kind}_start", span=self._id, **self._fields)
        except Exception:  # noqa: BLE001
            self._handle = None
        return self

    def mark_error(self) -> None:
        """Declare this attempt failed although it returned (no exception)."""
        self._fields = {**self._fields, "_failed": True}

    def __exit__(self, exc_type, exc, tb) -> bool:
        handle = self._handle
        if handle is None:
            return False
        try:
            fields = {k: v for k, v in self._fields.items() if k != "_failed"}
            if exc is None:
                outcome, code = ("error", None) if self._fields.get("_failed") else ("ok", None)
            elif isinstance(exc, BaseException) and error_code(exc) == "cancelled":
                outcome, code = "cancelled", "cancelled"
            else:
                outcome, code = "error", error_code(exc)
            now = handle.elapsed_ms()
            duration = None if now is None or self._t0 is None else max(0, now - self._t0)
            handle.event(
                f"{self._kind}_end", outcome=outcome, error=code, span=self._id,
                duration_ms=duration, **fields,
            )
        except Exception:  # noqa: BLE001
            _LOGGER.debug("AI Plugin history: span end not recorded", exc_info=True)
        return False
