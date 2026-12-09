"""Diagnostics support for Hermes Conversation."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import HomeAssistant

from . import HermesConfigEntry
from .api import redact_url
from .const import CONF_INSTRUCTIONS

# Instructions are free text and tend to hold household details; the download is made to be shared.
TO_REDACT = {CONF_API_KEY, CONF_INSTRUCTIONS}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: HermesConfigEntry) -> dict[str, Any]:
    """Return diagnostics for a config entry, without the API key, URL credentials or instructions."""
    data = async_redact_data(dict(entry.data), TO_REDACT)
    if isinstance(data.get(CONF_URL), str):
        data[CONF_URL] = redact_url(data[CONF_URL])
    return {
        "title": entry.title,
        "state": entry.state.value,
        "version": entry.version,
        "data": data,
        "agents": [
            {
                "title": subentry.title,
                "type": subentry.subentry_type,
                "settings": async_redact_data(dict(subentry.data), TO_REDACT),
            }
            for subentry in entry.subentries.values()
        ],
    }
