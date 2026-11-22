"""MCP Tool Registry for AI Plugin.

Manages persistent connections to one or more MCP servers, fetches their
tool schemas on startup, and routes tool calls to the correct server.

Connection model
─────────────────
Each server runs as a long-lived background asyncio.Task that owns the
transport context manager for the duration of the integration's lifetime.
When a call fails the task reconnects with exponential backoff.

  DISCONNECTED ──[start()]──► CONNECTING ──[initialize()]──► CONNECTED
                                                                  │
                                                    [call fails / conn drop]
                                                                  ▼
                                                           RECONNECTING
                                                                  │
                                                    [max backoff = 30 s]
                                                                  ▼
                                                             FAILED (logged)

Transport support
─────────────────
• HTTP (Streamable HTTP / SSE) — HA built-in MCP server, ollmcp, remote servers
• stdio — local tools spawned as subprocesses (killed on async_teardown to
  prevent zombie processes on HA restart)

Server config dict shape (stored in config_entry.options["mcp_servers"]):
  HTTP server:  {"transport": "http",  "url": "http://localhost:8123/mcp"}
  stdio server: {"transport": "stdio", "command": "uvx", "args": ["mcp-server-time"]}
"""

from __future__ import annotations

import asyncio
import json
import logging
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from enum import Enum
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from mcp import ClientSession, StdioServerParameters
from mcp.client.sse import sse_client
from mcp.client.stdio import stdio_client

# Home Assistant 2026.11 moved to mcp 2, older versions pin mcp 1. The two
# differ in the Streamable HTTP entry point and in the HTTP library they accept.
try:
    from mcp.client.streamable_http import streamablehttp_client
except ImportError:  # mcp 2
    import httpx2 as _http
    from mcp.client.streamable_http import streamable_http_client

    streamablehttp_client = None
else:  # mcp 1
    import httpx as _http

    streamable_http_client = None

from ..action_denied import ActionDenied
from ..context_manager import ContextManager
from ..providers import mcp_tool_input_schema, openai_tool_schema

_LOGGER = logging.getLogger(__name__)

# What mcp 1's own client factory uses; mcp 2 takes a client built by the caller.
_HTTP_TIMEOUT = 30.0
_HTTP_READ_TIMEOUT = 300.0


def _create_ssl_context() -> ssl.SSLContext:
    """Build an SSL context — must run in an executor (load_verify_locations is blocking I/O)."""
    try:
        import certifi  # noqa: PLC0415
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001
        return ssl.create_default_context()


# Extra directories to search for executables that may not be in HA's restricted PATH.
# HA runs in Docker; tools like uvx (uv) are installed outside the standard PATH.
_EXTRA_PATH_DIRS = [
    "/root/.local/bin",
    "/root/.cargo/bin",
    "/usr/local/bin",
    "/usr/bin",
    "/home/root/.local/bin",
]


def _client_factory(ssl_ctx: ssl.SSLContext) -> Any:
    """An HTTP client factory that does not load certificates on the event loop."""

    def _create(
        headers: dict[str, str] | None = None,
        timeout: Any = None,
        auth: Any = None,
    ) -> Any:
        kw: dict[str, Any] = {"follow_redirects": True, "verify": ssl_ctx}
        if timeout is not None:
            kw["timeout"] = timeout
        if headers is not None:
            kw["headers"] = headers
        if auth is not None:
            kw["auth"] = auth
        return _http.AsyncClient(**kw)

    return _create


@asynccontextmanager
async def _streamable_http_streams(
    url: str, headers: dict[str, str], ssl_ctx: ssl.SSLContext
) -> AsyncIterator[tuple[Any, Any]]:
    """Open a Streamable HTTP transport under either mcp major version."""
    factory = _client_factory(ssl_ctx)
    if streamablehttp_client is not None:
        async with streamablehttp_client(
            url, headers=headers or None, httpx_client_factory=factory
        ) as streams:
            yield streams[0], streams[1]
        return
    timeout = _http.Timeout(_HTTP_TIMEOUT, read=_HTTP_READ_TIMEOUT)
    async with factory(headers=headers or None, timeout=timeout) as client:
        async with streamable_http_client(url, http_client=client) as streams:
            yield streams[0], streams[1]


