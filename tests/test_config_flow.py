"""Tests for the Hermes Conversation config, reconfigure, reauth and agent (subentry) flows."""

from __future__ import annotations

from collections.abc import Generator
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.const import CONF_API_KEY, CONF_MODEL, CONF_NAME, CONF_URL, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hermes_conversation.const import (
    CONF_CONTROL_HOME,
    CONF_CONVERSATION_PREFIX,
    CONF_CONVERSATION_SCOPE,
    CONF_INSTRUCTIONS,
    CONF_SEND_CONTEXT,
    CONF_SPEAK_PROGRESS,
    CONF_STRIP_MARKDOWN,
    CONF_TIMEOUT,
    CONF_TOOL_DETAILS,
    DEFAULT_OPTIONS,
    DEFAULT_SPEECH,
    DOMAIN,
    SUBENTRY_CONVERSATION,
)

from .conftest import AGENT_ID, agent_subentry
from .fake_hermes import API_KEY, FakeHermes


@pytest.fixture(autouse=True)
def mock_setup_entry() -> Generator[AsyncMock]:
    """Keep the flow tests to the flow: don't set the created entry up."""
    with patch("custom_components.hermes_conversation.async_setup_entry", return_value=True) as mock:
        yield mock


async def _start(hass: HomeAssistant) -> dict:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}
    return result


async def test_user_flow_creates_entry_with_one_agent(hass: HomeAssistant, fake: FakeHermes) -> None:
    """A valid URL and key create an entry titled with the profile's model id, with a default agent."""
    fake.models = ["kitchen"]
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: f" {fake.url}/ ", CONF_API_KEY: f" {API_KEY} ", CONF_VERIFY_SSL: True}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "kitchen"
    assert result["data"] == {CONF_URL: fake.url, CONF_API_KEY: API_KEY, CONF_VERIFY_SSL: True, CONF_MODEL: "kitchen"}
    assert result["options"] == {}
    entry = result["result"]
    assert entry.unique_id == fake.url
    assert entry.version == 2
    (agent,) = entry.subentries.values()
    assert (agent.subentry_type, agent.title, dict(agent.data)) == (SUBENTRY_CONVERSATION, "kitchen", DEFAULT_OPTIONS)


async def test_user_flow_title_falls_back_to_hermes(hass: HomeAssistant, fake: FakeHermes) -> None:
    """With no models listed the title is "Hermes" and the default model id is used."""
    fake.models = []
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: fake.url, CONF_API_KEY: API_KEY, CONF_VERIFY_SSL: False}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Hermes"
    assert result["data"][CONF_MODEL] == "hermes-agent"
    assert result["data"][CONF_VERIFY_SSL] is False


@pytest.mark.parametrize(
    ("setup", "error"),
    [
        ({"key": "wrong"}, "invalid_auth"),
        ({"models_status": 503}, "cannot_connect"),
        ({"url": "http://127.0.0.1:9/v1"}, "cannot_connect"),
        ({"models_status": 404}, "unknown"),
        ({"url": "not a url"}, "invalid_url"),
        ({"url": "https://user:secret@hermes.lan/v1"}, "url_credentials"),
    ],
)
async def test_user_flow_errors_then_recovers(hass: HomeAssistant, fake: FakeHermes, setup: dict, error: str) -> None:
    """Errors are shown on the form; fixing the input then creates the entry."""
    fake.models_status = setup.get("models_status", 200)
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_URL: setup.get("url", fake.url), CONF_API_KEY: setup.get("key", API_KEY), CONF_VERIFY_SSL: True},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    fake.models_status = 200
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: fake.url, CONF_API_KEY: API_KEY, CONF_VERIFY_SSL: True}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_redirecting_server_is_an_error(hass: HomeAssistant, fake: FakeHermes, aiohttp_server) -> None:
    """A URL that redirects is refused, and the key is not sent on to the redirect target."""
    other = FakeHermes()
    other_server = await aiohttp_server(other.app())
    fake.redirect_to = str(other_server.make_url("/v1/models"))
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: fake.url, CONF_API_KEY: API_KEY, CONF_VERIFY_SSL: True}
    )
    assert result["errors"] == {"base": "unknown"}
    assert other.headers == []


