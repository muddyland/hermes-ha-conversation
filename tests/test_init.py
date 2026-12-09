"""Tests for setting up, unloading and migrating the Hermes Conversation integration."""

from __future__ import annotations

import pytest
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_API_KEY, CONF_MODEL, CONF_URL, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hermes_conversation.api import HermesClient
from custom_components.hermes_conversation.const import DEFAULT_OPTIONS, DOMAIN

from .conftest import AGENT_ID, update_agent
from .fake_hermes import API_KEY, FakeHermes

ENTITY_ID = "conversation.hermes_agent"


async def test_setup_and_unload(hass: HomeAssistant, fake: FakeHermes, config_entry: MockConfigEntry) -> None:
    """Setup checks /models, stores the client and adds the agent's conversation entity; unload removes it."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert isinstance(config_entry.runtime_data, HermesClient)
    assert config_entry.runtime_data.url == fake.url
    assert hass.states.get(ENTITY_ID) is not None
    entity = er.async_get(hass).async_get(ENTITY_ID)
    assert (entity.unique_id, entity.config_subentry_id) == (AGENT_ID, AGENT_ID)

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


async def test_setup_follows_a_renamed_profile(
    hass: HomeAssistant, fake: FakeHermes, config_entry: MockConfigEntry
) -> None:
    """The model id is the profile name: when the server no longer lists the stored one, the listed one is used."""
    fake.models = ["voice"]
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.data[CONF_MODEL] == "voice"
    assert config_entry.state is ConfigEntryState.LOADED
    assert len(fake.headers) == 1  # no reload loop: /models was asked once

    fake.models = []  # an empty list says nothing; keep what is stored
    await hass.config_entries.async_reload(config_entry.entry_id)
    assert config_entry.data[CONF_MODEL] == "voice"


async def test_changing_an_agent_reloads(hass: HomeAssistant, fake: FakeHermes, setup_entry: MockConfigEntry) -> None:
    """Saving an agent's settings reloads the entry so the entity picks them up."""
    update_agent(hass, setup_entry, timeout=60)
    await hass.async_block_till_done()
    assert setup_entry.state is ConfigEntryState.LOADED
    assert len(fake.headers) == 2  # /models was called again by the reload


async def test_removing_an_agent_removes_its_entity(
    hass: HomeAssistant, fake: FakeHermes, setup_entry: MockConfigEntry
) -> None:
    """An agent is a subentry; deleting it takes its entity and device along."""
    assert dr.async_get(hass).async_get_device_by_identifier((DOMAIN, AGENT_ID), setup_entry.entry_id) is not None
    hass.config_entries.async_remove_subentry(setup_entry, AGENT_ID)
    await hass.async_block_till_done()
    assert er.async_get(hass).async_get(ENTITY_ID) is None
    assert dr.async_get(hass).async_get_device_by_identifier((DOMAIN, AGENT_ID), setup_entry.entry_id) is None
    assert setup_entry.state is ConfigEntryState.LOADED


OLD_OPTIONS = {
    "instructions": "Talk like a pirate.",
    "timeout": 45,
    "conversation_prefix": "kitchen",
    "speak_progress": False,
}


async def test_version_1_entry_becomes_an_agent_and_keeps_its_entity(hass: HomeAssistant, fake: FakeHermes) -> None:
    """An entry from 0.2 (settings in options, entity keyed by entry id) is migrated in place.

    The entity id and the device stay, so voice assistants that use the agent keep working, and the settings
    move to the agent unchanged. Options that did not exist yet get their defaults.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="voice",
        unique_id=fake.url,
        version=1,
        data={CONF_URL: fake.url, CONF_API_KEY: API_KEY, CONF_VERIFY_SSL: True, CONF_MODEL: "hermes-agent"},
        options=OLD_OPTIONS,
    )
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
        name="voice",
        entry_type=dr.DeviceEntryType.SERVICE,
    )
    entity = er.async_get(hass).async_get_or_create(
        "conversation", DOMAIN, entry.entry_id, config_entry=entry, device_id=device.id, suggested_object_id="voice"
    )
    assert entity.entity_id == "conversation.voice"

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.version == 2 and entry.options == {}
    (subentry,) = entry.subentries.values()
    assert subentry.title == "voice"
    assert dict(subentry.data) == {**DEFAULT_OPTIONS, **OLD_OPTIONS}

    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert [(e.entity_id, e.unique_id, e.config_subentry_id, e.device_id) for e in entities] == [
        ("conversation.voice", subentry.subentry_id, subentry.subentry_id, device.id)
    ]
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert [(d.id, d.identifiers, d.config_entry_id, d.config_subentry_id) for d in devices] == [
        (device.id, {(DOMAIN, subentry.subentry_id)}, entry.entry_id, subentry.subentry_id)
    ]
    assert hass.states.get("conversation.voice") is not None

    await hass.config_entries.async_reload(entry.entry_id)  # migrating twice would add a second agent
    assert len(entry.subentries) == 1


async def test_entry_from_a_newer_release_is_not_loaded(hass: HomeAssistant, fake: FakeHermes) -> None:
    """After a downgrade the entry is left alone rather than guessed at."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id=fake.url, version=3, data={CONF_URL: fake.url})
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.MIGRATION_ERROR


async def test_reconfigure_and_reauth_reload_a_loaded_entry_once(
    hass: HomeAssistant, fake: FakeHermes, setup_entry: MockConfigEntry
) -> None:
    """Changed data reloads through the update listener; unchanged data is reloaded by the flow. Never twice."""
    result = await setup_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: fake.url, CONF_VERIFY_SSL: False}
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert setup_entry.state is ConfigEntryState.LOADED
    assert setup_entry.data[CONF_VERIFY_SSL] is False
    assert len(fake.headers) == 3  # setup, the flow's check, one reload

    result = await setup_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_API_KEY: API_KEY})
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert setup_entry.state is ConfigEntryState.LOADED
    assert len(fake.headers) == 5  # the flow's check, one reload