def _is_error_result(result: Any) -> bool:
    """True for an MCP error result. mcp 2 renamed isError to is_error."""
    flag = getattr(result, "isError", None)
    if flag is None:
        flag = getattr(result, "is_error", False)
    return bool(flag)


def _distinct(tools: list[Any]) -> list[Any]:
    """Drop tools a server lists twice under two names.

    Some servers publish every tool again under an alias (wikipedia-mcp
    lists get_summary and wikipedia_get_summary, same description, same
    parameters). The duplicates only cost prompt tokens, so one of each
    is sent: the prefixed name, which says more to the model. Only a
    name that is the other one plus a prefix counts as an alias; two
    different tools that merely share a description are both kept.
    Calls by either name still route.
    """
    by_key: dict[str, list[Any]] = {}
    for tool in tools:
        key = json.dumps(
            [tool.description, mcp_tool_input_schema(tool)], sort_keys=True, default=str
        )
        by_key.setdefault(key, []).append(tool)
    dropped: set[int] = set()
    for same in by_key.values():
        for short in same:
            if any(
                long is not short and long.name.endswith(f"_{short.name}")
                for long in same
            ):
                dropped.add(id(short))
    return [t for t in tools if id(t) not in dropped]


def _bare_name(name: str) -> str:
    """A tool name without its namespace.

    Since 2026, Home Assistant's MCP server names every tool after the
    integration that provides it: intent__HassTurnOn, todo__HassListAddItem,
    homeassistant__GetLiveContext. The prompts and the checks that decide
    whether an action ran all use the plain names (HassTurnOn), so the
    namespace is dropped before the model sees the tool.
    """
    _namespace, sep, bare = name.rpartition("__")
    return bare if sep and _namespace and bare else name


def _model_names(tools: list[Any]) -> dict[str, str]:
    """The name each tool is shown to the model under, by its real name.

    A tool keeps its real name when dropping the namespace would make it
    clash with another tool.
    """
    real = [t.name for t in tools]
    bare_count: dict[str, int] = {}
    for name in real:
        bare = _bare_name(name)
        bare_count[bare] = bare_count.get(bare, 0) + 1
    taken = set(real)
    out: dict[str, str] = {}
    for name in real:
        bare = _bare_name(name)
        clash = bare_count[bare] > 1 or (bare != name and bare in taken)
        out[name] = name if clash else bare
    return out


def _server_label(config: dict[str, Any]) -> str:
    """Human-readable server identity for logs and error strings.

    stdio servers include their args: every uvx-launched server would
    otherwise log as bare 'uvx', so a failure message could not say WHICH
    server failed when several are configured.
    """
    url = config.get("url")
    if url:
        return str(url)
    command = str(config.get("command", "") or "")
    if not command:
        return "unknown"
    args = config.get("args") or []
    return " ".join([command, *(str(a) for a in args)]).strip()


def _resolve_command(command: str) -> str:
    """Return the full path to *command* if found in known extra directories.

    HA's subprocess environment has a restricted PATH that often omits user-local
    bin directories where tools like uvx are installed.  Falls back to the bare
    command name so the OS can still resolve it if it happens to be on PATH.
    """
    import os  # noqa: PLC0415
    import shutil  # noqa: PLC0415

    if os.path.isabs(command):
        return command
    # Try the standard PATH first
    found = shutil.which(command)
    if found:
        return found
    # Then check well-known extra directories
    for directory in _EXTRA_PATH_DIRS:
        candidate = os.path.join(directory, command)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return command  # fall back to bare name; subprocess will raise if not found


# Backoff constants for reconnection
_BACKOFF_INITIAL = 2.0
_BACKOFF_MAX = 30.0
# Seconds to wait for a server to become CONNECTED on startup.
# stdio servers (uvx) may need to download packages on first run — allow 120s.
_CONNECT_TIMEOUT = 120.0
# Ceiling for a single tool call. The orchestrator's response_timeout only
# wraps the LLM HTTP call — without this, one hung MCP tool stalls the whole
# voice turn indefinitely.
_CALL_TIMEOUT = 15.0


class _State(Enum):
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    RECONNECTING = "reconnecting"
    FAILED = "failed"