async def test_user_flow_unexpected_exception(hass: HomeAssistant, fake: FakeHermes) -> None:
    """Any unexpected exception maps to "unknown"."""
    result = await _start(hass)
    with patch(
        "custom_components.hermes_conversation.config_flow.HermesClient.async_get_models",
        side_effect=RuntimeError("bug"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_URL: fake.url, CONF_API_KEY: API_KEY, CONF_VERIFY_SSL: True}
        )
    assert result["errors"] == {"base": "unknown"}


async def test_user_flow_already_configured(hass: HomeAssistant, fake: FakeHermes) -> None:
    """The same (normalized) URL can only be added once."""
    MockConfigEntry(domain=DOMAIN, unique_id=fake.url, version=2, data={CONF_URL: fake.url}).add_to_hass(hass)
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: fake.url + "/", CONF_API_KEY: API_KEY, CONF_VERIFY_SSL: True}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_plain_http_to_another_machine_asks_for_confirmation(hass: HomeAssistant, fake: FakeHermes) -> None:
    """http:// to a host that is not this machine: the user is told the key travels unencrypted first.

    The fake server only listens on 127.0.0.1, so the connection check is patched for the LAN address.
    """
    result = await _start(hass)
    with patch(
        "custom_components.hermes_conversation.config_flow.HermesClient.async_get_models", return_value=["voice"]
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_URL: "http://192.168.1.10:8642/v1", CONF_API_KEY: API_KEY, CONF_VERIFY_SSL: True}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "insecure"
    assert result["description_placeholders"] == {"url": "http://192.168.1.10:8642/v1"}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_URL] == "http://192.168.1.10:8642/v1"


def _entry(fake: FakeHermes, **data) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="hermes-agent",
        unique_id=fake.url,
        version=2,
        data={CONF_URL: fake.url, CONF_API_KEY: "old-key", CONF_VERIFY_SSL: True, CONF_MODEL: "hermes-agent", **data},
        subentries_data=[agent_subentry()],
    )


async def test_reauth_flow(hass: HomeAssistant, fake: FakeHermes) -> None:
    """Reauth checks the new key against /models and updates the entry."""
    entry = _entry(fake)
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_API_KEY: "still-wrong"})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_API_KEY: API_KEY})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_API_KEY] == API_KEY


async def test_reconfigure_flow_changes_the_connection_and_keeps_the_key(
    hass: HomeAssistant, fake: FakeHermes, aiohttp_server
) -> None:
    """A new URL is checked and stored with the model it serves; an empty key field keeps the stored key."""
    entry = _entry(fake, **{CONF_API_KEY: API_KEY})
    entry.add_to_hass(hass)
    moved = FakeHermes(models=["voice"])
    moved_url = str((await aiohttp_server(moved.app())).make_url("/v1"))

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: "https://user:pw@hermes.lan/v1", CONF_VERIFY_SSL: True}
    )
    assert result["errors"] == {"base": "url_credentials"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: moved_url, CONF_VERIFY_SSL: False}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert dict(entry.data) == {CONF_URL: moved_url, CONF_API_KEY: API_KEY, CONF_VERIFY_SSL: False, CONF_MODEL: "voice"}
    assert entry.unique_id == moved_url
    assert list(entry.subentries) == [AGENT_ID]  # the agents are kept
    assert moved.headers[0]["Authorization"] == f"Bearer {API_KEY}"


async def test_reconfigure_flow_takes_a_new_key_and_refuses_another_entrys_url(
    hass: HomeAssistant, fake: FakeHermes, aiohttp_server
) -> None:
    """The same URL may be kept (to change only the key); a URL that another entry uses is refused."""
    entry = _entry(fake)
    entry.add_to_hass(hass)
    other_url = str((await aiohttp_server(FakeHermes().app())).make_url("/v1"))
    MockConfigEntry(domain=DOMAIN, unique_id=other_url, version=2, data={CONF_URL: other_url}).add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: other_url, CONF_API_KEY: API_KEY, CONF_VERIFY_SSL: True}
    )
    assert result["errors"] == {"base": "already_configured"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: fake.url, CONF_API_KEY: API_KEY, CONF_VERIFY_SSL: True}
    )
    assert result["type"] is FlowResultType.ABORT
    assert entry.data[CONF_API_KEY] == API_KEY


