"""Conversation platform for Hermes Conversation."""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator, AsyncIterator
from typing import Any, Literal, override

from homeassistant.components import conversation
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import ATTR_FRIENDLY_NAME, CONF_MODEL, MATCH_ALL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import floor_registry as fr
from homeassistant.helpers import intent, llm
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import HermesConfigEntry
from .api import (
    HermesAuthError,
    HermesBusyError,
    HermesConnectionError,
    HermesError,
    HermesTimeoutError,
    StreamEvent,
    TextDelta,
    ToolCall,
    ToolOutput,
)
from .const import (
    CONF_CONTROL_HOME,
    CONF_CONVERSATION_PREFIX,
    CONF_CONVERSATION_SCOPE,
    CONF_INSTRUCTIONS,
    CONF_SEND_CONTEXT,
    CONF_SPEAK_PROGRESS,
    CONF_SPEECH_AUTH,
    CONF_SPEECH_BUSY,
    CONF_SPEECH_ERROR,
    CONF_SPEECH_NO_ANSWER,
    CONF_SPEECH_TIMEOUT,
    CONF_SPEECH_UNREACHABLE,
    CONF_STRIP_MARKDOWN,
    CONF_TIMEOUT,
    CONF_TOOL_DETAILS,
    DEFAULT_MODEL,
    DEFAULT_OPTIONS,
    DEFAULT_SPEECH,
    DOMAIN,
    LOGGER,
    SCOPE_CONVERSATION,
    SCOPE_SATELLITE_DAILY,
    SUBENTRY_CONVERSATION,
    TOOL_ARGUMENT_MAX_CHARS,
    TOOL_OUTPUT_MAX_CHARS,
)
from .speech import MarkdownStripper


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: HermesConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up one conversation entity per agent (subentry)."""
    for subentry in config_entry.subentries.values():
        if subentry.subentry_type != SUBENTRY_CONVERSATION:
            continue
        async_add_entities([HermesConversationEntity(config_entry, subentry)], config_subentry_id=subentry.subentry_id)


async def _user_name(hass: HomeAssistant, user_input: conversation.ConversationInput) -> str | None:
    """Name of the signed-in person who sent the request, if there is one.

    Requests typed in the Assist dialog or sent from the app carry their user. A satellite's do not, and
    Home Assistant's own system users are not people.
    """
    if not (user_id := user_input.context.user_id):
        return None
    user = await hass.auth.async_get_user(user_id)
    if user is None or user.system_generated or not user.name:
        return None
    return user.name


def _request_context(
    hass: HomeAssistant,
    user_input: conversation.ConversationInput,
    user_name: str | None = None,
    *,
    control_home: bool = False,
) -> str | None:
    """Describe where a request came from, or None when nothing about it is known.

    Assist satellites pass their entity id as ``satellite_id`` and their device as ``device_id``. Hermes gets
    both with names, so a background job can answer later on the same satellite (``assist_satellite.announce``).
    Parts Home Assistant knows nothing about are left out.

    With ``control_home`` the profile controls the home with tools of its own. Those run outside this request
    (Home Assistant's MCP server gives every call an empty device context), so the context a tool run by Home
    Assistant would get is spelled out instead: the floor and the device id as well, and a sentence telling the
    model to act on the area the request came from when the user names no room.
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
        floor = fr.async_get(hass).async_get_floor(area.floor_id) if control_home and area.floor_id else None
        if floor:
            parts.append(f"floor {floor.name}")
    if device and (device_name := device.name_by_user or device.name):
        parts.append(f"device {device_name}" + (f" (device id {device.id})" if control_home else ""))
    if user_name:
        parts.append(f"user {user_name}")
    if not parts:
        return None
    parts.append(f"language {user_input.language}")
    line = f"Request context: {', '.join(parts)}."
    if control_home and area:
        line += (
            f" The user is in area {area.name}: when they ask to control or check something in the home"
            f" without naming a room, use area {area.name}."
        )
    return line


def _conversation_name(
    options: dict[str, Any], user_input: conversation.ConversationInput, conversation_id: str
) -> str:
    """Name of the Hermes conversation this turn belongs to; Hermes keeps one history per name.

    By default that is the Home Assistant conversation, which ends after five idle minutes. With a satellite
    scope every request from one satellite joins the same conversation (per day, or without end), so a
    follow-up an hour later still has its context. Requests without a satellite keep the default.
    """
    scope = options[CONF_CONVERSATION_SCOPE]
    key = conversation_id
    if scope != SCOPE_CONVERSATION and user_input.satellite_id:
        key = re.sub(r"[^A-Za-z0-9_-]+", "-", user_input.satellite_id)
        if scope == SCOPE_SATELLITE_DAILY:
            key = f"{key}-{dt_util.now().date().isoformat()}"
    return f"{options[CONF_CONVERSATION_PREFIX]}-{key}"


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


def _truncate_arguments(value: Any, limit: int = TOOL_ARGUMENT_MAX_CHARS) -> Any:
    """Tool arguments with every long string in them cut short."""
    if isinstance(value, str):
        return _truncate(value, limit)
    if isinstance(value, dict):
        return {key: _truncate_arguments(item, limit) for key, item in value.items()}
    if isinstance(value, list):
        return [_truncate_arguments(item, limit) for item in value]
    return value


type _Delta = conversation.AssistantContentDeltaDict | conversation.ToolResultContentDeltaDict


class _ChatLogDeltas:
    """Builds the chat log deltas of one turn from Hermes stream events.

    Hermes runs its tools itself, so they are reported as external tool calls: the call joins the current
    assistant message, its output becomes a tool result, and the text after it starts a new assistant
    message. Assist starts streaming TTS when text is followed by a tool call, so a short acknowledgement
    is spoken while the tool runs rather than when the answer arrives. Text right before a tool call ends
    with a blank line, so the TTS engine releases it at once (see ``_paragraph_break``).
    """

    def __init__(self, *, strip_markdown: bool, tool_details: bool) -> None:
        self._cleaner = MarkdownStripper() if strip_markdown else None
        self._tool_details = tool_details
        self.after_tool_result = False
        self._message_text = ""  # text of the current assistant message so far

    def _open_message(self) -> list[_Delta]:
        """Start a new assistant message if the last thing in the chat log is a tool result."""
        if not self.after_tool_result:
            return []
        self.after_tool_result = False
        self._message_text = ""
        return [{"role": "assistant"}]

    def _content(self, text: str) -> list[_Delta]:
        if self.after_tool_result:
            # Text after a tool starts a new message; HA adds the space between messages itself.
            text = text.lstrip()
        if not text:
            return []
        deltas = self._open_message()
        self._message_text += text
        return [*deltas, {"content": text}]

    def _held_text(self) -> list[_Delta]:
        """Text the markdown filter was still holding: nothing more will join it."""
        return self._content(self._cleaner.flush()) if self._cleaner else []

    def text(self, text: str) -> list[_Delta]:
        return self._content(self._cleaner.feed(text) if self._cleaner else text)

    def tool_call(self, event: ToolCall) -> list[_Delta]:
        deltas = self._held_text()
        if not self.after_tool_result and self._message_text.strip() and (gap := _paragraph_break(self._message_text)):
            self._message_text += gap
            deltas.append({"content": gap})
        arguments = _truncate_arguments(event.arguments) if self._tool_details else {}
        tool_input = llm.ToolInput(id=event.call_id, tool_name=event.name, tool_args=arguments, external=True)
        return [*deltas, *self._open_message(), {"tool_calls": [tool_input]}]

    def tool_output(self, event: ToolOutput) -> list[_Delta]:
        deltas = self._held_text()
        self.after_tool_result = True
        output = _truncate(event.output) if self._tool_details else ""
        result: _Delta = {
            "role": "tool_result",
            "tool_call_id": event.call_id,
            "tool_name": event.name,
            "result": llm.ToolResult(data={"output": output}),
        }
        return [*deltas, result]

    def end(self, no_answer: str) -> list[_Delta]:
        deltas = self._held_text()
        if self.after_tool_result:
            # Ending on a tool result is not a valid turn for HA (async_get_result_from_chat_log raises).
            deltas += [{"role": "assistant"}, {"content": no_answer}]
        return deltas


async def _transform_stream(
    events: AsyncIterator[StreamEvent],
    *,
    strip_markdown: bool = True,
    tool_details: bool = True,
    no_answer: str = DEFAULT_SPEECH[CONF_SPEECH_NO_ANSWER],
) -> AsyncGenerator[_Delta]:
    """Turn Hermes stream events into chat log deltas (see ``_ChatLogDeltas``)."""
    builder = _ChatLogDeltas(strip_markdown=strip_markdown, tool_details=tool_details)
    yield {"role": "assistant"}
    async for event in events:
        match event:
            case ToolOutput():
                deltas = builder.tool_output(event)
            case ToolCall():
                deltas = builder.tool_call(event)
            case TextDelta(text=text):
                deltas = builder.text(text)
        for delta in deltas:
            yield delta
    for delta in builder.end(no_answer):
        yield delta


class HermesConversationEntity(conversation.ConversationEntity, conversation.AbstractConversationAgent):
    """A Hermes Agent profile as a conversation agent, with one agent's settings."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_supports_streaming = True

    def __init__(self, entry: HermesConfigEntry, subentry: ConfigSubentry) -> None:
        """Initialize the agent."""
        self.entry = entry
        self.subentry = subentry
        self._attr_unique_id = subentry.subentry_id
        if subentry.data.get(CONF_CONTROL_HOME):
            # The profile's own tools control the home. Declaring it drops Assist's "cannot control your
            # home" notice, and with local handling preferred Home Assistant then leaves state questions
            # and media search to this agent instead of answering them itself.
            self._attr_supported_features = conversation.ConversationEntityFeature.CONTROL
        self._attr_device_info = dr.DeviceInfo(
            identifiers={(DOMAIN, subentry.subentry_id)},
            name=subentry.title,
            manufacturer="Nous Research",
            model="Hermes Agent",
            entry_type=dr.DeviceEntryType.SERVICE,
        )

    @property
    def options(self) -> dict[str, Any]:
        """This agent's settings, with defaults for the ones that were never set."""
        return {**DEFAULT_OPTIONS, **self.subentry.data}

    def _speech(self, key: str) -> str:
        """A spoken failure message: the agent's own, or the default."""
        return self.subentry.data.get(key) or DEFAULT_SPEECH[key]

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
        options = self.options
        context = None
        if options[CONF_SEND_CONTEXT]:
            context = _request_context(
                self.hass,
                user_input,
                await _user_name(self.hass, user_input),
                control_home=options[CONF_CONTROL_HOME],
            )
        instructions = "\n\n".join(filter(None, [options[CONF_INSTRUCTIONS], user_input.extra_system_prompt, context]))
        events = self.entry.runtime_data.async_stream_response(
            model=self.entry.data.get(CONF_MODEL, DEFAULT_MODEL),
            text=user_input.text,
            conversation=_conversation_name(options, user_input, chat_log.conversation_id),
            instructions=instructions or None,
            speak_progress=options[CONF_SPEAK_PROGRESS],
            timeout=options[CONF_TIMEOUT],
        )
        deltas = _transform_stream(
            events,
            strip_markdown=options[CONF_STRIP_MARKDOWN],
            tool_details=options[CONF_TOOL_DETAILS],
            no_answer=self._speech(CONF_SPEECH_NO_ANSWER),
        )
        try:
            async for _content in chat_log.async_add_delta_content_stream(self.entity_id, deltas):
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
        url = self.entry.runtime_data.display_url
        match err:
            case HermesAuthError():
                LOGGER.error("Hermes at %s rejected the API key: %s", url, err)
                self.entry.async_start_reauth(self.hass)
                speech = self._speech(CONF_SPEECH_AUTH)
            case HermesTimeoutError():
                LOGGER.error("Gave up on a turn with Hermes at %s: %s", url, err)
                speech = self._speech(CONF_SPEECH_TIMEOUT)
            case HermesConnectionError():
                LOGGER.error("Could not get an answer from Hermes at %s: %s", url, err)
                speech = self._speech(CONF_SPEECH_UNREACHABLE)
            case HermesBusyError():
                LOGGER.warning("Hermes at %s refused the turn: %s", url, err)
                speech = self._speech(CONF_SPEECH_BUSY)
            case _:
                LOGGER.error("Hermes at %s returned an error: %s", url, err)
                speech = self._speech(CONF_SPEECH_ERROR)

        chat_log.async_add_assistant_content_without_tools(
            conversation.AssistantContent(agent_id=self.entity_id, content=speech)
        )
        response = intent.IntentResponse(language=user_input.language)
        response.async_set_error(intent.IntentResponseErrorCode.UNKNOWN, speech)
        return conversation.ConversationResult(
            response=response, conversation_id=chat_log.conversation_id, continue_conversation=False
        )