class _MCPServerConnection:
    """Persistent connection to a single MCP server."""

    def __init__(self, config: dict[str, Any]) -> None:
        self._config = config
        self._state = _State.DISCONNECTED
        self._session: ClientSession | None = None
        self._tools: list[Any] = []          # list[mcp.types.Tool]
        self._task: asyncio.Task[None] | None = None
        self._ready = asyncio.Event()
        self._shutdown = asyncio.Event()
        self._name = _server_label(config)

    # ── public ───────────────────────────────────────────────────────────────

    @property
    def state(self) -> _State:
        return self._state

    @property
    def connected(self) -> bool:
        return self._state == _State.CONNECTED

    @property
    def is_home_assistant(self) -> bool:
        """Home Assistant's own MCP server: device actions and state reads."""
        return _is_ha_mcp_path(str(self._config.get("url") or ""))

    @property
    def tools(self) -> list[Any]:
        return list(self._tools)

    async def async_refresh_tools(self) -> bool:
        """Fetch the tool list again. True when it changed.

        Home Assistant's server offers a tool only while an entity it acts
        on is exposed (the to-do tools need an exposed to-do list), so its
        list changes after the connection was made.
        """
        if self._session is None or self._state != _State.CONNECTED:
            return False
        try:
            result = await asyncio.wait_for(
                self._session.list_tools(), timeout=_CALL_TIMEOUT
            )
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning(
                "AI Plugin MCP: could not refresh the tools of %r: %s",
                self._name, exc,
            )
            return False
        before = {t.name for t in self._tools}
        self._tools = result.tools
        after = {t.name for t in self._tools}
        if before == after:
            return False
        _LOGGER.info(
            "AI Plugin MCP: %r now has %d tools (added %s, removed %s)",
            self._name, len(after),
            sorted(after - before) or "none", sorted(before - after) or "none",
        )
        return True

    async def async_start(self) -> None:
        """Start the background connection task and return immediately.

        Connection happens asynchronously — tools become available once the
        server reaches CONNECTED state.  async_setup_entry is not blocked.
        """
        self._task = asyncio.ensure_future(self._run_with_retry())

    async def async_stop(self) -> None:
        """Signal shutdown and wait for the background task to finish."""
        self._shutdown.set()
        if self._task and not self._task.done():
            try:
                await asyncio.wait_for(self._task, timeout=5.0)
            except (TimeoutError, asyncio.CancelledError):
                self._task.cancel()

    async def call_tool(self, name: str, arguments: dict[str, Any], **_context: Any) -> str:
        """Call a tool by name. Returns result text or an error description.

        Never raises — returns an error string instead so the LLM can relay
        the failure gracefully rather than crashing the conversation.
        """
        if self._session is None or self._state != _State.CONNECTED:
            return f"[Tool {name!r} unavailable — MCP server {self._name!r} not connected]"
        try:
            result = await asyncio.wait_for(
                self._session.call_tool(name, arguments), timeout=_CALL_TIMEOUT
            )
            # result.content is a list of content blocks; join text blocks
            parts = []
            for block in result.content:
                if hasattr(block, "text"):
                    parts.append(block.text)
                elif hasattr(block, "data"):
                    parts.append(f"[binary data: {len(block.data)} bytes]")
                else:
                    parts.append(str(block))
            text = "\n".join(parts) or "(empty result)"
            # MCP error results (isError) arrive as ordinary content blocks —
            # e.g. HA's intent tools report "no entities matched" this way.
            # Bracket them so downstream success checks (TTS suppression)
            # never mistake a failed action for a performed one.
            if _is_error_result(result) and not text.lstrip().startswith("["):
                return f"[Tool {name!r} failed: {text}]"
            return text
        except ActionDenied:
            raise
        except TimeoutError:
            _LOGGER.warning(
                "AI Plugin MCP: tool %r on %r timed out after %.0fs",
                name, self._name, _CALL_TIMEOUT,
            )
            return (
                f"[Tool {name!r} timed out after {_CALL_TIMEOUT:.0f}s — "
                "tell the user the action may not have completed]"
            )
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning(
                "AI Plugin MCP: tool %r call failed on %r: %s", name, self._name, exc
            )
            # Do not set RECONNECTING here — the background task owns the
            # transport lifecycle and will reconnect when the transport drops.
            # Forcibly clearing _session would leave the background task in an
            # inconsistent state (blocking on _shutdown.wait with a dead ref).
            return f"[Tool {name!r} call failed: {exc}]"

    # ── private ───────────────────────────────────────────────────────────────

    async def _run_with_retry(self) -> None:
        backoff = _BACKOFF_INITIAL
        while not self._shutdown.is_set():
            self._state = _State.CONNECTING
            self._ready.clear()  # Reset readiness for each connection attempt
            try:
                await self._run_once()
                backoff = _BACKOFF_INITIAL  # reset on clean exit
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                if self._shutdown.is_set():
                    break
                self._state = _State.RECONNECTING
                # Recursively unwrap nested ExceptionGroups (anyio/asyncio TaskGroup)
                # to surface the real root cause in the log.
                cause: BaseException = exc
                while isinstance(cause, BaseExceptionGroup) and cause.exceptions:
                    cause = cause.exceptions[0]
                _LOGGER.warning(
                    "AI Plugin MCP: connection to %r failed (%s: %s), retrying in %.0fs",
                    self._name,
                    type(cause).__name__,
                    cause,
                    backoff,
                )
                try:
                    await asyncio.wait_for(
                        self._shutdown.wait(), timeout=backoff
                    )
                except TimeoutError:
                    pass
                backoff = min(backoff * 2, _BACKOFF_MAX)
        self._state = _State.DISCONNECTED

    async def _run_once(self) -> None:
        """Open transport, initialise session, then wait for shutdown signal."""
        transport = self._config.get("transport")
        # Auto-detect SSE when transport is omitted and URL looks like an SSE endpoint.
        if transport is None:
            url = self._config.get("url", "")
            transport = "sse" if url.endswith("/sse") else "http"
        if transport == "stdio":
            await self._run_stdio()
        elif transport == "sse":
            await self._run_sse()
        else:
            await self._run_http()

    async def _run_sse(self) -> None:
        url = self._config["url"]
        headers: dict[str, str] = {}
        if token := self._config.get("token"):
            headers["Authorization"] = f"Bearer {token}"

        # Same SSL blocking-I/O concern as _run_http — precompute in executor.
        loop = asyncio.get_running_loop()
        ssl_ctx = await loop.run_in_executor(None, _create_ssl_context)

        async with sse_client(
            url,
            headers=headers or None,
            httpx_client_factory=_client_factory(ssl_ctx),
        ) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                await self._on_connected(session)
                await self._shutdown.wait()

    async def _run_http(self) -> None:
        url = self._config["url"]
        headers: dict[str, str] = {}
        if token := self._config.get("token"):
            headers["Authorization"] = f"Bearer {token}"

        # ssl.create_default_context() calls load_verify_locations which is
        # blocking file I/O — run it in an executor to keep the event loop free.
        loop = asyncio.get_running_loop()
        ssl_ctx = await loop.run_in_executor(None, _create_ssl_context)

        async with _streamable_http_streams(url, headers, ssl_ctx) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                await self._on_connected(session)
                await self._shutdown.wait()

    async def _run_stdio(self) -> None:
        import tempfile  # noqa: PLC0415

        params = StdioServerParameters(
            command=_resolve_command(self._config["command"]),
            args=self._config.get("args", []),
            env=self._config.get("env"),
        )
        # Use a real temp file so anyio gets a valid file descriptor for stderr.
        # We read and log its contents after the session ends (or fails).
        connected = False
        with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as errfile:
            try:
                async with stdio_client(params, errlog=errfile) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        await self._on_connected(session)
                        connected = True
                        await self._shutdown.wait()
            finally:
                errfile.seek(0)
                stderr_out = errfile.read().strip()
                if stderr_out:
                    # Servers that work fine still write to stderr (startup
                    # banners, dependency-install chatter, request logs).
                    # Logging that at WARNING makes a healthy server look
                    # broken and buries the servers that genuinely failed —
                    # so it is only a warning when the handshake never
                    # completed.
                    _LOGGER.log(
                        logging.DEBUG if connected else logging.WARNING,
                        "AI Plugin MCP subprocess stderr for %r:\n%s",
                        self._name,
                        stderr_out,
                    )

    async def _on_connected(self, session: ClientSession) -> None:
        """Cache the tool list and signal readiness."""
        result = await session.list_tools()
        self._tools = result.tools
        self._session = session
        self._state = _State.CONNECTED
        self._ready.set()
        _LOGGER.info(
            "AI Plugin MCP: connected to %r — %d tools",
            self._name,
            len(self._tools),
        )


