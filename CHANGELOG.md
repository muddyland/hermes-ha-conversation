# Changelog

## 0.1.1 (Unreleased)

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
