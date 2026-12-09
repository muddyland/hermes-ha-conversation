"""Tests for the Hermes conversation entity."""

from __future__ import annotations

import json

import pytest
from homeassistant.components import conversation
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import MATCH_ALL
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import chat_session, intent, llm
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hermes_conversation.const import DEFAULT_INSTRUCTIONS, DEFAULT_SPEECH, DOMAIN

from .conftest import agent_subentry, update_agent
from .fake_hermes import (
    API_KEY,
    FakeHermes,
    commentary_item,
    completed,
    failed,
    function_call,
    function_call_output,
    message_added,
    recorded_stream,
    simple_stream,
    text_delta,
)

ENTITY_ID = "conversation.hermes_agent"
ERROR_SPEECH = DEFAULT_SPEECH["speech_unreachable"]
TIMEOUT_SPEECH = DEFAULT_SPEECH["speech_timeout"]
BUSY_SPEECH = DEFAULT_SPEECH["speech_busy"]
AUTH_ERROR_SPEECH = DEFAULT_SPEECH["speech_auth"]
RESPONSE_ERROR_SPEECH = DEFAULT_SPEECH["speech_error"]
NO_ANSWER_SPEECH = DEFAULT_SPEECH["speech_no_answer"]


async def _converse(hass: HomeAssistant, text: str = "What's the weather?", conversation_id: str | None = None):
    return await conversation.async_converse(hass, text, conversation_id, Context(), agent_id=ENTITY_ID)


async def _converse_listening(hass: HomeAssistant, text: str = "What's the weather?"):
    """Converse with a chat log delta listener attached, as Assist's pipeline does.

    Returns the result, the deltas the listener saw and the chat log content of this turn.
    """
    deltas: list[dict] = []
    with (
        chat_session.async_get_chat_session(hass, context=Context()) as session,
        conversation.async_get_chat_log(
            hass, session, chat_log_delta_listener=lambda _log, delta: deltas.append(delta)
        ) as chat_log,
    ):
        result = await _converse(hass, text, session.conversation_id)
        turn = chat_log.content[[c.role for c in chat_log.content].index("user") + 1 :]
    return result, deltas, turn


ANSWER = (
    "Tomorrow, Friday, Amsterdam looks grey and overcast, possibly misty, with light winds. The high will be "
    "about eight or nine degrees. Forecasts disagree on the overnight low, which could be anywhere from three "
    "to six degrees."
)
CALL_ID = "toolu_0178nbb9rGNXBN9emv35ZcFp"


async def test_tool_call_reaches_chat_log_between_ack_and_answer(
    hass: HomeAssistant, fake: FakeHermes, setup_entry: MockConfigEntry
) -> None:
    """The recorded stream: ack text, then an external tool call, then its result, then the answer.

    Assist starts streaming TTS once it has seen text followed by a delta with tool_calls, so the short
    acknowledgement is spoken while Hermes runs the tool instead of after the answer arrives.
    """
    fake.stream = recorded_stream()
    result, deltas, turn = await _converse_listening(hass, "Weather in Amsterdam tomorrow?")
    ack, tool_result, answer = turn

    tool_input = llm.ToolInput(
        id=CALL_ID,
        tool_name="web_search",
        tool_args={"query": "Amsterdam weather forecast December 4 2026"},
        external=True,
    )
    assert deltas[:4] == [
        {"role": "assistant"},
        {"content": "Let me look that up."},
        {"content": "\n\n"},
        {"tool_calls": [tool_input]},
    ]
    assert deltas[4]["role"] == "tool_result"
    assert (deltas[4]["tool_call_id"], deltas[4]["tool_name"]) == (CALL_ID, "web_search")
    assert deltas[5:] == [{"role": "assistant"}, {"content": ANSWER}]

    assert isinstance(ack, conversation.AssistantContent)
    assert (ack.content, ack.tool_calls) == ("Let me look that up.\n\n", [tool_input])
    assert isinstance(tool_result, conversation.ToolResultContent)
    output = tool_result.result.data["output"]
    assert output.startswith('{\n  "success": true') and output.endswith("…") and len(output) == 501
    assert tool_result.result.error is False
    assert isinstance(answer, conversation.AssistantContent) and answer.content == ANSWER

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.speech["plain"]["speech"] == ANSWER