# ══════════════════════════════════════════════════════════════════════════════
# MCPToolRegistry — orchestrates all server connections
# ══════════════════════════════════════════════════════════════════════════════


def _is_ha_mcp_path(url: str) -> bool:
    """A URL of Home Assistant's MCP server: /api/mcp, or /mcp_server/sse
    from before Home Assistant 2025.2."""
    path = urlparse(url).path.rstrip("/")
    return path.endswith("/api/mcp") or path.endswith("/mcp_server/sse")


def is_own_ha_mcp(config: dict[str, Any], own_hosts: frozenset[str]) -> bool:
    """True for this Home Assistant's own MCP server, which the built-in tools
    replace. Another Home Assistant's server stays a server of its own."""
    url = str(config.get("url") or "")
    if config.get("transport") == "stdio" or not _is_ha_mcp_path(url):
        return False
    return (urlparse(url).hostname or "").lower() in own_hosts


@dataclass(frozen=True)
class ToolOffer:
    """Immutable route and serialized schema captured for one turn."""

    name: str
    real_name: str
    server: Any
    schema_json: str


@dataclass(frozen=True)
class TurnCatalog:
    """Per-turn routes, never stored on the shared registry."""

    registry: Any
    principal: str | None
    device_id: str | None
    offers: tuple[ToolOffer, ...]

    def schemas(self) -> list[dict[str, Any]]:
        return [json.loads(offer.schema_json) for offer in self.offers]

    def route(self, name: str) -> ToolOffer | None:
        return next((offer for offer in self.offers if offer.name == name), None)


