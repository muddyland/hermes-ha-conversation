"""Tests for the HA-independent Hermes API client (api.py)."""

from __future__ import annotations

import asyncio
import json

import aiohttp
import pytest

from custom_components.hermes_conversation.api import (
    MAX_SSE_LINE_BYTES,
    HermesAuthError,
    HermesBusyError,
    HermesClient,
    HermesConnectionError,
    HermesResponseError,
    HermesTimeoutError,
    ResponseStreamReader,
    SSEParser,
    TextDelta,
    ToolCall,
    ToolOutput,
    is_plain_http_to_network,
    normalize_url,
    redact_url,
    url_has_credentials,
)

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
    sse,
    text_delta,
)

# --- SSE framing --------------------------------------------------------------------------------


def test_sse_parser_ignores_keepalive_comments_and_joins_multiline_data() -> None:
    """Comment lines are dropped, data lines join with newlines, blank line dispatches."""
    parser = SSEParser()
    raw = b': keepalive\n\nevent: a\ndata: line1\ndata: line2\nid: 7\n\n:keepalive\n\ndata: {"x": 1}\n\n'
    assert parser.feed(raw) == [("a", "line1\nline2"), (None, '{"x": 1}')]


def test_sse_parser_handles_frames_split_across_chunks_and_crlf() -> None:
    """Bytes may arrive split anywhere, even inside a UTF-8 character, with CRLF line ends."""
    parser = SSEParser()
    raw = 'event: response.output_text.delta\r\ndata: {"delta": "héllo"}\r\n\r\n'.encode()
    events = []
    for i in range(len(raw)):
        events += parser.feed(raw[i : i + 1])
    assert events == [("response.output_text.delta", '{"delta": "héllo"}')]


def test_sse_parser_skips_events_without_data_and_strips_one_space() -> None:
    """An event with no data lines is not dispatched; only one leading space is removed."""
    parser = SSEParser()
    assert parser.feed(b"event: ping\n\ndata:  two spaces\n\ndata:none\n\n") == [(None, " two spaces"), (None, "none")]


# --- Hermes Responses event handling -------------------------------------------------------------


def _events(reader: ResponseStreamReader, frames: list[bytes]) -> list[TextDelta | ToolCall | ToolOutput]:
    parser = SSEParser()
    out = []
    for frame in frames:
        for event, data in parser.feed(frame):
            out += reader.handle(event, data)
    return out


def _feed(reader: ResponseStreamReader, frames: list[bytes]) -> str:
    """Only the text the reader emits."""
    return "".join(event.text for event in _events(reader, frames) if isinstance(event, TextDelta))


def test_reader_yields_text_deltas_and_stops_at_completed() -> None:
    """Text deltas are yielded; anything after response.completed is ignored."""
    reader = ResponseStreamReader()
    frames = [b": keepalive\n\n", *simple_stream("Hi", " there."), text_delta("late")]
    assert _feed(reader, frames) == "Hi there."
    assert reader.done


def test_reader_reports_tool_call_and_output_between_text_of_recorded_stream() -> None:
    """A real Hermes stream: the acknowledgement, the tool call, its output, then the answer, in order."""
    events = _events(ResponseStreamReader(), recorded_stream())

    call_id = "toolu_0178nbb9rGNXBN9emv35ZcFp"
    assert events[:2] == [
        TextDelta("Let me look that up."),
        ToolCall(call_id, "web_search", {"query": "Amsterdam weather forecast December 4 2026"}),
    ]
    assert isinstance(events[2], ToolOutput)
    assert (events[2].call_id, events[2].name) == (call_id, "web_search")
    assert json.loads(events[2].output)["success"] is True
    assert events[3:] == [
        TextDelta(
            "\n\nTomorrow, Friday, Amsterdam looks grey and overcast, possibly misty, with light winds. The high "
            "will be about eight or nine degrees. Forecasts disagree on the overnight low, which could be anywhere "
            "from three to six degrees."
        )
    ]


