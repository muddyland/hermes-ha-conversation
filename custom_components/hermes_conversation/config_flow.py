"""Config flow for the Hermes Conversation integration."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, override

import probatio
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.const import CONF_API_KEY, CONF_MODEL, CONF_URL, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import HermesAuthError, HermesClient, HermesConnectionError, HermesResponseError, normalize_url
from .const import (
    CONF_CONVERSATION_PREFIX,
    CONF_INSTRUCTIONS,
    CONF_SEND_CONTEXT,
    CONF_SPEAK_PROGRESS,
    CONF_TIMEOUT,
    DEFAULT_MODEL,
    DEFAULT_OPTIONS,
    DEFAULT_TITLE,
    DOMAIN,
    LOGGER,
    MAX_TIMEOUT,
    MIN_TIMEOUT,
)

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_URL): TextSelector(TextSelectorConfig(type=TextSelectorType.URL)),
        probatio.Required(probatio.Secret(CONF_API_KEY)): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
        probatio.Required(CONF_VERIFY_SSL, default=True): BooleanSelector(),
    }
)

STEP_REAUTH_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(probatio.Secret(CONF_API_KEY)): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
    }
)


async def _async_validate(
    hass: HomeAssistant, url: str, api_key: str, verify_ssl: bool
) -> tuple[dict[str, str], list[str]]:
    """Check URL and key with ``GET {url}/models``; return (errors, model ids)."""
    client = HermesClient(async_get_clientsession(hass, verify_ssl=verify_ssl), url, api_key, verify_ssl=verify_ssl)
    try:
        return {}, await client.async_get_models()
    except HermesAuthError:
        return {"base": "invalid_auth"}, []
    except HermesConnectionError as err:
        LOGGER.debug("Cannot connect to Hermes at %s: %s", url, err)
        return {"base": "cannot_connect"}, []
    except HermesResponseError as err:
        LOGGER.warning("Unexpected answer from Hermes at %s: %s", url, err)
        return {"base": "unknown"}, []
    except Exception:
        LOGGER.exception("Unexpected exception validating Hermes at %s", url)
        return {"base": "unknown"}, []


class HermesConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Hermes Conversation."""

    VERSION = 1

    @override
    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the API server URL and key."""
        errors: dict[str, str] = {}
        if user_input is not None:
            api_key = user_input[CONF_API_KEY].strip()
            verify_ssl = user_input.get(CONF_VERIFY_SSL, True)
            try:
                url = normalize_url(cv.url(user_input[CONF_URL].strip()))
            except probatio.Invalid:
                errors["base"] = "invalid_url"
            else:
                await self.async_set_unique_id(url)
                self._abort_if_unique_id_configured()
                errors, models = await _async_validate(self.hass, url, api_key, verify_ssl)
                if not errors:
                    return self.async_create_entry(
                        title=models[0] if models else DEFAULT_TITLE,
                        data={
                            CONF_URL: url,
                            CONF_API_KEY: api_key,
                            CONF_VERIFY_SSL: verify_ssl,
                            CONF_MODEL: models[0] if models else DEFAULT_MODEL,
                        },
                        options=DEFAULT_OPTIONS,
                    )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(STEP_USER_DATA_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Start reauthentication after Hermes rejected the key."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for a new API key."""
        reauth_entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            api_key = user_input[CONF_API_KEY].strip()
            errors, _ = await _async_validate(
                self.hass, reauth_entry.data[CONF_URL], api_key, reauth_entry.data.get(CONF_VERIFY_SSL, True)
            )
            if not errors:
                return self.async_update_reload_and_abort(reauth_entry, data_updates={CONF_API_KEY: api_key})
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=STEP_REAUTH_DATA_SCHEMA,
            errors=errors,
            description_placeholders={"url": reauth_entry.data[CONF_URL]},
        )

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: ConfigEntry) -> HermesOptionsFlow:
        """Return the options flow."""
        return HermesOptionsFlow()


class HermesOptionsFlow(OptionsFlowWithReload):
    """Voice reply options."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            user_input[CONF_TIMEOUT] = int(user_input[CONF_TIMEOUT])
            user_input.setdefault(CONF_INSTRUCTIONS, "")  # cleared field: no extra instructions
            return self.async_create_entry(data=user_input)

        options = {**DEFAULT_OPTIONS, **self.config_entry.options}
        schema = probatio.Schema(
            {
                probatio.Optional(CONF_INSTRUCTIONS, default=options[CONF_INSTRUCTIONS]): TextSelector(
                    TextSelectorConfig(multiline=True)
                ),
                probatio.Required(CONF_SPEAK_PROGRESS, default=options[CONF_SPEAK_PROGRESS]): BooleanSelector(),
                probatio.Required(CONF_SEND_CONTEXT, default=options[CONF_SEND_CONTEXT]): BooleanSelector(),
                probatio.Required(CONF_TIMEOUT, default=options[CONF_TIMEOUT]): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_TIMEOUT, max=MAX_TIMEOUT, step=1, unit_of_measurement="s", mode=NumberSelectorMode.BOX
                    )
                ),
                probatio.Required(CONF_CONVERSATION_PREFIX, default=options[CONF_CONVERSATION_PREFIX]): TextSelector(),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