@pytest.mark.parametrize(
    ("completed_text", "speech"),
    [
        ("Let me look that up.", NO_ANSWER_SPEECH),
        ("Let me look that up. It is sunny.", "It is sunny."),
    ],
)
async def test_stream_ending_right_after_a_tool_still_gives_spoken_answer(
    hass: HomeAssistant, fake: FakeHermes, setup_entry: MockConfigEntry, completed_text: str, speech: str
) -> None:
    """No text after the tool output: the unstreamed rest of response.completed, else a short fallback.

    Without it the chat log would end in a tool result, which async_get_result_from_chat_log rejects.
    """
    fake.stream = [
        message_added(output_index=0),
        text_delta("Let me look that up.", output_index=0),
        *function_call("web_search", '{"query": "weather"}'),
        *function_call_output("sunny"),
        completed(completed_text),
    ]
    result, deltas, turn = await _converse_listening(hass)
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.speech["plain"]["speech"] == speech
    assert deltas[-2:] == [{"role": "assistant"}, {"content": speech}]
    assert [c.role for c in turn] == ["assistant", "tool_result", "assistant"]


async def test_tools_without_text_before_them_and_one_after_another(
    hass: HomeAssistant, fake: FakeHermes, setup_entry: MockConfigEntry
) -> None:
    """No ack: the first message holds only the tool call. A second tool gets its own message."""
    fake.stream = [
        *function_call("web_search", '{"query": "rain"}', call_id="a", output_index=0),
        *function_call_output("Light rain.", call_id="a", output_index=1),
        *function_call("ha_get_state", "not json", call_id="b", output_index=2),
        *function_call_output("above_horizon", call_id="b", output_index=3),
        message_added(output_index=4),
        text_delta("  ", output_index=4),
        text_delta("Rain, and the sun is up.", output_index=4),
        completed("  Rain, and the sun is up."),
    ]
    result, deltas, turn = await _converse_listening(hass)

    call_a = llm.ToolInput(id="a", tool_name="web_search", tool_args={"query": "rain"}, external=True)
    call_b = llm.ToolInput(id="b", tool_name="ha_get_state", tool_args={"raw": "not json"}, external=True)
    assert [(c.role, getattr(c, "content", None), getattr(c, "tool_calls", None)) for c in turn] == [
        ("assistant", None, [call_a]),
        ("tool_result", None, None),
        ("assistant", None, [call_b]),
        ("tool_result", None, None),
        ("assistant", "Rain, and the sun is up.", None),
    ]
    assert [d.get("role") or next(iter(d)) for d in deltas] == [
        "assistant",
        "tool_calls",
        "tool_result",
        "assistant",
        "tool_calls",
        "tool_result",
        "assistant",
        "content",
    ]
    assert result.response.speech["plain"]["speech"] == "Rain, and the sun is up."


async def test_spoken_commentary_comes_before_the_tool_call(
    hass: HomeAssistant, fake: FakeHermes, setup_entry: MockConfigEntry
) -> None:
    """Models that write commentary items: with speak_progress on it is the text that precedes the tool."""
    fake.stream = [
        *commentary_item("One sec.", output_index=0),
        *function_call("web_search", "{}", output_index=1),
        *function_call_output("sunny", output_index=2),
        message_added(output_index=3),
        text_delta("It's sunny.", output_index=3),
        completed("It's sunny."),
    ]
    result, deltas, _turn = await _converse_listening(hass)
    assert [d.get("role") or next(iter(d)) for d in deltas] == [
        "assistant",
        "content",
        "content",
        "tool_calls",
        "tool_result",
        "assistant",
        "content",
    ]
    assert deltas[1:3] == [{"content": "One sec.\n"}, {"content": "\n"}]
    assert result.response.speech["plain"]["speech"] == "It's sunny."


async def test_ack_is_released_by_streaming_tts_before_the_tool_runs(
    hass: HomeAssistant, fake: FakeHermes, setup_entry: MockConfigEntry
) -> None:
    """Feed the text Assist has queued for TTS when the tool call arrives through the sentence splitter.

    Home Assistant Cloud and Wyoming TTS split streamed text with sentence_stream, which keeps the last
    sentence until the next one starts or a blank line follows. The ack must come out at the tool call,
    not when the answer starts.
    """
    sentence_stream = pytest.importorskip("sentence_stream")
    fake.stream = recorded_stream()
    _result, deltas, _turn = await _converse_listening(hass, "Weather in Amsterdam tomorrow?")
    before_tool = deltas[: next(i for i, d in enumerate(deltas) if "tool_calls" in d)]

    detector = sentence_stream.SentenceBoundaryDetector()
    released = [s for d in before_tool if (text := d.get("content")) for s in detector.add_chunk(text)]
    assert [s.strip() for s in released] == ["Let me look that up."]


