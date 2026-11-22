"""Boot a real Home Assistant core for the authorization contract tests.

Nothing here stubs Home Assistant: the core, auth manager, registries, the
``llm`` helper, ``intent``/``light`` components and service registry are from
the installed core. ``pytest_homeassistant_custom_component`` is not used, so
this builds the minimum it would.
"""

from __future__ import annotations

from dataclasses import dataclass
import importlib.util
import inspect
import os
from typing import Any

from homeassistant import config_entries, core, loader
from homeassistant.auth import auth_manager_from_config
from homeassistant.components import light
from homeassistant.components.light import ColorMode, LightEntity
from homeassistant.helpers import (
    area_registry as ar,
    category_registry as cr,
    device_registry as dr,
    entity_registry as er,
    floor_registry as fr,
    issue_registry as ir,
    label_registry as lr,
    llm,
)
from homeassistant.setup import async_setup_component

# The core this run must exercise. The default is the supported target; the CI
# matrix and local compatibility runs override it, and ``test_contract`` fails
# if the installed core is not exactly this version, so a matrix cell can never
# silently test a different release.
TARGET_VERSION = "2026.11.2"
EXPECTED_VERSION = os.environ.get("REAL_HA_EXPECTED_VERSION", TARGET_VERSION)

ADMIN_GROUP = "system-admin"
USER_GROUP = "system-users"
READ_ONLY_GROUP = "system-read-only"


class RecordingLight(LightEntity):
    """A real light entity: calls reach it only through HA's service layer."""

    _attr_color_mode = ColorMode.ONOFF
    _attr_supported_color_modes = {ColorMode.ONOFF}
    _attr_should_poll = False

    def __init__(self, name: str, unique_id: str) -> None:
        self._attr_name = name
        self._attr_unique_id = unique_id
        self._attr_is_on = False
        self.calls: list[str] = []

    async def async_turn_on(self, **kwargs: Any) -> None:
        self.calls.append("on")
        self._attr_is_on = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.calls.append("off")
        self._attr_is_on = False
        self.async_write_ha_state()


@dataclass
class World:
    hass: core.HomeAssistant
    admin: Any
    member: Any
    read_only: Any
    light: RecordingLight

    def llm_ctx(self, user_id: str | None, device_id: str | None = None) -> llm.LLMContext:
        return llm.LLMContext(
            "ai_plugin", core.Context(user_id=user_id), "en", "conversation", device_id
        )


def _has_integration(domain: str) -> bool:
    """Return whether the installed core ships a built-in integration."""
    return importlib.util.find_spec(f"homeassistant.components.{domain}") is not None


def make_tool_source(world: "World", *, read_only: bool = False) -> Any:
    """A tool source owned by an entry with an explicit, active Assist policy.

    The source fails closed without one, so tests state the policy rather than
    relying on a default.
    """
    from types import SimpleNamespace  # noqa: PLC0415

    from custom_components.ai_plugin.ha_policy import ASSIST, POLICY_KEY  # noqa: PLC0415
    from custom_components.ai_plugin.tools.ha_llm import HassToolSource  # noqa: PLC0415

    policy = {"status": "active", "api": ASSIST, "read_only": read_only}
    entry = SimpleNamespace(entry_id="harness", options={POLICY_KEY: policy})
    return HassToolSource(world.hass, entry)


def tool_named(tools: Any, base_name: str) -> str:
    """The listed name of a built-in Assist tool, whatever the core's naming.

    2026.11 lists intent tools as ``intent__HassTurnOn``; 2025.7 as
    ``HassTurnOn``. Matches exactly one tool so a rename is a loud failure.
    """
    matches = [t.name for t in tools if t.name in (base_name, f"intent__{base_name}")]
    assert len(matches) == 1, (base_name, [t.name for t in tools])
    return matches[0]


async def start_world(config_dir: str) -> World:
    hass = core.HomeAssistant(config_dir)
    hass.config.skip_pip = True
    hass.config.config_dir = config_dir
    loader.async_setup(hass)
    hass.config_entries = config_entries.ConfigEntries(hass, {})
    await hass.config_entries.async_initialize()
    # Feature-detect rather than parse versions: 2026 needs an explicit device
    # registry setup and offers ``load_empty``; 2025.7 creates the registry on
    # demand and loads from the (empty) per-test config directory instead.
    if hasattr(dr, "async_setup"):
        dr.async_setup(hass)
    for module in (ar, dr, er, fr, lr, cr, ir):
        if "load_empty" in inspect.signature(module.async_load).parameters:
            await module.async_load(hass, load_empty=True)
        else:
            await module.async_load(hass)
    hass.auth = await auth_manager_from_config(hass, [], [])
    hass.set_state(core.CoreState.running)
    for domain in ("homeassistant", "llm", "light", "intent"):
        if domain == "llm" and not _has_integration("llm"):
            continue  # 2025.7 keeps ``llm`` as a helper only, not a component
        assert await async_setup_component(hass, domain, {}), domain
    admin = await hass.auth.async_create_user("Admin", group_ids=[ADMIN_GROUP])
    member = await hass.auth.async_create_user("Member", group_ids=[USER_GROUP])
    read_only = await hass.auth.async_create_user("Guest", group_ids=[READ_ONLY_GROUP])
    entity = RecordingLight("Kitchen", "kitchen-light")
    await hass.data[light.DATA_COMPONENT].async_add_entities([entity])
    await hass.async_block_till_done()
    assert hass.states.get("light.kitchen") is not None
    return World(hass, admin, member, read_only, entity)


async def stop_world(world: World) -> None:
    await world.hass.async_stop(force=True)
