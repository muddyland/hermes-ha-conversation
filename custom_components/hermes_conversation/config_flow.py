"""Config flow for the Hermes Conversation integration."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, override

import probatio
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_API_KEY, CONF_MODEL, CONF_NAME, CONF_URL, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    HermesAuthError,
    HermesClient,
    HermesConnectionError,
    HermesResponseError,
    is_plain_http_to_network,
    normalize_url,
    redact_url,
    url_has_credentials,
)
from .const import (
    CONF_CONTROL_HOME,
    CONF_CONVERSATION_PREFIX,
    CONF_CONVERSATION_SCOPE,
    CONF_INSTRUCTIONS,
    CONF_SEND_CONTEXT,
    CONF_SPEAK_PROGRESS,
    CONF_STRIP_MARKDOWN,
    CONF_TIMEOUT,
    CONF_TOOL_DETAILS,
    CONVERSATION_SCOPES,
    DEFAULT_MODEL,
    DEFAULT_OPTIONS,
    DEFAULT_SPEECH,
    DEFAULT_TITLE,
    DOMAIN,
    LOGGER,
    MAX_TIMEOUT,
    MIN_TIMEOUT,
    SUBENTRY_CONVERSATION,
)

SECTION_ADVANCED = "advanced"
SECTION_SPEECH = "spoken_errors"

_URL = TextSelector(TextSelectorConfig(type=TextSelectorType.URL))
_PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_URL): _URL,
        probatio.Required(probatio.Secret(CONF_API_KEY)): _PASSWORD,
        probatio.Required(CONF_VERIFY_SSL, default=True): BooleanSelector(),
    }
)

# Reconfigure: the key field may stay empty to keep the stored key.
STEP_RECONFIGURE_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_URL): _URL,
        probatio.Optional(probatio.Secret(CONF_API_KEY)): _PASSWORD,
        probatio.Required(CONF_VERIFY_SSL, default=True): BooleanSelector(),
    }
)

STEP_REAUTH_DATA_SCHEMA = probatio.Schema({probatio.Required(probatio.Secret(CONF_API_KEY)): _PASSWORD})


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
        LOGGER.debug("Cannot connect to Hermes at %s: %s", client.display_url, err)
        return {"base": "cannot_connect"}, []
    except HermesResponseError as err:
        LOGGER.warning("Unexpected answer from Hermes at %s: %s", client.display_url, err)
        return {"base": "unknown"}, []
    except Exception:
        LOGGER.exception("Unexpected exception validating Hermes at %s", client.display_url)
        return {"base": "unknown"}, []


def _parse_url(raw: str) -> tuple[str | None, str | None]:
    """Return (normalized url, None) or (None, error key)."""
    try:
        url = normalize_url(cv.url(raw.strip()))
    except probatio.Invalid:
        return None, "invalid_url"
    if url_has_credentials(url):
        # They would be stored as the entry's unique id and show up in logs; the API key is the credential.
        return None, "url_credentials"
    return url, None


class HermesConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Hermes Conversation."""

    VERSION = 2

    def __init__(self) -> None:
        """Initialize the flow."""
        self._data: dict[str, Any] = {}  # validated connection data, waiting for the plain-http confirmation
        self._title = DEFAULT_TITLE

    async def _async_check(
        self, url_input: str, api_key: str, verify_ssl: bool
    ) -> tuple[dict[str, str], dict[str, Any] | None]:
        """Validate what the user entered; return (errors, connection data)."""
        url, error = _parse_url(url_input)
        if url is None:
            return {"base": error or "invalid_url"}, None
        await self.async_set_unique_id(url)
        if self.source == SOURCE_RECONFIGURE:
            entry = self._get_reconfigure_entry()
            if any(other.unique_id == url for other in self._async_current_entries() if other is not entry):
                return {"base": "already_configured"}, None
        else:
            self._abort_if_unique_id_configured()
        errors, models = await _async_validate(self.hass, url, api_key, verify_ssl)
        if errors:
            return errors, None
        # The model id is the profile's name; an empty list leaves the default name and model.
        self._title = models[0] if models else DEFAULT_TITLE
        return {}, {
            CONF_URL: url,
            CONF_API_KEY: api_key,
            CONF_VERIFY_SSL: verify_ssl,
            CONF_MODEL: models[0] if models else DEFAULT_MODEL,
        }

    async def _async_finish_or_confirm(self, data: dict[str, Any]) -> ConfigFlowResult:
        self._data = data
        if is_plain_http_to_network(data[CONF_URL]):
            return await self.async_step_insecure()
        return self._async_finish()

    def _async_finish(self) -> ConfigFlowResult:
        data = self._data
        if self.source == SOURCE_RECONFIGURE:
            entry = self._get_reconfigure_entry()
            # The update listener reloads a loaded entry when its data changes; otherwise reload here.
            reload = dict(entry.data) == data or not entry.update_listeners
            result = self.async_update_and_abort(entry, unique_id=data[CONF_URL], data=data)
            if reload:
                self.hass.config_entries.async_schedule_reload(entry.entry_id)
            return result
        title = self._title
        return self.async_create_entry(
            title=title,
            data=data,
            subentries=[
                {
                    "subentry_type": SUBENTRY_CONVERSATION,
                    "data": dict(DEFAULT_OPTIONS),
                    "title": title,
                    "unique_id": None,
                }
            ],
        )

    @override
    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the API server URL and key."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors, data = await self._async_check(
                user_input[CONF_URL], user_input[CONF_API_KEY].strip(), user_input.get(CONF_VERIFY_SSL, True)
            )
            if data is not None:
                return await self._async_finish_or_confirm(data)
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(STEP_USER_DATA_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_insecure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Confirm an ``http://`` URL to another machine: the key and every sentence travel unencrypted."""
        if user_input is not None:
            return self._async_finish()
        return self.async_show_form(
            step_id="insecure",
            data_schema=probatio.Schema({}),
            description_placeholders={"url": redact_url(self._data[CONF_URL])},
        )

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Change the URL, the key or certificate checking of an existing entry."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            api_key = (user_input.get(CONF_API_KEY) or "").strip() or entry.data[CONF_API_KEY]
            errors, data = await self._async_check(user_input[CONF_URL], api_key, user_input.get(CONF_VERIFY_SSL, True))
            if data is not None:
                return await self._async_finish_or_confirm(data)
        suggested = user_input or {
            CONF_URL: entry.data[CONF_URL],
            CONF_VERIFY_SSL: entry.data.get(CONF_VERIFY_SSL, True),
        }
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(STEP_RECONFIGURE_DATA_SCHEMA, suggested),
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
                # The update listener reloads a loaded entry when its data changes; otherwise reload here.
                reload = reauth_entry.data.get(CONF_API_KEY) == api_key or not reauth_entry.update_listeners
                result = self.async_update_and_abort(reauth_entry, data_updates={CONF_API_KEY: api_key})
                if reload:
                    self.hass.config_entries.async_schedule_reload(reauth_entry.entry_id)
                return result
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=STEP_REAUTH_DATA_SCHEMA,
            errors=errors,
            description_placeholders={"url": redact_url(reauth_entry.data[CONF_URL])},
        )

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(cls, config_entry: ConfigEntry) -> dict[str, type[ConfigSubentryFlow]]:
        """Agents are subentries: one profile can serve several, each with its own settings."""
        return {SUBENTRY_CONVERSATION: HermesAgentSubentryFlow}


