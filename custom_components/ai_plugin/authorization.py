"""Fail-closed authorization helpers for direct Home Assistant actions."""

from __future__ import annotations

import logging

_LOGGER = logging.getLogger(__name__)

DENIED = "[Action denied: the original Home Assistant user is not authorized for every target.]"


async def async_authorize_targets(hass, context, entity_ids, is_exposed) -> bool:
    """Authorize only explicit leaf entities, denying uncertain group semantics.

    Dispatchers must use the same frozen IDs they supply here. Group services
    may affect members other than those visible in state, so checking members
    and then dispatching to the group is not a safe authorization boundary.
    """
    ids = tuple(entity_ids)
    if not ids:
        return False
    try:
        for entity_id in ids:
            if not isinstance(entity_id, str) or "." not in entity_id:
                return False
            if not is_exposed(entity_id):
                return False
            state = hass.states.get(entity_id)
            if state is None:
                return False
            attrs = state.attributes or {}
            if (
                entity_id.startswith("group.")
                or "entity_id" in attrs
                or "group_members" in attrs
                or attrs.get("mass_player_type") == "group"
            ):
                return False
        return await async_can_control_entities(hass, context, ids)
    except Exception:  # noqa: BLE001 -- authorization errors must fail closed
        _LOGGER.warning("AI Plugin: target authorization unavailable", exc_info=True)
        return False


async def async_can_control_entities(hass, context, entity_ids) -> bool:
    """Check the original user's control permission for every explicit target."""
    user_id = getattr(context, "user_id", None)
    ids = tuple(entity_ids)
    if not user_id or not ids:
        return False
    try:
        user = await hass.auth.async_get_user(user_id)
        return bool(
            user
            and user.is_active
            and all(user.permissions.check_entity(entity_id, "control") for entity_id in ids)
        )
    except Exception:  # noqa: BLE001 -- authorization errors must fail closed
        _LOGGER.warning("AI Plugin: entity authorization unavailable", exc_info=True)
        return False


async def async_can_ring_phone(hass, context, person_id: str) -> bool:
    """Authorize making a person's phone ring (a notify service, not an entity).

    Notify services carry no per-entity permission, so the phone's device
    tracker is NOT a valid authority for them. Policy (an open product
    decision, enforced fail closed): an active authenticated Home Assistant
    user may ring the phone of the person entity linked to that user, and an
    administrator may ring anyone's. Everyone else, including a missing
    context user, is denied.
    """
    user_id = getattr(context, "user_id", None)
    if not user_id or not isinstance(person_id, str) or not person_id.startswith("person."):
        return False
    try:
        user = await hass.auth.async_get_user(user_id)
        if user is None or not user.is_active:
            return False
        if getattr(user, "is_admin", False) is True:
            return True
        state = hass.states.get(person_id)
        return bool(state is not None and state.attributes.get("user_id") == user_id)
    except Exception:  # noqa: BLE001 -- authorization errors must fail closed
        _LOGGER.warning("AI Plugin: phone authorization unavailable", exc_info=True)
        return False