def _suggested(schema, section_name: str | None = None) -> dict:
    """The suggested values of a form schema (or of one of its sections)."""
    fields = schema.schema if section_name is None else schema.schema[section_name].schema.schema
    return {
        str(key): key.description["suggested_value"]
        for key in fields
        if getattr(key, "description", None) and "suggested_value" in key.description
    }


NEW_AGENT = {
    CONF_NAME: "Kids room",
    CONF_INSTRUCTIONS: "Talk to a child.",
    CONF_SPEAK_PROGRESS: False,
    CONF_STRIP_MARKDOWN: True,
    CONF_SEND_CONTEXT: False,
    CONF_CONTROL_HOME: True,
    CONF_CONVERSATION_SCOPE: "satellite_daily",
    "advanced": {CONF_TIMEOUT: 30, CONF_CONVERSATION_PREFIX: " kids ", CONF_TOOL_DETAILS: False},
    "spoken_errors": {**DEFAULT_SPEECH, "speech_timeout": "Dat duurde te lang."},
}


async def test_add_agent_flow(hass: HomeAssistant, fake: FakeHermes) -> None:
    """A second agent on the same profile: the form shows the defaults and stores what was entered."""
    entry = _entry(fake)
    entry.add_to_hass(hass)
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_CONVERSATION), context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    shown = _suggested(result["data_schema"])
    assert shown[CONF_NAME] == "hermes-agent"
    assert shown[CONF_INSTRUCTIONS] == DEFAULT_OPTIONS[CONF_INSTRUCTIONS]
    assert shown[CONF_CONVERSATION_SCOPE] == "conversation"
    assert shown[CONF_CONTROL_HOME] is False
    assert _suggested(result["data_schema"], "advanced")[CONF_TIMEOUT] == DEFAULT_OPTIONS[CONF_TIMEOUT]
    assert _suggested(result["data_schema"], "spoken_errors") == DEFAULT_SPEECH

    result = await hass.config_entries.subentries.async_configure(result["flow_id"], NEW_AGENT)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Kids room"
    # Sections are flattened, and only the sentence that differs from its default is stored.
    assert result["data"] == {
        CONF_INSTRUCTIONS: "Talk to a child.",
        CONF_SPEAK_PROGRESS: False,
        CONF_STRIP_MARKDOWN: True,
        CONF_SEND_CONTEXT: False,
        CONF_CONTROL_HOME: True,
        CONF_CONVERSATION_SCOPE: "satellite_daily",
        CONF_TIMEOUT: 30,
        CONF_CONVERSATION_PREFIX: "kids",
        CONF_TOOL_DETAILS: False,
        "speech_timeout": "Dat duurde te lang.",
    }
    assert len(entry.subentries) == 2


async def test_change_agent_flow(hass: HomeAssistant, fake: FakeHermes) -> None:
    """Changing an agent shows what is stored; clearing fields falls back to no instructions and defaults."""
    entry = _entry(fake)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_subentry(
        entry, entry.subentries[AGENT_ID], data={**DEFAULT_OPTIONS, "speech_busy": "Even geduld."}
    )
    result = await entry.start_subentry_reconfigure_flow(hass, AGENT_ID)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert _suggested(result["data_schema"], "spoken_errors")["speech_busy"] == "Even geduld."

    cleared = {
        CONF_NAME: "Living room",
        CONF_SPEAK_PROGRESS: True,
        CONF_STRIP_MARKDOWN: False,
        CONF_SEND_CONTEXT: True,
        CONF_CONTROL_HOME: False,
        CONF_CONVERSATION_SCOPE: "conversation",
        "advanced": {CONF_TIMEOUT: 90, CONF_CONVERSATION_PREFIX: "homeassistant", CONF_TOOL_DETAILS: True},
        "spoken_errors": {},
    }
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], cleared)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    agent = entry.subentries[AGENT_ID]
    assert agent.title == "Living room"
    assert dict(agent.data) == {**DEFAULT_OPTIONS, CONF_INSTRUCTIONS: "", CONF_STRIP_MARKDOWN: False, CONF_TIMEOUT: 90}
