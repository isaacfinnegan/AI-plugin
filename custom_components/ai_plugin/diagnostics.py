"""Privacy-preserving config entry diagnostics.

Only explicitly selected booleans and component-presence indicators are
exported. Presence does not imply operational health. Conversation history,
configuration values, identifiers and exception details are never exported.
"""

from __future__ import annotations

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant

from .const import (
    CONF_DIARY_ENABLED,
    CONF_MEMORY_ENABLED,
    CONF_VOICE_ID_ENABLED,
    CONF_WEB_SEARCH_ENABLED,
    DEFAULT_DIARY_ENABLED,
    DEFAULT_MEMORY_ENABLED,
    DEFAULT_VOICE_ID_ENABLED,
    DOMAIN,
)

# Defense in depth only: arbitrary data is never passed to the redactor.
_REDACT_KEYS = {"api_key", "token", "password", "secret", "system_prompt"}
_COMPONENTS = ("mcp", "memory", "ha_local", "voice_id", "scheduler", "diary", "history")
_FEATURES = {
    CONF_DIARY_ENABLED: DEFAULT_DIARY_ENABLED,
    CONF_MEMORY_ENABLED: DEFAULT_MEMORY_ENABLED,
    CONF_VOICE_ID_ENABLED: DEFAULT_VOICE_ID_ENABLED,
    CONF_WEB_SEARCH_ENABLED: False,
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict:
    """Return a fixed allowlist, including for unloaded or partial entries."""
    options = entry.options
    features = {}
    for key, default in _FEATURES.items():
        value = options.get(key, default)
        # Do not serialize malformed/free-text option values.
        features[key] = value if type(value) is bool else None

    domain_data = hass.data.get(DOMAIN)
    entry_data = domain_data.get(entry.entry_id) if isinstance(domain_data, dict) else None
    loaded = isinstance(entry_data, dict)
    components = {
        key: entry_data.get(key) is not None if isinstance(entry_data, dict) else False
        for key in _COMPONENTS
    }
    result = {
        "home_assistant_version": HA_VERSION,
        "features": features,
        "runtime": {
            "entry_data_present": loaded,
            "components_present": components,
            "component_count": sum(components.values()),
        },
    }
    return async_redact_data(result, _REDACT_KEYS)