def _agent_schema() -> probatio.Schema:
    """The settings form of one agent. Values are filled in as suggested values."""
    return probatio.Schema(
        {
            probatio.Required(CONF_NAME): TextSelector(),
            probatio.Optional(CONF_INSTRUCTIONS): TextSelector(TextSelectorConfig(multiline=True)),
            probatio.Required(CONF_SPEAK_PROGRESS): BooleanSelector(),
            probatio.Required(CONF_STRIP_MARKDOWN): BooleanSelector(),
            probatio.Required(CONF_SEND_CONTEXT): BooleanSelector(),
            probatio.Required(CONF_CONTROL_HOME): BooleanSelector(),
            probatio.Required(CONF_CONVERSATION_SCOPE): SelectSelector(
                SelectSelectorConfig(
                    options=list(CONVERSATION_SCOPES),
                    translation_key=CONF_CONVERSATION_SCOPE,
                    mode=SelectSelectorMode.DROPDOWN,
                )
            ),
            probatio.Required(SECTION_ADVANCED): section(
                probatio.Schema(
                    {
                        probatio.Required(CONF_TIMEOUT): NumberSelector(
                            NumberSelectorConfig(
                                min=MIN_TIMEOUT,
                                max=MAX_TIMEOUT,
                                step=1,
                                unit_of_measurement="s",
                                mode=NumberSelectorMode.BOX,
                            )
                        ),
                        probatio.Required(CONF_CONVERSATION_PREFIX): TextSelector(),
                        probatio.Required(CONF_TOOL_DETAILS): BooleanSelector(),
                    }
                ),
                {"collapsed": True},
            ),
            probatio.Required(SECTION_SPEECH): section(
                probatio.Schema({probatio.Optional(key): TextSelector() for key in DEFAULT_SPEECH}),
                {"collapsed": True},
            ),
        }
    )


