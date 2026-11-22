"""Authorizing delivery to a phone or a satellite: ring, tell and broadcast.

Delivery is a ``notify`` or ``announce`` service call, which Home Assistant
gives no per-entity permission, so a device tracker or a media player proves
nothing about it. The principal is the exact original Home Assistant user in
the request context, who must still be active. What that user may reach:

* their own phone: the person entity whose ``user_id`` is theirs;
* the satellite the request came from;
* anything else only through an explicit grant in the config entry options
  (``CONF_DELIVERY_GRANTS``). No grant means deny. Being an administrator, a
  person's tracker or the only phone in the home is not a grant.

Each function returns the frozen, authorized targets. The caller must send to
exactly that tuple and never re-derive the recipients: they can change
between the check and the send. Every refusal raises ``ActionDenied``, and a
single refused target refuses all of them (no partial or fallback delivery).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
import logging
from typing import Any

from .action_denied import ActionDenied
from .const import CONF_DELIVERY_GRANTS, DOMAIN

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Grants:
    persons: frozenset[str] = frozenset()
    satellites: frozenset[str] = frozenset()
    broadcast: bool = False


_NO_GRANTS = _Grants()


async def _async_principal(hass: Any, context: Any) -> str:
    """The id of the active user behind the request, else ``ActionDenied``."""
    user_id = getattr(context, "user_id", None)
    if not isinstance(user_id, str) or not user_id:
        raise ActionDenied("no authenticated user")
    try:
        user = await hass.auth.async_get_user(user_id)
    except Exception:  # noqa: BLE001 -- a failing lookup must not grant access
        _LOGGER.warning("AI Plugin: delivery user lookup failed", exc_info=True)
        raise ActionDenied("user lookup failed") from None
    if user is None or getattr(user, "is_active", False) is not True:
        raise ActionDenied("unknown or inactive user")
    return user_id


def _strings(value: Any) -> frozenset[str]:
    if not isinstance(value, (list, tuple, set, frozenset)):
        return frozenset()
    return frozenset(item for item in value if isinstance(item, str) and item)


def _grants(hass: Any, user_id: str) -> _Grants:
    """What the config entries explicitly grant this user; none on any doubt."""
    persons: set[str] = set()
    satellites: set[str] = set()
    broadcast = False
    try:
        for entry in hass.config_entries.async_entries(DOMAIN):
            table = (entry.options or {}).get(CONF_DELIVERY_GRANTS)
            grant = table.get(user_id) if isinstance(table, dict) else None
            if not isinstance(grant, dict):
                continue
            persons |= _strings(grant.get("persons"))
            satellites |= _strings(grant.get("satellites"))
            broadcast = broadcast or grant.get("broadcast") is True
    except Exception:  # noqa: BLE001 -- unreadable grants are no grants
        _LOGGER.debug("AI Plugin: delivery grants unavailable", exc_info=True)
        return _NO_GRANTS
    return _Grants(frozenset(persons), frozenset(satellites), broadcast)


def _own_persons(hass: Any, user_id: str) -> frozenset[str]:
    """The person entities Home Assistant links to this user."""
    try:
        return frozenset(
            state.entity_id
            for state in hass.states.async_all("person")
            if state.attributes.get("user_id") == user_id
        )
    except Exception:  # noqa: BLE001 -- unreadable states are no ownership
        _LOGGER.debug("AI Plugin: person lookup failed", exc_info=True)
        return frozenset()


async def async_authorize_person(hass: Any, context: Any, person_id: str) -> None:
    """Raise ``ActionDenied`` unless the user may notify ``person_id``'s phones."""
    if not isinstance(person_id, str) or not person_id.startswith("person."):
        raise ActionDenied("no person target")
    user_id = await _async_principal(hass, context)
    if person_id not in _own_persons(hass, user_id) and person_id not in _grants(
        hass, user_id
    ).persons:
        raise ActionDenied("no grant for that person's phone")


async def async_authorize_phone_delivery(
    hass: Any, context: Any, person_id: str, phones: Iterable[Any]
) -> tuple[Any, ...]:
    """Authorize notifying ``phones`` of ``person_id``; returns them frozen."""
    await async_authorize_person(hass, context, person_id)
    frozen = tuple(phones)
    if not frozen:
        raise ActionDenied("no phone target")
    return frozen


async def async_authorize_satellite_delivery(
    hass: Any,
    context: Any,
    devices: Iterable[Any],
    *,
    own_device_id: str | None = None,
    broadcast: bool = False,
) -> tuple[str, ...]:
    """Authorize speaking on every satellite in ``devices``; returns them frozen.

    ``own_device_id`` is the satellite the request came from. With
    ``broadcast`` a ``broadcast`` grant covers the whole announcing set, else
    each satellite needs its own grant.
    """
    frozen = tuple(dict.fromkeys(devices))
    if not frozen or not all(isinstance(device, str) and device for device in frozen):
        raise ActionDenied("no satellite target")
    user_id = await _async_principal(hass, context)
    grants = _grants(hass, user_id)
    if broadcast and grants.broadcast:
        return frozen
    for device in frozen:
        if device != own_device_id and device not in grants.satellites:
            raise ActionDenied("no grant for that satellite")
    return frozen