def test_reader_reports_each_tool_once_even_without_text_before_it() -> None:
    """Parallel tool calls with no text first: each call and output once (added and done both arrive)."""
    frames = [
        *function_call("web_search", '{"query": "rain"}', call_id="a", output_index=0),
        *function_call("ha_get_state", '{"entity_id": "sun.sun"}', call_id="b", output_index=1),
        *function_call_output("Light rain tomorrow.", call_id="a", output_index=2),
        *function_call_output([{"type": "input_text", "text": "above_horizon"}], call_id="b", output_index=3),
        message_added(output_index=4),
        text_delta("Rain, and the sun is up.", output_index=4),
        completed("Rain, and the sun is up."),
    ]
    assert _events(ResponseStreamReader(), frames) == [
        ToolCall("a", "web_search", {"query": "rain"}),
        ToolCall("b", "ha_get_state", {"entity_id": "sun.sun"}),
        ToolOutput("a", "web_search", "Light rain tomorrow."),
        ToolOutput("b", "ha_get_state", "above_horizon"),
        TextDelta("Rain, and the sun is up."),
    ]


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ("not json", {"raw": "not json"}),
        ('["a list"]', {"raw": '["a list"]'}),
        ("", {}),
        ({"already": "parsed"}, {"already": "parsed"}),
    ],
)
def test_reader_keeps_tool_arguments_that_are_not_a_json_object_as_raw(arguments, expected) -> None:
    """Arguments are a dict for Home Assistant; anything that does not parse to one is passed as raw."""
    item = {"type": "function_call", "name": "terminal", "call_id": "c", "arguments": arguments}
    frame = sse("response.output_item.added", {"output_index": 0, "item": item})
    assert _events(ResponseStreamReader(), [frame]) == [ToolCall("c", "terminal", expected)]


def test_reader_tool_output_of_unknown_call_and_odd_output() -> None:
    """An output whose call was never seen gets the name 'unknown'; non-text output is JSON encoded."""
    frames = [*function_call_output({"ok": True}, call_id="x"), *function_call_output(None, call_id="y")]
    assert _events(ResponseStreamReader(), frames) == [
        ToolOutput("x", "unknown", '{"ok": true}'),
        ToolOutput("y", "unknown", ""),
    ]


def test_reader_speaks_completed_text_that_was_not_streamed_after_a_tool() -> None:
    """If the answer after a tool only shows up in response.completed, the part not yet spoken is emitted."""
    frames = [
        message_added(output_index=0),
        text_delta("Let me look that up.", output_index=0),
        *function_call("web_search", "{}"),
        *function_call_output("sunny"),
        completed("Let me look that up. It is sunny."),
    ]
    assert _feed(ResponseStreamReader(), frames) == "Let me look that up. It is sunny."


def test_reader_does_not_repeat_streamed_text_when_stream_ends_after_a_tool() -> None:
    """A stream that ends right after a tool output adds nothing; the ack is not spoken twice."""
    frames = [
        message_added(output_index=0),
        text_delta("Let me look that up.", output_index=0),
        *function_call("web_search", "{}"),
        *function_call_output("sunny"),
        completed("Let me look that up."),
    ]
    events = _events(ResponseStreamReader(), frames)
    assert [type(event) for event in events] == [TextDelta, ToolCall, ToolOutput]


def test_reader_skips_commentary_when_speak_progress_off() -> None:
    """Commentary message items (phase=commentary) are dropped by default."""
    reader = ResponseStreamReader(speak_progress=False)
    frames = [
        *commentary_item("One sec, I need to check a few things."),
        message_added(output_index=1),
        text_delta("It is 21 degrees."),
        completed("It is 21 degrees."),
    ]
    assert _feed(reader, frames) == "It is 21 degrees."


def test_reader_speaks_commentary_with_sentence_break_when_speak_progress_on() -> None:
    """Commentary text is emitted once (added + done), then a sentence break, then the answer."""
    reader = ResponseStreamReader(speak_progress=True)
    frames = [
        *commentary_item("One sec, I need to check a few things."),
        message_added(output_index=1),
        text_delta("It is 21 degrees."),
        completed("It is 21 degrees."),
    ]
    assert _feed(reader, frames) == "One sec, I need to check a few things.\nIt is 21 degrees."


def test_reader_adds_full_stop_to_commentary_without_punctuation() -> None:
    """Commentary that lacks sentence-ending punctuation gets '. ' style break so TTS pauses."""
    reader = ResponseStreamReader(speak_progress=True)
    frames = [
        *commentary_item("Checking the lights", item_id="c1", output_index=0),
        *commentary_item("Almost there!", item_id="c2", output_index=2),
        message_added(output_index=3),
        text_delta("Done.", output_index=3),
        completed("Done."),
    ]
    assert _feed(reader, frames) == "Checking the lights.\nAlmost there!\nDone."


