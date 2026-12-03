# Architecture

This describes what happens on one Assist turn, how the integration reads Hermes's event stream, how Home
Assistant conversations map onto Hermes conversations, and how failures reach the user. The code is in
`custom_components/hermes_conversation/`: `api.py` is the HTTP client and SSE parser (no Home Assistant
imports), `conversation.py` the conversation entity, `config_flow.py` setup and options.

## Request flow

1. The Assist pipeline produces text, from speech-to-text or the Assist dialog. If the pipeline has *Prefer
   handling commands locally* enabled and a built-in intent matches, Home Assistant answers itself and Hermes
   is not called.
2. Home Assistant calls the entity's `_async_handle_message(user_input, chat_log)`. The chat log carries the
   Home Assistant conversation id.
3. The entity sends one request:

   ```http
   POST {url}/responses
   Authorization: Bearer <api key>
   Content-Type: application/json

   {
     "model": "<model id from /models>",
     "input": "<the user's sentence>",
     "conversation": "<prefix>-<Home Assistant conversation id>",
     "instructions": "<Instructions option>\n\n<extra system prompt>\n\n<request context>",
     "stream": true,
     "store": true
   }
   ```

   `model` is the id `GET {url}/models` returned when the entry was set up (the profile name). Only the new
   sentence is sent; Hermes supplies the history (see below). `instructions` is layered on top of the
   profile's own system prompt, it does not replace it. It is made of up to three parts, separated by a blank
   line and each left out when empty: the Instructions option, Home Assistant's extra system prompt for this
   turn (set by automations, for example `assist_satellite.start_conversation`), and the
   [request context](#request-context) line.
4. Hermes runs the turn: model calls, tool calls, more model calls. It streams Server-Sent Events while it
   works.
5. The entity feeds text deltas and Hermes's tool calls into the chat log as they arrive
   (`chat_log.async_add_delta_content_stream`). The entity declares streaming support, so the pipeline can
   start text-to-speech on the first sentences while Hermes is still producing the rest (see
   [Tool calls and streaming text-to-speech](#tool-calls-and-streaming-text-to-speech)).
6. When the stream completes, the entity builds the result from the chat log
   (`conversation.async_get_result_from_chat_log`). If the reply ends with a question, Home Assistant marks
   the conversation as continuing, and satellites that support it listen again without a wake word.

## Request context

Hermes can start work that outlives the turn: a background job, a reminder, a long task it reports on later.
To answer the user where they are, it has to know which satellite the request came from, so it can call
`assist_satellite.announce`, `assist_satellite.ask_question` or `assist_satellite.start_conversation` on that
entity (through whatever Home Assistant tool the profile has). Home Assistant passes this on every turn in
`ConversationInput` (`conversation/models.py` in 2026.12): `satellite_id` is the satellite's entity id and
`device_id` its device; `assist_satellite/entity.py` sets both when it starts the pipeline. A request typed
in the Assist dialog has neither.

The entity turns them into one line at the end of `instructions`:

```text
Request context: Home Assistant satellite assist_satellite.kitchen_voice_pe_assist_satellite ("Kitchen HA Voice"), area Kitchen, device Kitchen Voice PE, language en.
```

| Part | Source | Left out when |
|---|---|---|
| `Home Assistant satellite <entity id> ("<name>")` | `satellite_id`; the name is the `friendly_name` of its state | no `satellite_id` (the name alone: no state or no friendly name) |
| `area <name>` | the satellite entity's effective area (`entity_registry.async_get_effective_area_id`: its own area, else its device's), else the device's (`device_registry.async_get_effective_area_id`), named from the area registry | no area found |
| `device <name>` | `device_id`, or else the satellite entity's device, from the device registry (name set by the user, else the integration's name) | no device, or it has no name |
| `language <code>` | `language` of the turn | the line is left out entirely |

There is no line when no satellite, area or device name is known, which covers every typed request. The line
is the same on every turn of a conversation and costs a few dozen tokens. The **Send request context** option
(on by default) turns it off, for example for a profile that should not learn room names.

The area follows the order Home Assistant's own pipeline uses to decide whether targets are "in the satellite's
area" (`_get_all_targets_in_satellite_area` in `assist_pipeline/default_pipeline.py`): the satellite entity
first, then the device.

## SSE handling

The response is `text/event-stream`. The parser in `api.py` works line by line and turns the events into
`TextDelta` (text to speak), `ToolCall` (call id, tool name, arguments) and `ToolOutput` (call id, tool name,
output text), in stream order:

- `event: <name>` sets the event type, `data: <json>` lines are collected (several `data:` lines are joined
  with newlines, as SSE specifies), and a blank line ends the event.
- Lines starting with `:` are comments. Hermes sends `: keepalive` whenever nothing else has been sent for
  10 seconds, which happens during long tool calls. They are ignored; they only keep the connection busy.
- `response.output_item.added` announces each output item (messages, function calls, reasoning). The parser
  records message items that carry `"phase": "commentary"`, by `item_id` and `output_index`.
- `response.output_text.delta` carries text in its `delta` field. Text for the final answer is always
  yielded. Text for a commentary item is handled by the **Speak progress** option:
  - on (default): yielded too, so the commentary is spoken ahead of the final answer. Commentary is what the
    model writes alongside its tool calls, for example "One sec, I need to check a few things". The default
    instructions ask the model to say one short sentence before using a tool, so on a slow turn the user
    hears that something is happening instead of silence.
  - off: skipped, and only the final answer is spoken.

  Hermes never merges commentary into the final answer item, so this is a clean split. Commentary exists
  only while the profile's `display.interim_assistant_messages` is enabled for the API server (the default);
  with it disabled there is nothing to speak and the option has no effect.
- A `function_call` output item (`response.output_item.added`, then `.done`) is a tool Hermes runs: it
  becomes one `ToolCall` per `call_id`, on whichever of the two events arrives first. `arguments` is a JSON
  string; if it does not parse to an object it is passed on as `{"raw": "<the string>"}`.
- A `function_call_output` item is that tool's result: one `ToolOutput` per `call_id`, with the text of its
  `input_text` parts (or the string itself) and the name of the matching call.
- With Claude models the acknowledgement before a tool is not commentary: it is ordinary text on the answer
  message (`output_index` 0), then the `function_call` and `function_call_output` items, then more text
  deltas on the same message item with the answer.
- `response.completed` ends the stream. Its `output` holds the full answer text; whatever part of it was
  not streamed as deltas is emitted then (all of it if nothing was streamed). If it does not continue the
  streamed text, nothing is added.
- `response.failed`, `response.cancelled` and `error` raise `HermesResponseError` with the message from the
  event. A turn Hermes stopped at its iteration budget completes with `status: "incomplete"` and still carries
  a usable wrap-up, so it is treated as an answer.
- Other events (reasoning summaries, `response.created`, other `.done` events) are ignored.

If the server answers with `Content-Type: application/json` instead of a stream, the client reads the
non-streaming response body and takes the text of the assistant `message` output items, applying the same
commentary rule.

## Tool calls and streaming text-to-speech

Home Assistant's Assist pipeline (`assist_pipeline/default_pipeline.py`, `STREAM_RESPONSE_CHARS = 60` in
2026.12) does not stream every reply to text-to-speech. It listens to the chat log deltas and starts
streaming only once the assistant text passes 60 characters, or when a delta with `tool_calls` arrives after
some text. Until then it waits and speaks the whole reply at the end. A short acknowledgement such as "Let me
look that up." (20 characters) followed by a 20 second web search would therefore only be heard together with
the answer.

