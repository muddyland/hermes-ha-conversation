"""Tests for the Hermes Conversation config, options and reauth flows."""

from __future__ import annotations

from collections.abc import Generator
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.const import CONF_API_KEY, CONF_MODEL, CONF_URL, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hermes_conversation.const import (
    CONF_CONVERSATION_PREFIX,
    CONF_INSTRUCTIONS,
    CONF_SEND_CONTEXT,
    CONF_SPEAK_PROGRESS,
    CONF_TIMEOUT,
    DEFAULT_CONVERSATION_PREFIX,
    DEFAULT_INSTRUCTIONS,
    DEFAULT_SEND_CONTEXT,
    DEFAULT_SPEAK_PROGRESS,
    DEFAULT_TIMEOUT,
    DOMAIN,
)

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


async def test_user_flow_creates_entry(hass: HomeAssistant, fake: FakeHermes) -> None:
    """A valid URL and key create an entry titled with the profile's model id."""
    fake.models = ["kitchen"]
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: f" {fake.url}/ ", CONF_API_KEY: f" {API_KEY} ", CONF_VERIFY_SSL: True}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "kitchen"
    assert result["data"] == {CONF_URL: fake.url, CONF_API_KEY: API_KEY, CONF_VERIFY_SSL: True, CONF_MODEL: "kitchen"}
    assert result["options"] == {
        CONF_INSTRUCTIONS: DEFAULT_INSTRUCTIONS,
        CONF_TIMEOUT: DEFAULT_TIMEOUT,
        CONF_CONVERSATION_PREFIX: DEFAULT_CONVERSATION_PREFIX,
        CONF_SPEAK_PROGRESS: DEFAULT_SPEAK_PROGRESS,
        CONF_SEND_CONTEXT: DEFAULT_SEND_CONTEXT,
    }
    assert result["result"].unique_id == fake.url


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
    MockConfigEntry(domain=DOMAIN, unique_id=fake.url, data={CONF_URL: fake.url}).add_to_hass(hass)
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: fake.url + "/", CONF_API_KEY: API_KEY, CONF_VERIFY_SSL: True}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


def _entry(fake: FakeHermes, **data) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="hermes-agent",
        unique_id=fake.url,
        data={CONF_URL: fake.url, CONF_API_KEY: "old-key", CONF_VERIFY_SSL: True, CONF_MODEL: "hermes-agent", **data},
    )


async def test_options_flow(hass: HomeAssistant, fake: FakeHermes) -> None:
    """The options form shows the defaults and stores the new values."""
    entry = _entry(fake)
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    schema_defaults = {str(key): key.default() for key in result["data_schema"].schema if hasattr(key, "default")}
    assert schema_defaults[CONF_SPEAK_PROGRESS] is True
    assert schema_defaults[CONF_SEND_CONTEXT] is True
    assert schema_defaults[CONF_TIMEOUT] == DEFAULT_TIMEOUT

    new_options = {
        CONF_INSTRUCTIONS: "Talk like a pirate.",
        CONF_TIMEOUT: 30,
        CONF_CONVERSATION_PREFIX: "kitchen-speaker",
        CONF_SPEAK_PROGRESS: False,
        CONF_SEND_CONTEXT: False,
    }
    result = await hass.config_entries.options.async_configure(result["flow_id"], new_options)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == new_options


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