def test_reader_handles_streamed_commentary_deltas() -> None:
    """Deltas that belong to a commentary item follow the speak_progress option too."""
    frames = [
        sse(
            "response.output_item.added",
            {
                "type": "response.output_item.added",
                "output_index": 0,
                "item": {"id": "c1", "type": "message", "phase": "commentary", "content": []},
            },
        ),
        text_delta("Let me look", item_id="c1", output_index=0),
        sse(
            "response.output_item.done",
            {
                "type": "response.output_item.done",
                "output_index": 0,
                "item": {
                    "id": "c1",
                    "type": "message",
                    "phase": "commentary",
                    "content": [{"type": "output_text", "text": "Let me look"}],
                },
            },
        ),
        message_added(output_index=1),
        text_delta("Found it.", output_index=1),
        completed("Found it."),
    ]
    assert _feed(ResponseStreamReader(speak_progress=False), frames) == "Found it."
    assert _feed(ResponseStreamReader(speak_progress=True), frames) == "Let me look.\nFound it."


def test_reader_matches_commentary_by_output_index_when_item_id_missing() -> None:
    """A delta without item_id is attributed via its output_index."""
    frames = [
        sse(
            "response.output_item.added",
            {"output_index": 0, "item": {"id": "c1", "type": "message", "phase": "commentary", "content": []}},
        ),
        sse("response.output_text.delta", {"output_index": 0, "delta": "thinking aloud"}),
        sse("response.output_text.delta", {"output_index": 1, "delta": "Answer."}),
        completed("Answer."),
    ]
    assert _feed(ResponseStreamReader(), frames) == "Answer."


def test_reader_falls_back_to_completed_output_when_no_deltas() -> None:
    """If no text was streamed, the final message text comes from the completed envelope."""
    reader = ResponseStreamReader()
    assert _feed(reader, [completed("Only at the end.")]) == "Only at the end."


def test_reader_ignores_completed_text_that_does_not_continue_the_streamed_text() -> None:
    """When response.completed disagrees with what was streamed, nothing is repeated or added."""
    frames = [message_added(), text_delta("Hi there."), completed("Something else entirely.")]
    assert _feed(ResponseStreamReader(), frames) == "Hi there."


@pytest.mark.parametrize(
    ("frame", "message"),
    [
        (failed("model exploded"), "model exploded"),
        (
            sse("response.cancelled", {"type": "response.cancelled", "response": {"status": "cancelled"}}),
            "cancelled",
        ),
        (sse("error", {"type": "error", "error": {"message": "rate limited"}}), "rate limited"),
        (sse("error", {"type": "error", "message": "flat message"}), "flat message"),
    ],
)
def test_reader_raises_on_failure_events(frame: bytes, message: str) -> None:
    """response.failed / response.cancelled / error raise HermesResponseError with the message."""
    with pytest.raises(HermesResponseError, match=message):
        _feed(ResponseStreamReader(), [message_added(), text_delta("partial"), frame])


def test_reader_ignores_unknown_events_and_bad_json() -> None:
    """hermes.status, reasoning and malformed data frames are skipped."""
    frames = [
        sse("hermes.status", {"kind": "waiting"}),
        b"event: response.output_text.delta\ndata: {not json\n\n",
        sse("response.reasoning_summary_text.delta", {"delta": "secret thoughts"}),
        *simple_stream("Fine."),
    ]
    assert _feed(ResponseStreamReader(), frames) == "Fine."


def test_reader_incomplete_status_ends_stream() -> None:
    """response.incomplete ends the stream, keeping the text so far."""
    reader = ResponseStreamReader()
    assert _feed(reader, [message_added(), text_delta("Half"), completed("Half", status="incomplete")]) == "Half"
    assert reader.done


