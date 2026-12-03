"""Tests for the Hermes conversation entity."""

from __future__ import annotations

import pytest
from homeassistant.components import conversation
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import MATCH_ALL
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import chat_session, intent
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hermes_conversation.const import (
    AUTH_ERROR_SPEECH,
    DEFAULT_INSTRUCTIONS,
    DOMAIN,
    ERROR_SPEECH,
    RESPONSE_ERROR_SPEECH,
)

from .fake_hermes import (
    API_KEY,
    FakeHermes,
    commentary_item,
    completed,
    failed,
    message_added,
    simple_stream,
    text_delta,
)

ENTITY_ID = "conversation.hermes_agent"


async def _converse(hass: HomeAssistant, text: str = "What's the weather?", conversation_id: str | None = None):
    return await conversation.async_converse(hass, text, conversation_id, Context(), agent_id=ENTITY_ID)


async def test_entity_properties(hass: HomeAssistant, setup_entry: MockConfigEntry) -> None:
    """The agent supports every language and streaming."""
    agent = conversation.async_get_agent(hass, ENTITY_ID)
    assert agent.supported_languages == MATCH_ALL
    assert agent.supports_streaming is True


async def test_reply_and_request(hass: HomeAssistant, fake: FakeHermes, setup_entry: MockConfigEntry) -> None:
    """The streamed text becomes the speech; the request names the conversation and passes instructions."""
    fake.stream = [b": keepalive\n\n", *simple_stream("It's ", "sunny.")]
    result = await _converse(hass, "What's the weather?")

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.speech["plain"]["speech"] == "It's sunny."
    assert fake.requests == [
        {
            "model": "hermes-agent",
            "input": "What's the weather?",
            "conversation": f"homeassistant-{result.conversation_id}",
            "instructions": DEFAULT_INSTRUCTIONS,
            "stream": True,
            "store": True,
        }
    ]
    assert fake.headers[-1]["Authorization"] == f"Bearer {API_KEY}"

    # The same HA conversation keeps the same Hermes conversation name; only the new utterance is sent.
    await _converse(hass, "And tomorrow?", result.conversation_id)
    assert fake.requests[1]["conversation"] == fake.requests[0]["conversation"]
    assert fake.requests[1]["input"] == "And tomorrow?"


async def test_reply_streams_deltas_into_chat_log(
    hass: HomeAssistant, fake: FakeHermes, setup_entry: MockConfigEntry
) -> None:
    """Deltas reach the chat log listener (what Assist uses for streaming TTS) as they arrive."""
    fake.stream = [*commentary_item("One sec, I need to check a few things."), *simple_stream("It's ", "sunny.")]
    deltas: list[dict] = []
    with (
        chat_session.async_get_chat_session(hass, context=Context()) as session,
        conversation.async_get_chat_log(
            hass, session, chat_log_delta_listener=lambda _log, delta: deltas.append(delta)
        ) as chat_log,
    ):
        result = await _converse(hass, "Weather?", session.conversation_id)
        assert chat_log.content[-1].content == "One sec, I need to check a few things.\nIt's sunny."

    assert deltas == [
        {"role": "assistant"},
        {"content": "One sec, I need to check a few things.\n"},
        {"content": "It's "},
        {"content": "sunny."},
    ]
    assert result.response.speech["plain"]["speech"] == "One sec, I need to check a few things.\nIt's sunny."


async def test_speak_progress_off_skips_commentary(
    hass: HomeAssistant, fake: FakeHermes, config_entry: MockConfigEntry
) -> None:
    """With speak_progress off only the final answer is spoken."""
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "speak_progress": False})
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    fake.stream = [*commentary_item("One sec, I need to check a few things."), *simple_stream("It's sunny.")]
    result = await _converse(hass)
    assert result.response.speech["plain"]["speech"] == "It's sunny."


async def test_options_prefix_instructions_and_extra_prompt(
    hass: HomeAssistant, fake: FakeHermes, config_entry: MockConfigEntry
) -> None:
    """Custom prefix and instructions are used; HA's extra system prompt is appended; empty means none."""
    hass.config_entries.async_update_entry(
        config_entry,
        options={**config_entry.options, "conversation_prefix": "kitchen", "instructions": "Be terse."},
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await conversation.async_converse(
        hass, "hi", None, Context(), agent_id=ENTITY_ID, extra_system_prompt="Ask if the door should be locked."
    )
    assert fake.requests[0]["conversation"].startswith("kitchen-")
    assert fake.requests[0]["instructions"] == "Be terse.\n\nAsk if the door should be locked."

    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "instructions": ""})
    await hass.async_block_till_done()
    await _converse(hass)
    assert fake.requests[1]["instructions"] is None


async def test_question_continues_conversation(hass: HomeAssistant, fake: FakeHermes, setup_entry) -> None:
    """A reply ending in a question keeps the conversation open (HA's chat log rule)."""
    fake.stream = simple_stream("Which room?")
    result = await _converse(hass, "Turn on the lights")
    assert result.continue_conversation is True


@pytest.mark.parametrize(
    ("change", "speech"),
    [
        ({"responses_status": 503}, ERROR_SPEECH),
        ({"stream": [message_added(), text_delta("Part"), failed("provider exploded")]}, RESPONSE_ERROR_SPEECH),
        ({"stream": [b": keepalive\n\n"]}, ERROR_SPEECH),
    ],
)
async def test_errors_become_spoken_error(
    hass: HomeAssistant,
    fake: FakeHermes,
    setup_entry: MockConfigEntry,
    change: dict,
    speech: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Connection and response errors give a short spoken error and are logged without the key."""
    for key, value in change.items():
        setattr(fake, key, value)
    result = await _converse(hass)
    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code is intent.IntentResponseErrorCode.UNKNOWN
    assert result.response.speech["plain"]["speech"] == speech
    assert result.continue_conversation is False
    assert "Hermes" in caplog.text
    assert API_KEY not in caplog.text


async def test_timeout_is_spoken_error(hass: HomeAssistant, fake: FakeHermes, config_entry: MockConfigEntry) -> None:
    """The configured timeout bounds a turn."""
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "timeout": 0.2})
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    fake.stream = [message_added(), text_delta("slow"), completed("slow")]
    fake.chunk_delay = 0.5
    result = await _converse(hass)
    assert result.response.speech["plain"]["speech"] == ERROR_SPEECH


async def test_auth_error_starts_reauth(hass: HomeAssistant, fake: FakeHermes, setup_entry: MockConfigEntry) -> None:
    """A rejected key mid-session gives a spoken error and starts reauth."""
    fake.responses_status = 401
    result = await _converse(hass)
    await hass.async_block_till_done()
    assert result.response.speech["plain"]["speech"] == AUTH_ERROR_SPEECH
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]
