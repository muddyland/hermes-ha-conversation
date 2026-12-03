"""Conversation platform for Hermes Conversation."""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator
from typing import Literal, override

from homeassistant.components import conversation
from homeassistant.const import CONF_MODEL, MATCH_ALL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import intent
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import HermesConfigEntry
from .api import HermesAuthError, HermesConnectionError, HermesError
from .const import (
    AUTH_ERROR_SPEECH,
    CONF_CONVERSATION_PREFIX,
    CONF_INSTRUCTIONS,
    CONF_SPEAK_PROGRESS,
    CONF_TIMEOUT,
    DEFAULT_MODEL,
    DEFAULT_OPTIONS,
    DOMAIN,
    ERROR_SPEECH,
    LOGGER,
    RESPONSE_ERROR_SPEECH,
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: HermesConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Hermes conversation entity."""
    async_add_entities([HermesConversationEntity(config_entry)])


async def _transform_stream(text: AsyncIterator[str]) -> AsyncGenerator[conversation.AssistantContentDeltaDict]:
    """Turn Hermes text pieces into chat log deltas: one assistant message."""
    yield {"role": "assistant"}
    async for piece in text:
        yield {"content": piece}


class HermesConversationEntity(conversation.ConversationEntity, conversation.AbstractConversationAgent):
    """A Hermes Agent profile as a conversation agent."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_supports_streaming = True

    def __init__(self, entry: HermesConfigEntry) -> None:
        """Initialize the agent."""
        self.entry = entry
        self._attr_unique_id = entry.entry_id
        self._attr_device_info = dr.DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Nous Research",
            model="Hermes Agent",
            entry_type=dr.DeviceEntryType.SERVICE,
        )

    @property
    @override
    def supported_languages(self) -> list[str] | Literal["*"]:
        """Hermes handles any language."""
        return MATCH_ALL

    @override
    async def async_added_to_hass(self) -> None:
        """Register as a conversation agent."""
        await super().async_added_to_hass()
        conversation.async_set_agent(self.hass, self.entry, self)

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Unregister the conversation agent."""
        conversation.async_unset_agent(self.hass, self.entry)
        await super().async_will_remove_from_hass()

    @override
    async def _async_handle_message(
        self,
        user_input: conversation.ConversationInput,
        chat_log: conversation.ChatLog,
    ) -> conversation.ConversationResult:
        """Send the utterance to Hermes and stream the reply into the chat log."""
        options = {**DEFAULT_OPTIONS, **self.entry.options}
        instructions = "\n\n".join(filter(None, [options[CONF_INSTRUCTIONS], user_input.extra_system_prompt]))
        text = self.entry.runtime_data.async_stream_response(
            model=self.entry.data.get(CONF_MODEL, DEFAULT_MODEL),
            text=user_input.text,
            conversation=f"{options[CONF_CONVERSATION_PREFIX]}-{chat_log.conversation_id}",
            instructions=instructions or None,
            speak_progress=options[CONF_SPEAK_PROGRESS],
            timeout=options[CONF_TIMEOUT],
        )
        try:
            async for _content in chat_log.async_add_delta_content_stream(self.entity_id, _transform_stream(text)):
                pass
        except HermesError as err:
            return self._error_result(user_input, chat_log, err)

        return conversation.async_get_result_from_chat_log(user_input, chat_log)

    def _error_result(
        self,
        user_input: conversation.ConversationInput,
        chat_log: conversation.ChatLog,
        err: HermesError,
    ) -> conversation.ConversationResult:
        """Log the failure and answer with a short spoken error."""
        if isinstance(err, HermesAuthError):
            LOGGER.error("Hermes at %s rejected the API key: %s", self.entry.runtime_data.url, err)
            self.entry.async_start_reauth(self.hass)
            speech = AUTH_ERROR_SPEECH
        elif isinstance(err, HermesConnectionError):
            LOGGER.error("Could not get an answer from Hermes at %s: %s", self.entry.runtime_data.url, err)
            speech = ERROR_SPEECH
        else:
            LOGGER.error("Hermes at %s returned an error: %s", self.entry.runtime_data.url, err)
            speech = RESPONSE_ERROR_SPEECH

        chat_log.async_add_assistant_content_without_tools(
            conversation.AssistantContent(agent_id=self.entity_id, content=speech)
        )
        response = intent.IntentResponse(language=user_input.language)
        response.async_set_error(intent.IntentResponseErrorCode.UNKNOWN, speech)
        return conversation.ConversationResult(
            response=response, conversation_id=chat_log.conversation_id, continue_conversation=False
        )
