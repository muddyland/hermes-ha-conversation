"""Conversation platform for Hermes Conversation."""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator
from typing import Literal, override

from homeassistant.components import conversation
from homeassistant.const import ATTR_FRIENDLY_NAME, CONF_MODEL, MATCH_ALL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import intent, llm
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import HermesConfigEntry
from .api import HermesAuthError, HermesConnectionError, HermesError, StreamEvent, TextDelta, ToolCall, ToolOutput
from .const import (
    AUTH_ERROR_SPEECH,
    CONF_CONVERSATION_PREFIX,
    CONF_INSTRUCTIONS,
    CONF_SEND_CONTEXT,
    CONF_SPEAK_PROGRESS,
    CONF_TIMEOUT,
    DEFAULT_MODEL,
    DEFAULT_OPTIONS,
    DOMAIN,
    ERROR_SPEECH,
    LOGGER,
    NO_ANSWER_SPEECH,
    RESPONSE_ERROR_SPEECH,
    TOOL_OUTPUT_MAX_CHARS,
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: HermesConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Hermes conversation entity."""
    async_add_entities([HermesConversationEntity(config_entry)])


def _request_context(hass: HomeAssistant, user_input: conversation.ConversationInput) -> str | None:
    """Describe where a request came from, or None for a request without a satellite or known device.

    Assist satellites pass their entity id as ``satellite_id`` and their device as ``device_id``. Hermes gets
    both with names, so a background job can answer later on the same satellite (``assist_satellite.announce``).
    Parts Home Assistant knows nothing about are left out.
    """
    satellite_id = user_input.satellite_id
    entity = er.async_get(hass).async_get(satellite_id) if satellite_id else None
    device_id = user_input.device_id or (entity.device_id if entity else None)
    device = dr.async_get(hass).async_get(device_id) if device_id else None

    area_id = er.async_get_effective_area_id(hass, entity) if entity else None
    if area_id is None and device:
        area_id = dr.async_get_effective_area_id(hass, device)
    area = ar.async_get(hass).async_get_area(area_id) if area_id else None

    parts: list[str] = []
    if satellite_id:
        state = hass.states.get(satellite_id)
        name = state.attributes.get(ATTR_FRIENDLY_NAME) if state else None
        parts.append(f"Home Assistant satellite {satellite_id}" + (f' ("{name}")' if name else ""))
    if area:
        parts.append(f"area {area.name}")
    if device and (device_name := device.name_by_user or device.name):
        parts.append(f"device {device_name}")
    if not parts:
        return None
    parts.append(f"language {user_input.language}")
    return f"Request context: {', '.join(parts)}."


def _truncate(text: str, limit: int = TOOL_OUTPUT_MAX_CHARS) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


def _paragraph_break(text: str) -> str:
    """What to append to text before a tool call so streaming TTS speaks it right away.

    Streaming TTS engines split text with sentence_stream's SentenceBoundaryDetector (Home Assistant Cloud,
    Wyoming). It holds a sentence back until the next one starts or a blank line follows, so without the
    blank line the acknowledgement would wait in the TTS buffer until the answer's first word arrives.
    """
    if text.endswith("\n\n"):
        return ""
    return "\n" if text.endswith("\n") else "\n\n"


async def _transform_stream(
    events: AsyncIterator[StreamEvent],
) -> AsyncGenerator[conversation.AssistantContentDeltaDict | conversation.ToolResultContentDeltaDict]:
    """Turn Hermes stream events into chat log deltas.

    Hermes runs its tools itself, so they are reported as external tool calls: the call joins the current
    assistant message, its output becomes a tool result, and the text after it starts a new assistant
    message. Assist starts streaming TTS when text is followed by a tool call, so a short acknowledgement
    is spoken while the tool runs rather than when the answer arrives. Text right before a tool call ends
    with a blank line, so the TTS engine releases it at once (see ``_paragraph_break``).
    """
    yield {"role": "assistant"}
    after_tool_result = False
    message_text = ""  # text of the current assistant message so far
    async for event in events:
        match event:
            case ToolOutput(call_id=call_id, name=name, output=output):
                yield {
                    "role": "tool_result",
                    "tool_call_id": call_id,
                    "tool_name": name,
                    "result": llm.ToolResult(data={"output": _truncate(output)}),
                }
                after_tool_result = True
                continue
            case ToolCall(call_id=call_id, name=name, arguments=arguments):
                if not after_tool_result and message_text.strip() and (gap := _paragraph_break(message_text)):
                    message_text += gap
                    yield {"content": gap}
                delta: conversation.AssistantContentDeltaDict = {
                    "tool_calls": [llm.ToolInput(id=call_id, tool_name=name, tool_args=arguments, external=True)]
                }
            case TextDelta(text=text):
                if after_tool_result:
                    # Text after a tool starts a new message; HA adds the space between messages itself.
                    if not (text := text.lstrip()):
                        continue
                delta = {"content": text}
        if after_tool_result:
            yield {"role": "assistant"}
            after_tool_result = False
            message_text = ""
        if text_part := delta.get("content"):
            message_text += text_part
        yield delta
    if after_tool_result:
        # Ending on a tool result is not a valid turn for HA (async_get_result_from_chat_log raises).
        yield {"role": "assistant"}
        yield {"content": NO_ANSWER_SPEECH}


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
        context = _request_context(self.hass, user_input) if options[CONF_SEND_CONTEXT] else None
        instructions = "\n\n".join(filter(None, [options[CONF_INSTRUCTIONS], user_input.extra_system_prompt, context]))
        events = self.entry.runtime_data.async_stream_response(
            model=self.entry.data.get(CONF_MODEL, DEFAULT_MODEL),
            text=user_input.text,
            conversation=f"{options[CONF_CONVERSATION_PREFIX]}-{chat_log.conversation_id}",
            instructions=instructions or None,
            speak_progress=options[CONF_SPEAK_PROGRESS],
            timeout=options[CONF_TIMEOUT],
        )
        try:
            async for _content in chat_log.async_add_delta_content_stream(self.entity_id, _transform_stream(events)):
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
