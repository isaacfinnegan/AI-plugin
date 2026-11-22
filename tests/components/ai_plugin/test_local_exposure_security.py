"""Security regression tests for local entity exposure."""

from unittest.mock import MagicMock

import pytest

from custom_components.ai_plugin.tools.ha_local import exposure
from custom_components.ai_plugin.tools.ha_local.core import HALocalToolRegistry


def test_exposure_unavailable_fails_closed(monkeypatch):
    monkeypatch.setattr(exposure, "_EXPOSURE_API_AVAILABLE", False)
    assert not HALocalToolRegistry(MagicMock())._is_exposed("light.hidden")


def test_exposure_exception_fails_closed(monkeypatch):
    monkeypatch.setattr(exposure, "_EXPOSURE_API_AVAILABLE", True)
    monkeypatch.setattr(exposure, "_ha_should_expose", MagicMock(side_effect=RuntimeError))
    assert not HALocalToolRegistry(MagicMock())._is_exposed("light.hidden")


@pytest.mark.asyncio
async def test_model_cannot_disable_exposure_filter(monkeypatch):
    registry = HALocalToolRegistry(MagicMock())
    search = MagicMock(return_value="filtered")
    monkeypatch.setattr(registry, "_search_entities", search)
    assert await registry.call_tool("search_entities", {"query": "light", "exposed_only": False}) == "filtered"
    assert search.call_args.kwargs["exposed_only"] is True


@pytest.mark.asyncio
async def test_unexposed_entities_are_hidden_end_to_end(monkeypatch):
    """With the exposure API unavailable, discovery tools see nothing and
    no service call is made, even though the entity exists in the registry."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch

    monkeypatch.setattr(exposure, "_EXPOSURE_API_AVAILABLE", False)
    hass = MagicMock()
    hass.services.async_call = AsyncMock()
    ent = SimpleNamespace(entity_id="light.hidden", area_id="a1", device_id=None,
                          name="", original_name="", aliases=set(), disabled_by=None,
                          hidden_by=None)
    area = SimpleNamespace(id="a1", name="Kitchen", aliases=set())
    area_reg = MagicMock()
    area_reg.async_list_areas.return_value = [area]
    ent_reg = MagicMock()
    ent_reg.entities = {"light.hidden": ent}
    base = "custom_components.ai_plugin.tools.ha_local.lights"
    with patch(f"{base}.ar.async_get", return_value=area_reg), \
         patch(f"{base}.er.async_get", return_value=ent_reg), \
         patch(f"{base}.dr.async_get", return_value=MagicMock()):
        out = await HALocalToolRegistry(hass).call_tool(
            "set_area_state", {"area": "kitchen", "domain": "light", "action": "turn_off"}
        )
    assert "No exposed light" in out
    hass.services.async_call.assert_not_called()