async def test_entity_properties(hass: HomeAssistant, setup_entry: MockConfigEntry) -> None:
    """The agent supports every language and streaming."""
    agent = conversation.async_get_agent(hass, ENTITY_ID)
    assert agent.supported_languages == MATCH_ALL
    assert agent.supports_streaming is True


async def test_control_home_declares_the_control_feature(
    hass: HomeAssistant, fake: FakeHermes, config_entry: MockConfigEntry
) -> None:
    """Off by default, so Assist says the agent cannot control the home; on, the agent declares that it can."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).attributes["supported_features"] == 0

    update_agent(hass, config_entry, control_home=True)
    await hass.async_block_till_done()
    features = hass.states.get(ENTITY_ID).attributes["supported_features"]
    assert features == conversation.ConversationEntityFeature.CONTROL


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
    update_agent(hass, config_entry, speak_progress=False)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    fake.stream = [*commentary_item("One sec, I need to check a few things."), *simple_stream("It's sunny.")]
    result = await _converse(hass)
    assert result.response.speech["plain"]["speech"] == "It's sunny."


async def test_options_prefix_instructions_and_extra_prompt(
    hass: HomeAssistant, fake: FakeHermes, config_entry: MockConfigEntry
) -> None:
    """Custom prefix and instructions are used; HA's extra system prompt is appended; empty means none."""
    update_agent(hass, config_entry, conversation_prefix="kitchen", instructions="Be terse.")
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await conversation.async_converse(
        hass, "hi", None, Context(), agent_id=ENTITY_ID, extra_system_prompt="Ask if the door should be locked."
    )
    assert fake.requests[0]["conversation"].startswith("kitchen-")
    assert fake.requests[0]["instructions"] == "Be terse.\n\nAsk if the door should be locked."

    update_agent(hass, config_entry, instructions="")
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
        ({"responses_status": 429}, BUSY_SPEECH),
        ({"raw_json_body": "{not json"}, RESPONSE_ERROR_SPEECH),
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
    update_agent(hass, config_entry, timeout=0.2)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    fake.stream = [message_added(), text_delta("slow"), completed("slow")]
    fake.chunk_delay = 0.5
    result = await _converse(hass)
    assert result.response.speech["plain"]["speech"] == TIMEOUT_SPEECH


async def test_silent_stream_is_reported_as_unreachable(
    hass: HomeAssistant, fake: FakeHermes, setup_entry: MockConfigEntry
) -> None:
    """A stream that stops sending even keepalives ends the turn long before the turn timeout."""
    setup_entry.runtime_data.idle_timeout = 0.2
    fake.stream = [message_added(), text_delta("One sec."), completed("One sec.")]
    fake.stall_after = 2
    result = await _converse(hass)
    assert result.response.speech["plain"]["speech"] == ERROR_SPEECH


async def test_spoken_errors_can_be_replaced(
    hass: HomeAssistant, fake: FakeHermes, config_entry: MockConfigEntry
) -> None:
    """An agent's own sentences replace the defaults, for example in another language."""
    update_agent(hass, config_entry, speech_unreachable="Hermes is niet bereikbaar.", speech_no_answer="Klaar.")
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    fake.responses_status = 503
    result = await _converse(hass)
    assert result.response.speech["plain"]["speech"] == "Hermes is niet bereikbaar."

    fake.responses_status = 200
    fake.stream = [*function_call("web_search", "{}"), *function_call_output("sunny"), completed("")]
    result = await _converse(hass)
    assert result.response.speech["plain"]["speech"] == "Klaar."

    fake.responses_status = 429  # not replaced: the default
    result = await _converse(hass)
    assert result.response.speech["plain"]["speech"] == BUSY_SPEECH


MARKDOWN_STREAM = [
    message_added(output_index=0),
    text_delta("**Sure**, let me ", output_index=0),
    text_delta("check [the forecast](https://weather.example/ams", output_index=0),
    text_delta(").", output_index=0),
    *function_call("web_search", '{"query": "weather"}'),
    *function_call_output("sunny"),
    text_delta("\n- It is *sunny*", output_index=0),
    text_delta(" and `18` degrees.", output_index=0),
    completed("ignored"),
]


