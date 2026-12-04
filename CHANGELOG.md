# Changelog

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
