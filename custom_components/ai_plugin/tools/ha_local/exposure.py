"""Optional Home Assistant APIs this tool set degrades without.

Both imports are version-dependent. Entity exposure checks fail closed if
the exposure API is unavailable; the timer key has a well-known fallback.
"""

from __future__ import annotations


try:
    from homeassistant.components.homeassistant.exposed_entities import (
        async_should_expose as _ha_should_expose,
    )
    _EXPOSURE_API_AVAILABLE = True
except ImportError:
    _ha_should_expose = None  # type: ignore[assignment]
    _EXPOSURE_API_AVAILABLE = False

try:
    from homeassistant.components.intent.const import TIMER_DATA as _TIMER_DATA_KEY
except ImportError:
    _TIMER_DATA_KEY = "intent.timer"  # type: ignore[assignment]