async def test_markdown_is_removed_before_speech(
    hass: HomeAssistant, fake: FakeHermes, setup_entry: MockConfigEntry
) -> None:
    """Markup the model wrote anyway is not read out; the text before a tool call is still released."""
    fake.stream = MARKDOWN_STREAM
    result, deltas, turn = await _converse_listening(hass)
    assert [c.content for c in turn if c.role == "assistant"] == [
        "Sure, let me check the forecast.\n\n",
        "It is sunny and 18 degrees.",
    ]
    before_tool = deltas[: next(i for i, d in enumerate(deltas) if "tool_calls" in d)]
    assert "".join(d.get("content", "") for d in before_tool) == "Sure, let me check the forecast.\n\n"
    assert result.response.speech["plain"]["speech"] == "It is sunny and 18 degrees."


async def test_markdown_filter_can_be_turned_off(
    hass: HomeAssistant, fake: FakeHermes, config_entry: MockConfigEntry
) -> None:
    """With the option off the text reaches Home Assistant as Hermes wrote it."""
    update_agent(hass, config_entry, strip_markdown=False)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    fake.stream = MARKDOWN_STREAM
    result = await _converse(hass)
    assert result.response.speech["plain"]["speech"] == "- It is *sunny* and `18` degrees."


LONG = "x" * 5000


async def test_tool_arguments_are_shortened_in_the_chat_log(
    hass: HomeAssistant, fake: FakeHermes, setup_entry: MockConfigEntry
) -> None:
    """Arguments can hold file contents or secrets; the chat log keeps only the start of each string."""
    arguments = {"path": "/tmp/a", "content": LONG, "nested": {"lines": [LONG, 3]}}
    fake.stream = [
        *function_call("write_file", json.dumps(arguments)),
        *function_call_output("ok"),
        text_delta("Saved."),
        completed("Saved."),
    ]
    _result, _deltas, turn = await _converse_listening(hass)
    args = turn[0].tool_calls[0].tool_args
    assert args["path"] == "/tmp/a"
    assert args["content"] == "x" * 200 + "…"
    assert args["nested"] == {"lines": ["x" * 200 + "…", 3]}
    assert LONG not in str(turn)


async def test_tool_details_off_keeps_only_tool_names(
    hass: HomeAssistant, fake: FakeHermes, config_entry: MockConfigEntry
) -> None:
    """With tool details off neither arguments nor output reach the chat log, and speech still works."""
    update_agent(hass, config_entry, tool_details=False)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    fake.stream = [
        text_delta("One sec."),
        *function_call("terminal", '{"command": "cat /etc/secret"}'),
        *function_call_output("hunter2"),
        text_delta("Done."),
        completed("ignored"),
    ]
    result, deltas, turn = await _converse_listening(hass)
    ack, tool_result, _answer = turn
    assert (ack.tool_calls[0].tool_name, ack.tool_calls[0].tool_args) == ("terminal", {})
    assert tool_result.result.data == {"output": ""}
    assert "secret" not in str(turn) and "hunter2" not in str(turn)
    assert {"content": "\n\n"} in deltas
    assert result.response.speech["plain"]["speech"] == "Done."


async def test_two_agents_on_one_profile_have_their_own_settings(hass: HomeAssistant, fake: FakeHermes) -> None:
    """Each subentry is its own conversation entity with its own instructions and conversation prefix."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="hermes-agent",
        unique_id=fake.url,
        version=2,
        data={"url": fake.url, "api_key": API_KEY, "verify_ssl": True, "model": "hermes-agent"},
        subentries_data=[
            agent_subentry("Office", "office", instructions="Be thorough.", conversation_prefix="office"),
            agent_subentry("Kids room", "kids", instructions="Talk to a child.", conversation_prefix="kids"),
        ],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    for agent_id in ("conversation.office", "conversation.kids_room"):
        await conversation.async_converse(hass, "hi", None, Context(), agent_id=agent_id)
    assert [(r["instructions"], r["conversation"].split("-")[0]) for r in fake.requests] == [
        ("Be thorough.", "office"),
        ("Talk to a child.", "kids"),
    ]


async def test_auth_error_starts_reauth(hass: HomeAssistant, fake: FakeHermes, setup_entry: MockConfigEntry) -> None:
    """A rejected key mid-session gives a spoken error and starts reauth."""
    fake.responses_status = 401
    result = await _converse(hass)
    await hass.async_block_till_done()
    assert result.response.speech["plain"]["speech"] == AUTH_ERROR_SPEECH
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]