# --- URL helper ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (" http://192.168.1.10:8642/v1/ ", "http://192.168.1.10:8642/v1"),
        ("http://host:8642/p/kitchen/v1", "http://host:8642/p/kitchen/v1"),
        ("HTTP://Host:8642/v1//", "http://host:8642/v1"),
    ],
)
def test_normalize_url(raw: str, expected: str) -> None:
    """Whitespace and trailing slashes go, scheme and host are lowercased."""
    assert normalize_url(raw) == expected


# --- HTTP client against a real aiohttp server ---------------------------------------------------


async def _collect(client: HermesClient, **kwargs) -> str:
    params = {"model": "hermes-agent", "text": "hi", "conversation": "homeassistant-abc", "instructions": "be brief"}
    params.update(kwargs)
    events = [event async for event in client.async_stream_response(**params)]
    return "".join(event.text for event in events if isinstance(event, TextDelta))


async def test_client_lists_models_with_bearer_auth(fake: FakeHermes) -> None:
    """GET /models returns the model ids and sends the API key as a bearer token."""
    fake.models = ["kitchen", "other"]
    async with aiohttp.ClientSession() as session:
        client = HermesClient(session, fake.url + "/", API_KEY)
        assert await client.async_get_models() == ["kitchen", "other"]
    assert fake.headers[0]["Authorization"] == f"Bearer {API_KEY}"


async def test_client_streams_response_over_http(fake: FakeHermes) -> None:
    """POST /responses sends the documented body and yields the streamed text."""
    fake.stream = [b": keepalive\n\n", *commentary_item("One sec."), *simple_stream("It's ", "sunny.")]
    fake.chunk_delay = 0.001
    async with aiohttp.ClientSession() as session:
        client = HermesClient(session, fake.url, API_KEY)
        assert await _collect(client) == "It's sunny."
        assert await _collect(client, speak_progress=True) == "One sec.\nIt's sunny."
    assert fake.requests[0] == {
        "model": "hermes-agent",
        "input": "hi",
        "conversation": "homeassistant-abc",
        "instructions": "be brief",
        "stream": True,
        "store": True,
    }


async def test_client_json_fallback(fake: FakeHermes) -> None:
    """A non-streaming JSON reply is accepted; commentary follows the option there too."""
    fake.json_body = {
        "status": "completed",
        "output": [
            {"type": "message", "phase": "commentary", "content": [{"type": "output_text", "text": "Checking"}]},
            {"type": "function_call", "name": "web_search", "arguments": "{}"},
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "All good."}]},
        ],
    }
    async with aiohttp.ClientSession() as session:
        client = HermesClient(session, fake.url, API_KEY)
        assert await _collect(client) == "All good."
        assert await _collect(client, speak_progress=True) == "Checking.\nAll good."


async def test_client_json_fallback_failed_status(fake: FakeHermes) -> None:
    """A failed JSON response raises HermesResponseError."""
    fake.json_body = {"status": "failed", "output": [], "error": {"message": "no credits"}}
    async with aiohttp.ClientSession() as session:
        with pytest.raises(HermesResponseError, match="no credits"):
            await _collect(HermesClient(session, fake.url, API_KEY))


async def test_client_failed_stream_raises(fake: FakeHermes) -> None:
    """A response.failed event surfaces as HermesResponseError."""
    fake.stream = [message_added(), text_delta("Par"), failed("provider down")]
    async with aiohttp.ClientSession() as session:
        with pytest.raises(HermesResponseError, match="provider down"):
            await _collect(HermesClient(session, fake.url, API_KEY))


async def test_client_stream_cut_without_terminal_event(fake: FakeHermes) -> None:
    """A stream that ends early keeps its text, but with no text at all it is a connection error."""
    async with aiohttp.ClientSession() as session:
        client = HermesClient(session, fake.url, API_KEY)
        fake.stream = [message_added(), text_delta("Partial answer")]
        assert await _collect(client) == "Partial answer"
        fake.stream = [b": keepalive\n\n"]
        with pytest.raises(HermesConnectionError):
            await _collect(client)


@pytest.mark.parametrize("status", [401, 403])
async def test_client_auth_errors(fake: FakeHermes, status: int) -> None:
    """A wrong key raises HermesAuthError on both endpoints; so does a 403."""
    async with aiohttp.ClientSession() as session:
        with pytest.raises(HermesAuthError):
            await HermesClient(session, fake.url, "wrong").async_get_models()
        fake.responses_status = status
        with pytest.raises(HermesAuthError):
            await _collect(HermesClient(session, fake.url, API_KEY))


