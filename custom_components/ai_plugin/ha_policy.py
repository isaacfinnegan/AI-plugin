"""Entry-owned policy for Home Assistant's in-process LLM tools."""

from __future__ import annotations

from typing import Any

POLICY_KEY = "ha_api_policy"
ASSIST = "assist"
REVIEW = {"status": "review_required", "api": None, "read_only": True}
DEFAULT = {"status": "active", "api": ASSIST, "read_only": False}


def valid_policy(value: Any) -> bool:
    """Only accept explicitly configured, well-formed Assist policy."""
    return (
        isinstance(value, dict)
        and value.get("status") == "active"
        and value.get("api") == ASSIST
        and type(value.get("read_only")) is bool
    )


def legacy_policy(hass: Any) -> dict[str, Any]:
    """Capture a legacy setting only when its effective restriction is clear."""
    try:
        entries = hass.config_entries.async_entries("mcp_server")
        if not entries:
            return dict(DEFAULT)
        if len(entries) != 1:
            return dict(REVIEW)
        conf = {**entries[0].data, **entries[0].options}
        api = conf.get("llm_hass_api", ASSIST)
        read_only = conf.get("read_only", False)
        if api not in (ASSIST, "stateless_assist", [ASSIST], ["stateless_assist"]) or type(read_only) is not bool:
            return dict(REVIEW)
        return {"status": "active", "api": ASSIST, "read_only": read_only}
    except Exception:  # noqa: BLE001 — unknown legacy policy must not grant access
        return dict(REVIEW)


def sync_issue(hass: Any, entry: Any) -> None:
    """Surface an actionable, entry-scoped repair without exposing old settings."""
    from homeassistant.helpers import issue_registry as ir  # noqa: PLC0415

    issue_id = f"ha_api_policy_{entry.entry_id}"
    if valid_policy(entry.options.get(POLICY_KEY)):
        ir.async_delete_issue(hass, "ai_plugin", issue_id)
    else:
        ir.async_create_issue(
            hass, "ai_plugin", issue_id, is_fixable=False,
            severity=ir.IssueSeverity.WARNING, translation_key="ha_api_policy_review",
        )
