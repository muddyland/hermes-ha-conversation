"""Tests for Hermes Conversation diagnostics."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from .fake_hermes import API_KEY


async def test_diagnostics_redact_api_key(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, setup_entry: MockConfigEntry
) -> None:
    """The API key never appears in diagnostics; the rest of the entry does."""
    diag = await get_diagnostics_for_config_entry(hass, hass_client, setup_entry)
    assert API_KEY not in str(diag)
    assert diag["data"]["api_key"] == "**REDACTED**"
    assert diag["data"]["model"] == "hermes-agent"
    assert diag["options"]["speak_progress"] is True
    assert diag["title"] == "hermes-agent"
