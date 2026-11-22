"""Fail-closed access checks for calendar entities."""

from __future__ import annotations

import logging

from .shortcuts.registry import is_exposed

_LOGGER = logging.getLogger(__name__)


async def async_calendar_allowed(hass, context, entity_id: str, permission: str) -> bool:
    """Check the original active user's permission and Assist exposure."""
    user_id = getattr(context, "user_id", None)
    if not user_id or permission not in ("read", "control"):
        return False
    try:
        user = await hass.auth.async_get_user(user_id)
        return bool(
            user
            and user.is_active
            and is_exposed(hass, entity_id)
            and user.permissions.check_entity(entity_id, permission)
        )
    except Exception:  # noqa: BLE001 -- failures must not grant access
        _LOGGER.warning("AI Plugin: calendar authorization unavailable", exc_info=True)
        return False