So `conversation.py` reports Hermes's tools to the chat log the way Home Assistant expects for tools an
agent runs itself:

- `ToolCall` → `{"tool_calls": [llm.ToolInput(id=call_id, tool_name=..., tool_args=..., external=True)]}`,
  part of the current assistant message. `external=True` tells the chat log not to run the tool (there is no
  LLM API on the chat log, and none is needed for external calls).
- `ToolOutput` → `{"role": "tool_result", "tool_call_id": ..., "tool_name": ..., "result":
  llm.ToolResult(data={"output": ...})}`, with the output cut to 500 characters. It is only kept for the chat
  log display and debugging; Hermes keeps the real history.
- Text after a tool result starts a new assistant message (`{"role": "assistant"}`), with leading whitespace
  removed. The pipeline puts a space between assistant messages itself.

Text, then a tool call, is what makes the pipeline start streaming, so the acknowledgement is spoken while
Hermes is still working. The turn's result (`conversation.async_get_result_from_chat_log`) is the last
assistant message, the answer after the last tool; the earlier text was already spoken by the stream.

`async_get_result_from_chat_log` raises if the chat log ends with a tool result. If Hermes finishes right
after a tool with no further text (and none in `response.completed` that was not streamed), the entity adds
a last assistant message, "Hermes finished without saying anything more.", so the turn still has a spoken
result.

