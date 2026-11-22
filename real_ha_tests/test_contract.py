"""Contracts against installed Home Assistant, isolated from tests/conftest.py."""

import importlib.metadata
from pathlib import Path
import sys

import homeassistant
from homeassistant.core import Context
from homeassistant.helpers import llm

from custom_components.ai_plugin.tools.ha_llm import llm_context, tool_schema
from real_ha_tests.ha_harness import EXPECTED_VERSION


def test_real_home_assistant_is_loaded():
    assert homeassistant.__file__
    assert Path(homeassistant.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
    assert importlib.metadata.version("homeassistant") == EXPECTED_VERSION
    assert "tests.conftest" not in sys.modules


def test_llm_context_uses_real_core():
    context = llm_context(device_id="device", user_id="user")
    assert isinstance(context, llm.LLMContext)
    assert isinstance(context.context, Context)
    assert context.context.user_id == "user"
    assert context.device_id == "device"


def test_real_tool_schema_conversion():
    import voluptuous as vol

    class Tool:
        name = "example"
        description = "Example"
        parameters = vol.Schema({vol.Required("name"): str})

    schema = tool_schema(Tool(), None)
    assert schema.input_schema["required"] == ["name"]
    assert schema.input_schema["properties"]["name"]["type"] == "string"
