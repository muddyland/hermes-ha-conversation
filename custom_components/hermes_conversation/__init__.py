"""The Hermes Conversation integration: a Hermes Agent profile as an Assist conversation agent."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, CONF_URL, CONF_VERIFY_SSL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import HermesAuthError, HermesClient, HermesConnectionError, HermesResponseError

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
        await client.async_get_models()
    except HermesAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except HermesConnectionError as err:
        raise ConfigEntryNotReady(str(err)) from err
    except HermesResponseError as err:
        raise ConfigEntryError(str(err)) from err

    entry.runtime_data = client
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: HermesConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