async def test_client_server_error_is_connection_error(fake: FakeHermes) -> None:
    """5xx responses are connection errors (Hermes is unavailable)."""
    fake.models_status = 502
    fake.responses_status = 503
    async with aiohttp.ClientSession() as session:
        client = HermesClient(session, fake.url, API_KEY)
        with pytest.raises(HermesConnectionError):
            await client.async_get_models()
        with pytest.raises(HermesConnectionError):
            await _collect(client)


async def test_client_other_http_error_is_response_error(fake: FakeHermes) -> None:
    """Unexpected 4xx answers raise HermesResponseError."""
    fake.models_status = 404
    async with aiohttp.ClientSession() as session:
        with pytest.raises(HermesResponseError):
            await HermesClient(session, fake.url, API_KEY).async_get_models()


async def test_client_bad_models_payload_is_response_error(socket_enabled: None, aiohttp_server) -> None:
    """A /models body that is not the OpenAI list shape raises HermesResponseError."""
    from aiohttp import web

    async def handler(request):
        return web.Response(text="not json", content_type="text/plain")

    app = web.Application()
    app.router.add_get("/v1/models", handler)
    server = await aiohttp_server(app)
    async with aiohttp.ClientSession() as session:
        with pytest.raises(HermesResponseError):
            await HermesClient(session, str(server.make_url("/v1")), API_KEY).async_get_models()


async def test_client_connection_refused(socket_enabled: None) -> None:
    """Nothing listening raises HermesConnectionError."""
    async with aiohttp.ClientSession() as session:
        client = HermesClient(session, "http://127.0.0.1:9/v1", API_KEY)
        with pytest.raises(HermesConnectionError):
            await client.async_get_models()
        with pytest.raises(HermesConnectionError):
            await _collect(client)


async def test_client_timeout(fake: FakeHermes) -> None:
    """A turn that runs past the turn timeout raises HermesTimeoutError, a kind of connection error."""
    fake.stream = [message_added(), text_delta("slow"), completed("slow")]
    fake.chunk_delay = 0.5
    async with aiohttp.ClientSession() as session:
        with pytest.raises(HermesTimeoutError, match="within 0.2s") as err:
            await _collect(HermesClient(session, fake.url, API_KEY), timeout=0.2)
    assert isinstance(err.value, HermesConnectionError)


async def test_client_gives_up_on_a_silent_stream_before_the_turn_timeout(fake: FakeHermes) -> None:
    """No bytes at all for the idle timeout (Hermes sends keepalives): a dead connection, not a slow turn."""
    fake.stream = [message_added(), text_delta("Let me check."), completed("Let me check.")]
    fake.stall_after = 2
    async with aiohttp.ClientSession() as session:
        client = HermesClient(session, fake.url, API_KEY)
        client.idle_timeout = 0.2
        started = asyncio.get_running_loop().time()
        with pytest.raises(HermesConnectionError, match="sent nothing for 0.2s") as err:
            await _collect(client, timeout=20)
        assert asyncio.get_running_loop().time() - started < 5
    assert not isinstance(err.value, HermesTimeoutError)


async def test_client_keepalives_hold_a_slow_stream_open(fake: FakeHermes) -> None:
    """Keepalive comments count as activity, so a long tool call does not trip the idle timeout."""
    fake.stream = [message_added(), *[b": keepalive\n\n"] * 6, text_delta("Done."), completed("Done.")]
    fake.chunk_delay = 0.1
    async with aiohttp.ClientSession() as session:
        client = HermesClient(session, fake.url, API_KEY)
        client.idle_timeout = 0.4
        assert await _collect(client, timeout=20) == "Done."


async def test_client_busy_is_its_own_error(fake: FakeHermes) -> None:
    """HTTP 429 (the concurrent run cap) raises HermesBusyError, a kind of response error."""
    fake.responses_status = 429
    async with aiohttp.ClientSession() as session:
        with pytest.raises(HermesBusyError, match="429") as err:
            await _collect(HermesClient(session, fake.url, API_KEY))
    assert isinstance(err.value, HermesResponseError)