def _form_values(title: str, data: Mapping[str, Any]) -> dict[str, Any]:
    """Stored agent settings, laid out like the form (with its sections)."""
    options = {**DEFAULT_OPTIONS, **data}
    advanced = (CONF_TIMEOUT, CONF_CONVERSATION_PREFIX, CONF_TOOL_DETAILS)
    return {
        CONF_NAME: title,
        **{key: value for key, value in options.items() if key in DEFAULT_OPTIONS and key not in advanced},
        SECTION_ADVANCED: {key: options[key] for key in advanced},
        SECTION_SPEECH: {key: data.get(key) or default for key, default in DEFAULT_SPEECH.items()},
    }


def _stored_values(user_input: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    """Turn a submitted form into (title, agent settings)."""
    flat = {key: value for key, value in user_input.items() if key not in (SECTION_ADVANCED, SECTION_SPEECH)}
    flat.update(user_input.get(SECTION_ADVANCED) or {})
    title = str(flat.pop(CONF_NAME)).strip() or DEFAULT_TITLE
    data = {**DEFAULT_OPTIONS, **flat}
    data[CONF_INSTRUCTIONS] = flat.get(CONF_INSTRUCTIONS) or ""  # cleared field: no extra instructions
    data[CONF_TIMEOUT] = int(data[CONF_TIMEOUT])
    data[CONF_CONVERSATION_PREFIX] = (
        str(data[CONF_CONVERSATION_PREFIX]).strip() or DEFAULT_OPTIONS[CONF_CONVERSATION_PREFIX]
    )
    # Only sentences that differ from the default are stored, so later changes to the defaults still apply.
    for key, default in DEFAULT_SPEECH.items():
        sentence = str((user_input.get(SECTION_SPEECH) or {}).get(key) or "").strip()
        if sentence and sentence != default:
            data[key] = sentence
    return title, data


class HermesAgentSubentryFlow(ConfigSubentryFlow):
    """Add or change one conversation agent of a Hermes profile."""

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Add an agent."""
        return await self.async_step_init(user_input)

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Change an agent."""
        return await self.async_step_init(user_input)

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Show and store the agent's settings."""
        if user_input is not None:
            title, data = _stored_values(user_input)
            if self.source == SOURCE_USER:
                return self.async_create_entry(title=title, data=data)
            return self.async_update_and_abort(
                self._get_entry(), self._get_reconfigure_subentry(), title=title, data=data
            )
        if self.source == SOURCE_USER:
            values = _form_values(self._get_entry().title, {})
        else:
            subentry = self._get_reconfigure_subentry()
            values = _form_values(subentry.title, subentry.data)
        return self.async_show_form(
            step_id="init", data_schema=self.add_suggested_values_to_schema(_agent_schema(), values)
        )
