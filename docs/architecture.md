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
     "instructions": "<Instructions option>",
     "stream": true,
     "store": true
   }
   ```

   `model` is the id `GET {url}/models` returned when the entry was set up (the profile name). Only the new
   sentence is sent; Hermes supplies the history (see below). `instructions` is layered on top of the
   profile's own system prompt, it does not replace it.
4. Hermes runs the turn: model calls, tool calls, more model calls. It streams Server-Sent Events while it
   works.
5. The entity feeds text deltas into the chat log as they arrive (`chat_log.async_add_delta_content_stream`).
   The entity declares streaming support, so the pipeline can start text-to-speech on the first sentences
   while Hermes is still producing the rest.
6. When the stream completes, the entity builds the result from the chat log
   (`conversation.async_get_result_from_chat_log`). If the reply ends with a question, Home Assistant marks
   the conversation as continuing, and satellites that support it listen again without a wake word.

## SSE handling

The response is `text/event-stream`. The parser in `api.py` works line by line:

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
- `response.completed` ends the stream.
- `response.failed`, `response.cancelled` and `error` raise `HermesResponseError` with the message from the
  event. A turn Hermes stopped at its iteration budget completes with `status: "incomplete"` and still carries
  a usable wrap-up, so it is treated as an answer.
- Other events (function call items, reasoning summaries, `response.created`, `.done` events) are not
  spoken and are ignored.

If the server answers with `Content-Type: application/json` instead of a stream, the client reads the
non-streaming response body and takes the text of the assistant `message` output items, applying the same
commentary rule.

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