async def test_client_does_not_follow_redirects(fake: FakeHermes, aiohttp_server) -> None:
    """A redirect is an error: the key and the conversation only ever go to the configured URL."""
    other = FakeHermes()
    other_server = await aiohttp_server(other.app())
    fake.redirect_to = str(other_server.make_url("/v1/models"))
    async with aiohttp.ClientSession() as session:
        client = HermesClient(session, fake.url, API_KEY)
        with pytest.raises(HermesResponseError, match="redirect"):
            await client.async_get_models()
        fake.redirect_to = str(other_server.make_url("/v1/responses"))
        with pytest.raises(HermesResponseError, match="redirect"):
            await _collect(client)
    assert other.headers == [] and other.requests == []


@pytest.mark.parametrize(("body", "message"), [("{not json", "not valid JSON"), ("[1, 2]", "not a JSON object")])
async def test_client_json_fallback_with_a_broken_body(fake: FakeHermes, body: str, message: str) -> None:
    """A JSON reply that cannot be used is a HermesResponseError, not a stray ValueError."""
    fake.raw_json_body = body
    async with aiohttp.ClientSession() as session:
        with pytest.raises(HermesResponseError, match=message):
            await _collect(HermesClient(session, fake.url, API_KEY))


def test_sse_parser_refuses_an_endless_line() -> None:
    """A line that never ends is cut off instead of filling memory."""
    parser = SSEParser()
    assert parser.feed(b"data: ok\n\n" + b"x" * MAX_SSE_LINE_BYTES) == [(None, "ok")]
    with pytest.raises(HermesResponseError, match="too long"):
        parser.feed(b"x")


def test_url_helpers() -> None:
    """Credentials and query strings stay out of what is shown; plain http to another host is detected."""
    assert url_has_credentials("https://user:pw@hermes.lan/v1")
    assert url_has_credentials("https://user@hermes.lan/v1")
    assert not url_has_credentials("https://hermes.lan/v1")
    assert redact_url("https://user:pw@hermes.lan:8443/p/voice/v1?token=abc") == "https://hermes.lan:8443/p/voice/v1"
    assert redact_url("http://127.0.0.1:8642/v1") == "http://127.0.0.1:8642/v1"

    for url in ("http://192.168.1.10:8642/v1", "http://hermes.lan/v1", "http://[fd00::1]:8642/v1"):
        assert is_plain_http_to_network(url), url
    for url in ("https://hermes.lan/v1", "http://127.0.0.1:8642/v1", "http://localhost:8642/v1", "http://[::1]/v1"):
        assert not is_plain_http_to_network(url), url


async def test_client_display_url_hides_credentials(fake: FakeHermes) -> None:
    """The URL used in logs carries no credentials, whatever the stored URL holds."""
    async with aiohttp.ClientSession() as session:
        client = HermesClient(session, "https://user:pw@hermes.lan/v1", API_KEY)
    assert client.display_url == "https://hermes.lan/v1"


async def test_client_does_not_send_key_when_empty(fake: FakeHermes) -> None:
    """With no API key configured no Authorization header is sent."""
    async with aiohttp.ClientSession() as session:
        with pytest.raises(HermesAuthError):
            await HermesClient(session, fake.url, "").async_get_models()
    assert "Authorization" not in fake.headers[0]


def test_reader_edge_cases() -> None:
    """Non-object JSON is ignored, empty commentary adds no break, a plain-string error is used as is."""
    reader = ResponseStreamReader(speak_progress=True)
    frames = [b"data: [1, 2]\n\n", *commentary_item("  "), *simple_stream("Ok.")]
    assert _feed(reader, frames) == "Ok."
    with pytest.raises(HermesResponseError, match="plain string"):
        _feed(ResponseStreamReader(), [sse("error", {"error": "plain string"})])


async def test_client_models_timeout(socket_enabled: None, aiohttp_server) -> None:
    """A /models call that hangs raises HermesConnectionError."""
    from aiohttp import web

    async def handler(request):
        await asyncio.sleep(1)
        return web.json_response({"data": []})

    app = web.Application()
    app.router.add_get("/v1/models", handler)
    server = await aiohttp_server(app)
    async with aiohttp.ClientSession() as session:
        with pytest.raises(HermesConnectionError, match="Timed out"):
            await HermesClient(session, str(server.make_url("/v1")), API_KEY).async_get_models(timeout=0.1)
