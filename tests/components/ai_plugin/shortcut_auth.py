"""Authenticated-caller fixtures for the direct shortcut tests.

Shortcuts act on behalf of the original Home Assistant user, so the tests give
them what a real turn has: a ``Context`` carrying a ``user_id`` and a
``hass.auth`` that resolves that id to a user whose policy is checked per
entity with ``permissions.check_entity(entity_id, "control")``. The fakes
mirror only that contract of Home Assistant's ``User`` / ``PolicyPermissions``;
the real-core behaviour is covered in ``real_ha_tests``.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

from homeassistant.core import Context

MEMBER_ID = "user-member"
READ_ONLY_ID = "user-read-only"
INACTIVE_ID = "user-inactive"

MEMBER_CTX = Context(user_id=MEMBER_ID)


def make_user(user_id: str, *, controllable=None, active: bool = True):
    """A user who may control ``controllable`` (None = every entity).

    ``permissions.check_entity`` records what it was asked, so a test can prove
    the shortcut checked every target before acting.
    """
    checked: list[tuple[str, str]] = []

    def check_entity(entity_id: str, key: str) -> bool:
        checked.append((entity_id, key))
        return key == "control" and (controllable is None or entity_id in controllable)

    return SimpleNamespace(
        id=user_id,
        is_active=active,
        permissions=SimpleNamespace(check_entity=check_entity),
        checked=checked,
    )


def install_auth(hass, *users):
    """Give ``hass`` an auth manager that knows ``users`` (default: one member
    allowed to control everything). Unknown ids resolve to ``None`` like HA."""
    users = users or (make_user(MEMBER_ID),)
    by_id = {user.id: user for user in users}
    hass.auth = SimpleNamespace(async_get_user=AsyncMock(side_effect=by_id.get))
    return hass


def assert_acted_as(hass, user_id: str = MEMBER_ID) -> None:
    """Every service call the shortcut made carried the caller's context."""
    calls = hass.services.async_call.await_args_list
    assert calls, "no service call was made"
    for call in calls:
        context = call.kwargs.get("context")
        assert context is not None and context.user_id == user_id, call
