"""Constants for the Hermes Conversation integration."""

import logging
from typing import Any, Final

DOMAIN: Final = "hermes_conversation"
LOGGER = logging.getLogger(__package__)

# One conversation agent: a subentry of the config entry that holds the connection to Hermes.
SUBENTRY_CONVERSATION: Final = "conversation"

CONF_INSTRUCTIONS: Final = "instructions"
CONF_TIMEOUT: Final = "timeout"
CONF_CONVERSATION_PREFIX: Final = "conversation_prefix"
CONF_CONVERSATION_SCOPE: Final = "conversation_scope"
CONF_SPEAK_PROGRESS: Final = "speak_progress"
CONF_SEND_CONTEXT: Final = "send_context"
CONF_STRIP_MARKDOWN: Final = "strip_markdown"
CONF_TOOL_DETAILS: Final = "tool_details"
# The Hermes profile has tools of its own that control the home (a Home Assistant MCP server, for example).
CONF_CONTROL_HOME: Final = "control_home"

# What one Hermes conversation (its history) covers.
SCOPE_CONVERSATION: Final = "conversation"  # one Home Assistant conversation, which ends after 5 idle minutes
SCOPE_SATELLITE_DAILY: Final = "satellite_daily"  # everything said to one satellite on one day
SCOPE_SATELLITE: Final = "satellite"  # everything said to one satellite, with no end
CONVERSATION_SCOPES: Final = (SCOPE_CONVERSATION, SCOPE_SATELLITE_DAILY, SCOPE_SATELLITE)

DEFAULT_TITLE: Final = "Hermes"
DEFAULT_MODEL: Final = "hermes-agent"
DEFAULT_TIMEOUT: Final = 120
MIN_TIMEOUT: Final = 10
MAX_TIMEOUT: Final = 600
DEFAULT_CONVERSATION_PREFIX: Final = "homeassistant"
DEFAULT_INSTRUCTIONS: Final = (
    "The user is talking to you through a voice assistant and hears your reply read aloud. "
    "Answer in short, plain spoken sentences. Do not use markdown, lists, tables, code, emoji or URLs. "
    "Before using any tool, first say one short sentence such as 'One sec, I need to check a few things.'"
)
DEFAULT_OPTIONS: Final[dict[str, Any]] = {
    CONF_INSTRUCTIONS: DEFAULT_INSTRUCTIONS,
    CONF_TIMEOUT: DEFAULT_TIMEOUT,
    CONF_CONVERSATION_PREFIX: DEFAULT_CONVERSATION_PREFIX,
    CONF_CONVERSATION_SCOPE: SCOPE_CONVERSATION,
    CONF_SPEAK_PROGRESS: True,
    CONF_SEND_CONTEXT: True,
    CONF_STRIP_MARKDOWN: True,
    CONF_TOOL_DETAILS: True,
    CONF_CONTROL_HOME: False,
}

# Spoken when a turn fails. Each can be replaced per agent, for example with a sentence in another language.
CONF_SPEECH_UNREACHABLE: Final = "speech_unreachable"
CONF_SPEECH_TIMEOUT: Final = "speech_timeout"
CONF_SPEECH_BUSY: Final = "speech_busy"
CONF_SPEECH_AUTH: Final = "speech_auth"
CONF_SPEECH_ERROR: Final = "speech_error"
CONF_SPEECH_NO_ANSWER: Final = "speech_no_answer"
DEFAULT_SPEECH: Final[dict[str, str]] = {
    CONF_SPEECH_UNREACHABLE: "Sorry, I couldn't reach Hermes.",
    CONF_SPEECH_TIMEOUT: "Sorry, that took too long, so I stopped.",
    CONF_SPEECH_BUSY: "Sorry, Hermes is busy right now. Try again in a moment.",
    CONF_SPEECH_AUTH: "Sorry, Hermes rejected my API key. Please re-authenticate the integration.",
    CONF_SPEECH_ERROR: "Sorry, Hermes ran into a problem answering that.",
    CONF_SPEECH_NO_ANSWER: "Hermes finished without saying anything more.",
}

# Hermes's tool calls are kept in Home Assistant's chat log only for display and debugging, so long values
# are cut: arguments and output can hold file contents or command lines.
TOOL_OUTPUT_MAX_CHARS: Final = 500
TOOL_ARGUMENT_MAX_CHARS: Final = 200
