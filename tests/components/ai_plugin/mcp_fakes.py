"""A fake tool registry that speaks the per-turn catalog API.

The orchestrator discovers a ``TurnCatalog`` for every turn and dispatches only
through ``async_call_offered``. Tests that stand in for the registry with a
``MagicMock`` use ``wire_catalog`` so the mock offers exactly the tools the test
names and forwards each offered call to ``mock.call_tool``. Authorization itself
is covered by the real-registry tests (``test_turn_catalog.py``).
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

from custom_components.ai_plugin.tools.mcp_client import ToolOffer, TurnCatalog


def _schema(name: str) -> dict:
    return {"type": "function", "function": {"name": name}}


def wire_catalog(mcp, *names: str):
    """Give ``mcp`` ``async_discover`` / ``async_call_offered``.

    ``names`` are the tools offered each turn; with none, the schemas that
    ``mcp.get_tool_schemas()`` returns are offered, read at discovery time.
    Returns ``mcp`` so a test can write ``orch._mcp = wire_catalog(MagicMock())``.
    """

    def _schemas() -> list[dict]:
        if names:
            return [_schema(n) for n in names]
        try:
            value = mcp.get_tool_schemas()
        except Exception:  # noqa: BLE001
            return []
        return value if isinstance(value, list) else []

    async def discover(*, context=None, device_id=None):
        offers = tuple(
            ToolOffer(s["function"]["name"], s["function"]["name"], mcp, json.dumps(s))
            for s in _schemas()
        )
        return TurnCatalog(mcp, getattr(context, "user_id", None), device_id, offers)

    async def call_offered(catalog, name, arguments, *, context=None, device_id=None, user_id=None):
        return await mcp.call_tool(
            name, arguments, device_id=device_id, user_id=user_id, context=context
        )

    mcp.async_discover = AsyncMock(side_effect=discover)
    mcp.async_call_offered = AsyncMock(side_effect=call_offered)
    return mcp


async def catalog_of(mcp, *, context=None, device_id=None):
    """The catalog the wired fake offers right now."""
    return await mcp.async_discover(context=context, device_id=device_id)
