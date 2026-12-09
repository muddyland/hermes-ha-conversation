# Changelog

## 0.3.0 (Unreleased)

Upgrading from 0.2: the existing entry is migrated on the first start. Its agent keeps its entity id, its
device and all its settings, so voice assistants that use it need no change. The settings moved from the
integration's Configure dialog to the agent (see below).

- **Several agents per profile.** A conversation agent is now a subentry of the integration entry, with its
  own name, instructions and settings. Add more with **Add conversation agent**, for example a terse one for
  the office and a patient one for the children's room, both on the same Hermes profile.
- **Conversation memory** option: how long Hermes keeps the thread. Besides the Home Assistant conversation
  (which ends after five idle minutes) a satellite can keep one conversation per day, or one that never
  resets, so a follow-up an hour later still has its context.
- **Markdown is removed before speech** (new option, on by default): asterisks, backticks, heading and list
  markers and link addresses a model writes despite the instructions are no longer read out.
- **A dead connection is noticed within a minute.** Hermes sends a keepalive every 10 seconds while a turn
  runs; a stream that sends nothing for 60 seconds now ends the turn instead of waiting for the whole turn
  timeout (up to 10 minutes).
- **Clearer spoken errors.** A turn that runs past the timeout says so ("that took too long"), and Hermes at
  its limit of concurrent runs (HTTP 429) says it is busy, instead of "couldn't reach Hermes" and "ran into a
  problem". Every spoken error can be replaced per agent, for example with a sentence in another language.
- **Hermes can control the home** option, for a profile with tools of its own for Home Assistant (an MCP
  server, for example). The agent then declares that it controls the home, so Assist no longer says it
  cannot, and questions about states and requests to find and play media go to Hermes even when commands are
  handled locally first. The request context also names the floor and the device id and tells the model to
  act on the room the request came from, because a tool called over MCP gets no device context from Home
  Assistant. Off by default.
- The request context names the signed-in user for requests typed in the Assist dialog or sent from the app
  (`user Alice`). Satellite requests carry no user and are unchanged.
- **Reconfigure**: the URL, the API key and certificate checking can be changed without removing the entry.
  A renamed profile is followed automatically: the model id is refreshed from `/models` at every start.
- Security:
  - Tool arguments are shortened to 200 characters per value in Home Assistant's conversation log, as tool
    output already was (500). They can hold file contents or command lines. The new **Record tool details**
    option keeps only the tool names.
  - Redirects are not followed, so the API key and the conversation only go to the configured URL.
  - A URL with `user:password@` is refused. One stored by an older version is shown without it in logs and
    diagnostics.
  - Diagnostics no longer include the instructions text.
  - Adding an `http://` URL to another machine asks for confirmation first, because the key and everything
    said travel unencrypted.
- A non-streaming reply that is not valid JSON, or not a JSON object, is a spoken error instead of an
  unhandled exception. A single stream line is limited to 16 MiB.
- The integration has an icon (`brand/icon.png`, a speech bubble with a wing), drawn by
  `scripts/make_icon.py`.
- Home Assistant 2026.12 replaced HACS with its built-in Marketplace. The README and the setup skill say so,
  and `hacs.json` (which the Marketplace still reads under that name) drops `render_readme`, which it does
  not read.
- `scripts/validate.py` also checks that the version in `pyproject.toml` matches the manifest, that
  `hacs.json` holds only keys the Marketplace reads, and that the icon is a square PNG.

## 0.2.1 (Unreleased)

- The acknowledgement before a tool call ("Let me look that up.") is now spoken while the tool runs with
  streaming text-to-speech engines such as Home Assistant Cloud and Wyoming. These engines split text into
  sentences with sentence_stream, which holds a sentence back until the next one starts or a blank line
  follows, so the acknowledgement used to wait until the first word of the answer arrived. Text right before
  a tool call now ends with a blank line, which releases it at once.

## 0.2.0

- Hermes is told where a voice request came from: a `Request context:` line after the instructions names the
  Assist satellite entity (with its friendly name), its area, its device and the language, for example
  `Request context: Home Assistant satellite assist_satellite.kitchen_voice_pe_assist_satellite ("Kitchen HA
  Voice"), area Kitchen, device Kitchen Voice PE, language en.` A job Hermes runs in the background can use
  the entity id to answer on the same satellite later (`assist_satellite.announce`, `ask_question`,
  `start_conversation`). The area comes from the satellite entity, or else its device. Unknown parts are left
  out, and typed requests without a satellite or device get no line at all.
- New option Send request context (on by default) to switch the line off. Your own instructions and Home
  Assistant's extra system prompt are sent as before, ahead of the context line.
- Hermes's tool calls and their results are reported to Home Assistant's chat log as external tool calls.
  Assist only starts streaming text-to-speech after 60 characters or after text followed by a tool call, so
  this is what gets a short acknowledgement ("Let me look that up.") spoken before the tool runs rather than
  together with the answer. A turn that ends right after a tool without more text gets a short spoken
  fallback instead of an error.
- Version bump so an updated install shows up in Home Assistant (0.1.0 was installed before this fix).

## 0.1.0 (2026-12-03)

First release.

- Conversation agent for Home Assistant 2026.12 backed by a Hermes Agent profile's API server
  (`POST /v1/responses`), set up from the UI with URL, API key and SSL verification.
- Each Home Assistant conversation maps to a named Hermes conversation (`<prefix>-<conversation id>`), so
  Hermes keeps the history and Home Assistant sends only the new sentence.
- Replies stream into Assist as they are generated, so text-to-speech can start early. Keepalive comments
  during long tool calls are ignored.
- Hermes's commentary (what the model says alongside tool calls) is spoken ahead of the answer; the
  Speak progress option turns that off.
- Options: instructions for spoken replies, speak progress, turn timeout, conversation prefix.
- Authentication, connection and Hermes-side failures become a short spoken error, with details in the log.
- Diagnostics download with the API key redacted.