class MCPToolRegistry:
    """Manages all MCP server connections for a single config entry.

    Created by async_setup_entry, torn down by async_unload_entry.
    The Orchestrator calls get_tool_schemas() and call_tool() per request.

    ``builtin`` is Home Assistant's own tool source (tools/ha_llm.py). It takes
    the place of this Home Assistant's MCP server in the list, so the tools
    keep their order; with no such server configured it comes first. If it
    cannot read Home Assistant's tools at setup, the configured server is
    used as before.
    """

    def __init__(
        self,
        server_configs: list[dict[str, Any]],
        builtin: Any = None,
        own_hosts: frozenset[str] = frozenset(),
    ) -> None:
        self._builtin = builtin
        self._configs = list(server_configs)
        self._replaced: list[dict[str, Any]] = []
        self._servers: list[Any] = []
        for cfg in server_configs:
            if builtin is not None and is_own_ha_mcp(cfg, own_hosts):
                if not self._replaced:
                    self._servers.append(builtin)
                self._replaced.append(cfg)
                continue
            self._servers.append(_MCPServerConnection(cfg))
        if builtin is not None and not self._replaced:
            self._servers.insert(0, builtin)
        # model-facing or real name → (server, real name) for routing
        self._tool_index: dict[str, tuple[Any, str]] = {}
        self._closed = False

    # ── lifecycle ─────────────────────────────────────────────────────────────

    async def async_setup(self) -> None:
        """Kick off background connections for all configured MCP servers.

        Returns immediately — connections happen in the background so
        async_setup_entry (and HA startup) are not blocked.  Tools become
        available as each server reaches CONNECTED state.
        """
        for server in self._servers:
            await server.async_start()
        if self._builtin is not None:
            if not self._builtin.ok and self._replaced:
                _LOGGER.warning(
                    "AI Plugin: Home Assistant tools are unavailable; configured "
                    "Home Assistant MCP fallback is disabled to prevent privilege escalation"
                )
            elif self._replaced:
                _LOGGER.info(
                    "AI Plugin: Home Assistant's tools are built in; the configured "
                    "Home Assistant MCP server is no longer used"
                )
            self._rebuild_tool_index()

    def server_status(self) -> list[dict[str, Any]]:
        """State and tool count of each configured server, in config order.

        A server replaced by Home Assistant's built-in tools reports
        ``builtin``. For the sidebar panel.
        """
        out: list[dict[str, Any]] = []
        for cfg in self._configs:
            conn = next(
                (s for s in self._servers if getattr(s, "_config", None) is cfg), None
            )
            if conn is None:
                out.append({"state": "builtin" if cfg in self._replaced else "off", "tools": 0})
                continue
            state = getattr(conn, "state", None)
            out.append({
                "state": getattr(state, "name", str(state)).lower(),
                "tools": len(conn.tools or []) if conn.connected else 0,
            })
        return out

    def builtin_tool_count(self) -> int:
        """How many of Home Assistant's own tools are built in right now."""
        if self._builtin is None or self._builtin not in self._servers:
            return 0
        return len(getattr(self._builtin, "tools", None) or [])

    async def async_teardown(self) -> None:
        """Disconnect all servers and kill stdio subprocesses.

        Must be called from async_unload_entry to prevent zombie processes
        when HA restarts or the user removes the integration.
        """
        self._closed = True
        if not self._servers:
            return
        await asyncio.gather(
            *(s.async_stop() for s in self._servers), return_exceptions=True
        )

    async def async_refresh_tools(self) -> None:
        """Fetch every connected server's tool list again."""
        changed = await asyncio.gather(
            *(s.async_refresh_tools() for s in self._servers),
            return_exceptions=True,
        )
        if any(c is True for c in changed):
            self._rebuild_tool_index()

    async def async_refresh_builtin(self) -> None:
        """Read Home Assistant's own tools again, if they are the ones in use.

        In-process and cheap, unlike asking an MCP server.
        """
        if self._builtin is None or self._builtin not in self._servers:
            return
        if await self._builtin.async_refresh_tools() is True:
            self._rebuild_tool_index()

    # ── tool access ───────────────────────────────────────────────────────────

    async def _active_user(self, principal: str | None) -> Any:
        if not isinstance(principal, str) or not principal:
            return None
        hass = getattr(self._builtin, "_hass", None)
        if hass is None:
            return None
        try:
            user = await hass.auth.async_get_user(principal)
            return user if user and user.is_active is True else None
        except Exception:  # noqa: BLE001 -- authentication failures deny
            return None

    async def async_discover(self, *, context: Any, device_id: str | None = None) -> TurnCatalog:
        """Discover only this principal's tools, without a shared user cache."""
        principal = getattr(context, "user_id", None)
        user = await self._active_user(principal)
        candidates: list[tuple[Any, Any]] = []
        if user is not None and not self._closed:
            for server in tuple(self._servers):
                if isinstance(server, _MCPServerConnection):
                    grants = server._config.get("authorized_admin_tools")
                    if not server.connected or user.is_admin is not True or not isinstance(grants, list):
                        continue
                    candidates.extend((server, t) for t in server.tools if t.name in grants)
                elif server is self._builtin:
                    try:
                        tools = await server.async_discover_tools(context=context, device_id=device_id)
                        candidates.extend((server, t) for t in tools)
                    except ActionDenied:
                        raise
                    except Exception:  # noqa: BLE001 -- discovery fails closed
                        _LOGGER.warning("AI Plugin: HA tool discovery failed", exc_info=True)
        # Recheck user after awaited discovery and filter against current grants.
        user = await self._active_user(principal) if candidates else None
        if user is None or self._closed or getattr(context, "user_id", None) != principal:
            candidates = []
        else:
            candidates = [
                (s, t) for s, t in candidates
                if s in self._servers and (
                    not isinstance(s, _MCPServerConnection) or (
                        s.connected and user.is_admin is True
                        and isinstance(s._config.get("authorized_admin_tools"), list)
                        and t.name in s._config["authorized_admin_tools"]
                        and any(current.name == t.name for current in s.tools)
                    )
                )
            ]
        names = _model_names([tool for _, tool in candidates])
        counts: dict[str, int] = {}
        for _, tool in candidates:
            name = names.get(tool.name, tool.name)
            counts[name] = counts.get(name, 0) + 1
        offers = []
        for server, tool in candidates:
            name = names.get(tool.name, tool.name)
            if counts[name] != 1:
                continue
            schema = openai_tool_schema(tool)
            schema["function"]["name"] = name
            offers.append(ToolOffer(name, tool.name, server, json.dumps(schema, sort_keys=True)))
        return TurnCatalog(self, principal, device_id, tuple(offers))

    async def async_call_offered(
        self, catalog: TurnCatalog, name: str, arguments: dict[str, Any], *,
        context: Any, device_id: str | None = None, user_id: str | None = None,
    ) -> str:
        """Dispatch to the offered source only, with fresh authorization."""
        offer = catalog.route(name) if catalog.registry is self else None
        principal = getattr(context, "user_id", None)
        if (offer is None or self._closed or principal != catalog.principal
                or device_id != catalog.device_id or not principal):
            return "[Tool denied: not offered to this user for this turn.]"
        server = offer.server
        user = await self._active_user(principal)
        if (user is None or self._closed or getattr(context, "user_id", None) != principal
                or server not in self._servers):
            return "[Tool denied: authorization changed.]"
        if isinstance(server, _MCPServerConnection):
            grants = server._config.get("authorized_admin_tools")
            if (user.is_admin is not True or not server.connected
                    or not isinstance(grants, list) or offer.real_name not in grants
                    or sum(t.name == offer.real_name for t in server.tools) != 1):
                return "[Tool denied: external MCP authorization changed.]"
        elif server is not self._builtin:
            return "[Tool denied: source unavailable.]"
        return await server.call_tool(
            offer.real_name, arguments, device_id=device_id, user_id=user_id, context=context
        )

    def _model_names(self) -> dict[str, str]:
        return _model_names([t for s in self._servers for t in s.tools])

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        """Return OpenAI-format tool schemas for all tools across all servers."""
        names = self._model_names()
        schemas = []
        for server in self._servers:
            # This shared catalog has no authenticated turn. External schemas
            # cannot be offered safely until per-turn discovery exists.
            if server.connected and not isinstance(server, _MCPServerConnection):
                for tool in _distinct(server.tools):
                    schema = openai_tool_schema(tool)
                    schema["function"]["name"] = names.get(tool.name, tool.name)
                    schemas.append(schema)
        return schemas

    def is_home_assistant_tool(self, name: str) -> bool:
        """True for a tool of Home Assistant's own MCP server (/api/mcp):
        device actions and state reads, not look-ups on the internet."""
        route = self._tool_index.get(name)
        return route is not None and bool(route[0].is_home_assistant)

    def estimate_schema_tokens(self) -> int:
        """Estimate the token cost of all current tool schemas.

        Passed to ContextManager so it can reserve accurate space in the
        context window for tool definitions.
        """
        schemas = self.get_tool_schemas()
        if not schemas:
            return 0
        raw = json.dumps(schemas)
        return ContextManager.estimate_tokens(raw)

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        device_id: str | None = None,
        user_id: str | None = None,
        context=None,
    ) -> str:
        """Route a tool call to the owning server and return the result.

        The device and user reach Home Assistant's built-in tools only; an MCP
        server has no way to receive them.

        Rebuilds the tool index if the named tool is not found (handles
        the case where a server reconnected and refreshed its tool list).
        Returns an error string on failure — never raises.
        """
        route = self._tool_index.get(name)
        if route is None:
            # Tool index may be stale — rebuild and retry once
            self._rebuild_tool_index()
            route = self._tool_index.get(name)
        if route is None:
            return f"[Unknown tool: {name!r}]"
        server, real_name = route
        # Shared server credentials confer no authority on the caller. Grants
        # name real tools on this exact configured server, never model aliases.
        if isinstance(server, _MCPServerConnection):
            grants = server._config.get("authorized_admin_tools")
            hass = getattr(self._builtin, "_hass", None)
            principal = getattr(context, "user_id", None)
            if (
                not isinstance(grants, list)
                or real_name not in grants
                or not isinstance(principal, str)
                or not principal
                or hass is None
            ):
                return "[Tool denied: external MCP authorization required.]"
            try:
                user = await hass.auth.async_get_user(principal)
                if not user or user.is_active is not True or user.is_admin is not True:
                    return "[Tool denied: external MCP authorization required.]"
            except Exception:  # noqa: BLE001 -- authorization failures must fail closed
                return "[Tool denied: external MCP authorization required.]"
            # The server's config and tool inventory may change while awaiting auth.
            current_grants = server._config.get("authorized_admin_tools")
            if (
                not isinstance(current_grants, list)
                or real_name not in current_grants
                or not any(tool.name == real_name for tool in server.tools)
                or self._tool_index.get(name) != (server, real_name)
            ):
                return "[Tool denied: external MCP authorization changed.]"
        return await server.call_tool(
            real_name, arguments, device_id=device_id, user_id=user_id, context=context
        )

    # ── private ───────────────────────────────────────────────────────────────

    def _rebuild_tool_index(self) -> None:
        self._tool_index = {}
        names = self._model_names()
        for server in self._servers:
            for tool in server.tools:
                route = (server, tool.name)
                self._tool_index[tool.name] = route
                self._tool_index.setdefault(names.get(tool.name, tool.name), route)