## Conversations and sessions

The `conversation` field names a Hermes conversation: `<prefix>-<Home Assistant conversation id>`, prefix
`homeassistant` by default. Hermes chains each request to the latest stored response under that name, so the
model sees the whole exchange, including earlier tool calls and their results, while Home Assistant sends only
the new sentence. A named conversation is one Hermes session and shows up as one entry in the Hermes
dashboard and session history.

Consequences:

- **Home Assistant decides when a conversation ends.** It keeps a conversation id for 5 minutes after the
  last turn (`CONVERSATION_TIMEOUT` in Home Assistant's chat session helper). After that, the next sentence
  gets a new id, which is a new Hermes conversation with no history. "What about tomorrow?" ten minutes
  after asking about the weather has no context.
- **Memory is profile-wide.** Hermes's long-term memory (and skills, and anything tools persist) belongs to
  the profile, not to the conversation. Whatever one voice conversation stores, every later conversation on
  that profile — voice or not — can recall. Use a dedicated voice profile if that is not wanted.
- **All satellites share the profile.** Separate rooms get separate Home Assistant conversation ids and
  therefore separate Hermes conversations, but the same tools and memory.
- **The prefix separates installations.** Two Home Assistant instances talking to one profile could in
  principle produce the same conversation id; give them different prefixes.
- Stored responses accumulate in the profile's response store like any other API client's. Hermes bounds
  and prunes it; the integration does not delete anything.

## Timeouts

- **Turn timeout** (option, default 120 s, 10–600): the longest the entity waits for a turn, from sending
  the request to `response.completed`. Tool-heavy turns can take minutes; raise it if long tasks are cut
  off, lower it if a hung server should fail fast. Keepalive comments do not end a turn, so they do not
  extend it either.
- **Setup check**: `GET /models` during the config flow uses a short timeout so a wrong host fails quickly.
- A timeout is reported like a connection failure (below). The turn may still finish on the Hermes side; its
  result is stored under the conversation name, so the next sentence in the same conversation sees it.

## Error mapping

| Where | Condition | Result |
|---|---|---|
| Config flow | HTTP 401 / 403 from `/models` | `invalid_auth` |
| Config flow | Connection refused, DNS failure, TLS failure, timeout, HTTP 5xx | `cannot_connect` |
| Config flow | Anything else (unexpected status, unparsable body) | `unknown` |
| Config flow | URL already configured (normalised) | abort `already_configured` |
| Turn | HTTP 401 / 403 → `HermesAuthError` | Spoken error; reauthentication is requested so a new key can be entered |
| Turn | Network error, timeout, HTTP 5xx → `HermesConnectionError` | Spoken error, e.g. "Sorry, I couldn't reach Hermes." |
| Turn | `response.failed` / `response.cancelled` / `error` event, or a 4xx other than auth → `HermesResponseError` | Spoken error |

A spoken error is an `IntentResponse` with `async_set_error(IntentResponseErrorCode.UNKNOWN, ...)` and a short
sentence suitable for text-to-speech. The full cause goes to the Home Assistant log under
`custom_components.hermes_conversation`. The API key is never logged, and diagnostics downloads redact it.
Text already spoken before a mid-stream failure stays in the chat log.
