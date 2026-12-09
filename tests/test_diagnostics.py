"""Tests for Hermes Conversation diagnostics."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.hermes_conversation.const import DEFAULT_INSTRUCTIONS

from .fake_hermes import API_KEY


async def test_diagnostics_redact_api_key_and_instructions(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, setup_entry: MockConfigEntry
) -> None:
    """Neither the API key nor the instructions (free text about the household) appear; the rest does."""
    diag = await get_diagnostics_for_config_entry(hass, hass_client, setup_entry)
    assert API_KEY not in str(diag)
    assert DEFAULT_INSTRUCTIONS not in str(diag)
    assert diag["data"]["api_key"] == "**REDACTED**"
    assert diag["data"]["model"] == "hermes-agent"
    assert diag["title"] == "hermes-agent"
    assert diag["version"] == 2
    (agent,) = diag["agents"]
    assert agent["title"] == "hermes-agent"
    assert agent["settings"]["instructions"] == "**REDACTED**"
    assert agent["settings"]["speak_progress"] is True


async def test_diagnostics_hide_credentials_in_an_old_url(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, setup_entry: MockConfigEntry
) -> None:
    """A URL stored with user:password@ (possible before the flow refused them) is shown without them."""
    url = setup_entry.data["url"].replace("http://", "http://user:hunter2@")
    hass.config_entries.async_update_entry(setup_entry, data={**setup_entry.data, "url": url})
    await hass.async_block_till_done()
    diag = await get_diagnostics_for_config_entry(hass, hass_client, setup_entry)
    assert "hunter2" not in str(diag)
    assert diag["data"]["url"] == url.replace("user:hunter2@", "")
