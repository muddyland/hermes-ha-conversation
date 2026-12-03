"""Constants for the Hermes Conversation integration."""

import logging
from typing import Any, Final

DOMAIN: Final = "hermes_conversation"
LOGGER = logging.getLogger(__package__)

CONF_INSTRUCTIONS: Final = "instructions"
CONF_TIMEOUT: Final = "timeout"
CONF_CONVERSATION_PREFIX: Final = "conversation_prefix"
CONF_SPEAK_PROGRESS: Final = "speak_progress"
CONF_SEND_CONTEXT: Final = "send_context"

DEFAULT_TITLE: Final = "Hermes"
DEFAULT_MODEL: Final = "hermes-agent"
DEFAULT_TIMEOUT: Final = 120
MIN_TIMEOUT: Final = 10
MAX_TIMEOUT: Final = 600
DEFAULT_CONVERSATION_PREFIX: Final = "homeassistant"
DEFAULT_SPEAK_PROGRESS: Final = True
DEFAULT_SEND_CONTEXT: Final = True
DEFAULT_INSTRUCTIONS: Final = (
    "The user is talking to you through a voice assistant and hears your reply read aloud. "
    "Answer in short, plain spoken sentences. Do not use markdown, lists, tables, code, emoji or URLs. "
    "Before using any tool, first say one short sentence such as 'One sec, I need to check a few things.'"
)
DEFAULT_OPTIONS: Final[dict[str, Any]] = {
    CONF_INSTRUCTIONS: DEFAULT_INSTRUCTIONS,
    CONF_TIMEOUT: DEFAULT_TIMEOUT,
    CONF_CONVERSATION_PREFIX: DEFAULT_CONVERSATION_PREFIX,
    CONF_SPEAK_PROGRESS: DEFAULT_SPEAK_PROGRESS,
    CONF_SEND_CONTEXT: DEFAULT_SEND_CONTEXT,
}

ERROR_SPEECH: Final = "Sorry, I couldn't reach Hermes."
AUTH_ERROR_SPEECH: Final = "Sorry, Hermes rejected my API key. Please re-authenticate the integration."
RESPONSE_ERROR_SPEECH: Final = "Sorry, Hermes ran into a problem answering that."
NO_ANSWER_SPEECH: Final = "Hermes finished without saying anything more."

# Hermes's tool output is kept in Home Assistant's chat log only for display and debugging.
TOOL_OUTPUT_MAX_CHARS: Final = 500
