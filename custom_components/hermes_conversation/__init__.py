"""The Hermes Conversation integration: a Hermes Agent profile as an Assist conversation agent."""

from __future__ import annotations

from types import MappingProxyType

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import CONF_API_KEY, CONF_MODEL, CONF_URL, CONF_VERIFY_SSL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import HermesAuthError, HermesClient, HermesConnectionError, HermesResponseError
from .const import DEFAULT_OPTIONS, DOMAIN, LOGGER, SUBENTRY_CONVERSATION

PLATFORMS = (Platform.CONVERSATION,)

type HermesConfigEntry = ConfigEntry[HermesClient]


async def async_setup_entry(hass: HomeAssistant, entry: HermesConfigEntry) -> None:
    """Set up Hermes Conversation from a config entry."""
    verify_ssl = entry.data.get(CONF_VERIFY_SSL, True)
    client = HermesClient(
        async_get_clientsession(hass, verify_ssl=verify_ssl),
        entry.data[CONF_URL],
        entry.data[CONF_API_KEY],
        verify_ssl=verify_ssl,
    )
    try:
        models = await client.async_get_models()
    except HermesAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except HermesConnectionError as err:
        raise ConfigEntryNotReady(str(err)) from err
    except HermesResponseError as err:
        raise ConfigEntryError(str(err)) from err

    # The model id is the profile's name. If the profile was renamed, follow it rather than failing each turn.
    if models and entry.data.get(CONF_MODEL) not in models:
        LOGGER.info("Hermes at %s now serves model %s; using it", client.display_url, models[0])
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_MODEL: models[0]})

    entry.runtime_data = client
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Agents are added, changed and removed as subentries; reload so the entities follow.
    entry.async_on_unload(entry.add_update_listener(_async_reload_on_update))


async def _async_reload_on_update(hass: HomeAssistant, entry: HermesConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: HermesConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_migrate_entry(hass: HomeAssistant, entry: HermesConfigEntry) -> None:
    """Migrate a config entry to the current version.

    Version 1 held one agent, with its settings in the entry's options. Version 2 holds any number of
    agents as subentries. The existing agent becomes the first subentry and keeps its entity id, so
    voice assistants that use it are not affected.
    """
    if entry.version == 1:
        subentry = ConfigSubentry(
            data=MappingProxyType({**DEFAULT_OPTIONS, **entry.options}),
            subentry_type=SUBENTRY_CONVERSATION,
            title=entry.title,
            unique_id=None,
        )
        hass.config_entries.async_add_subentry(entry, subentry)

        entity_registry = er.async_get(hass)
        if entity_id := entity_registry.async_get_entity_id("conversation", DOMAIN, entry.entry_id):
            entity_registry.async_update_entity(
                entity_id, config_subentry_id=subentry.subentry_id, new_unique_id=subentry.subentry_id
            )
        device_registry = dr.async_get(hass)
        if device := device_registry.async_get_device_by_identifier((DOMAIN, entry.entry_id), entry.entry_id):
            device_registry.async_update_device(
                device.id,
                new_identifiers={(DOMAIN, subentry.subentry_id)},
                new_config_subentry_id=subentry.subentry_id,
            )
        hass.config_entries.async_update_entry(entry, options={}, version=2)
        LOGGER.info("Migrated Hermes Conversation entry %s to version 2", entry.title)
