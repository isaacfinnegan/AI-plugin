"""Exercise policy repair through HA's authenticated options HTTP endpoints."""

from types import MappingProxyType

import pytest
from aiohttp.test_utils import TestClient, TestServer
from homeassistant.config_entries import ConfigEntry
from homeassistant.components.config.config_entries import (
    OptionManagerFlowIndexView,
    OptionManagerFlowResourceView,
)
from homeassistant.helpers import frame

from custom_components.ai_plugin.const import DOMAIN
from custom_components.ai_plugin.ha_policy import DEFAULT, POLICY_KEY, REVIEW
from real_ha_tests.ha_harness import start_world, stop_world


@pytest.mark.asyncio
async def test_admin_options_http_save_and_reload(tmp_path):
    world = await start_world(str(tmp_path))
    hass = world.hass
    client = None
    try:
        frame.async_setup(hass)
        entry = ConfigEntry(
            domain=DOMAIN, title="Policy", data={},
            options={"memory_enabled": False, "diary_enabled": False, "unrelated": "kept", POLICY_KEY: dict(REVIEW)},
            source="user", unique_id="policy-http", version=2, minor_version=1,
            discovery_keys=MappingProxyType({}), subentries_data=None,
        )
        await hass.config_entries.async_add(entry)
        await hass.async_block_till_done()
        from homeassistant.components.http.auth import async_setup_auth

        await async_setup_auth(hass, hass.http.app)
        hass.http.register_view(OptionManagerFlowIndexView(hass.config_entries.options))
        hass.http.register_view(OptionManagerFlowResourceView(hass.config_entries.options))
        original_runtime = hass.data[DOMAIN][entry.entry_id]
        client = TestClient(TestServer(hass.http.app))
        await client.start_server()
        admin = await hass.auth.async_create_refresh_token(world.admin, client_id="http://localhost/")
        member = await hass.auth.async_create_refresh_token(world.member, client_id="http://localhost/")
        admin_headers = {"Authorization": f"Bearer {hass.auth.async_create_access_token(admin)}"}
        member_headers = {"Authorization": f"Bearer {hass.auth.async_create_access_token(member)}"}
        assert hass.auth.async_validate_access_token(member_headers["Authorization"].split()[1]) is not None
        path = "/api/config/config_entries/options/flow"
        response = await client.post(path, json={"handler": entry.entry_id}, headers=member_headers)
        assert response.status in (401, 403)
        response = await client.post(path, json={"handler": entry.entry_id}, headers=admin_headers)
        assert response.status == 200
        flow = await response.json()
        response = await client.post(f"{path}/{flow['flow_id']}", json={"next_step_id": "ha_api_policy"}, headers=admin_headers)
        assert response.status == 200
        result = await response.json()
        assert result["type"] == "form" and result["step_id"] == "ha_api_policy", result
        response = await client.post(f"{path}/{flow['flow_id']}", json={"api": "assist", "read_only": True, "confirm": False}, headers=admin_headers)
        assert response.status == 200
        result = await response.json()
        assert result["type"] == "form" and result["errors"]["base"] == "ha_policy_invalid"
        assert entry.options[POLICY_KEY] == REVIEW
        response = await client.post(f"{path}/{flow['flow_id']}", json={"api": "assist", "read_only": True, "confirm": True}, headers=admin_headers)
        assert response.status == 200
        assert (await response.json())["type"] == "create_entry"
        await hass.async_block_till_done()
        assert entry.options[POLICY_KEY] == {**DEFAULT, "read_only": True}
        assert entry.options["unrelated"] == "kept"
        assert hass.data[DOMAIN][entry.entry_id] is not original_runtime
    finally:
        if client is not None:
            await client.close()
        await stop_world(world)
