"""Tests for setting up and unloading the Hermes Conversation integration."""

from __future__ import annotations

import pytest
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hermes_conversation.api import HermesClient
from custom_components.hermes_conversation.const import DOMAIN

from .fake_hermes import FakeHermes

ENTITY_ID = "conversation.hermes_agent"


async def test_setup_and_unload(hass: HomeAssistant, fake: FakeHermes, config_entry: MockConfigEntry) -> None:
    """Setup checks /models, stores the client and adds the conversation entity; unload removes it."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert isinstance(config_entry.runtime_data, HermesClient)
    assert config_entry.runtime_data.url == fake.url
    assert hass.states.get(ENTITY_ID) is not None
    assert er.async_get(hass).async_get(ENTITY_ID).unique_id == config_entry.entry_id

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize(
    ("models_status", "state"),
    [
        (503, ConfigEntryState.SETUP_RETRY),
        (404, ConfigEntryState.SETUP_ERROR),
    ],
)
async def test_setup_errors(
    hass: HomeAssistant, fake: FakeHermes, config_entry: MockConfigEntry, models_status: int, state: ConfigEntryState
) -> None:
    """Hermes being down means retry later; a non-Hermes answer is a setup error."""
    fake.models_status = models_status
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is state


async def test_setup_auth_failure_starts_reauth(
    hass: HomeAssistant, fake: FakeHermes, config_entry: MockConfigEntry
) -> None:
    """A rejected key fails setup and starts a reauth flow."""
    hass.config_entries.async_update_entry(config_entry, data={**config_entry.data, "api_key": "revoked"})
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


async def test_options_update_reloads(hass: HomeAssistant, fake: FakeHermes, setup_entry: MockConfigEntry) -> None:
    """Saving options reloads the entry so the entity picks them up."""
    result = await hass.config_entries.options.async_init(setup_entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"instructions": "x", "timeout": 60, "conversation_prefix": "ha", "speak_progress": False},
    )
    await hass.async_block_till_done()
    assert setup_entry.state is ConfigEntryState.LOADED
    assert len(fake.headers) == 2  # /models was called again by the reload
