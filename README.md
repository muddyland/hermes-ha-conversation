# Hermes Conversation for Home Assistant

A Home Assistant custom integration that makes a [Hermes Agent](https://hermes-agent.nousresearch.com/docs)
profile an Assist conversation agent. You talk to a voice satellite (or type in the Assist dialog), Home
Assistant turns the speech into text, and this integration sends that text to the Hermes API server. Hermes
runs the turn with the profile's own model, tools, skills and memory, and streams the reply back for Home
Assistant to speak.

Hermes runs its tools on its own side. The integration does not expose Home Assistant's LLM API to Hermes; if
you want Hermes to control devices, give the profile a tool for that (for example a Home Assistant MCP server).

## How it works

```
 voice satellite                Home Assistant                              Hermes
 ───────────────     ──────────────────────────────────────     ─────────────────────────────────
  wake word,          Assist pipeline
  audio ──────────►   speech-to-text
                        │ text
                        ▼
                      local intents ──(matched)──► answer        (only with "Prefer handling
                        │ (not matched)                            commands locally" enabled)
                        ▼
                      hermes_conversation ── POST /v1/responses ──► API server for one profile
                        ▲                     conversation =          runs the turn: model,
                        │                     "homeassistant-<id>"    tools, skills, memory
                        └──── SSE text deltas, tool calls ◄───────────┘
                        │
                        ▼
                      text-to-speech
  audio ◄──────────── (streams as text arrives)
```

Each Assist conversation maps to a named Hermes conversation, `<prefix>-<Home Assistant conversation id>`.
Hermes keeps the history for that name on the server, so Home Assistant sends only the new sentence on each
turn. The reply is streamed, so text-to-speech can start before Hermes has finished. Hermes's tool calls are
passed on to Home Assistant as external tool calls: Assist only starts speaking a reply early once it has more
than 60 characters or text followed by a tool call, so this is what gets a short "Let me look that up." spoken
while the tool runs instead of together with the answer. Voice requests also tell Hermes which satellite, area
and device they came from, so it can answer later on the same satellite. See
[docs/architecture.md](docs/architecture.md) for the request flow, event handling and error mapping.

## Requirements

- Home Assistant 2026.12.0 or newer.
- Hermes Agent with the API server enabled for the profile you want to talk to, reachable from Home
  Assistant over the network, with an API key set.

On the Hermes side, in the profile's `.env`:

```bash
API_SERVER_ENABLED=true
API_SERVER_KEY=<a long random string>
API_SERVER_HOST=0.0.0.0     # default 127.0.0.1 only accepts local connections
API_SERVER_PORT=8642        # default
```

Binding to anything other than 127.0.0.1 requires a key. The skill in
[`skill/hermes-ha-voice-setup`](skill/hermes-ha-voice-setup) walks a Hermes agent through this setup,
including a dedicated voice profile.

## Installation

### Manual

1. Copy `custom_components/hermes_conversation` from this repository into `/config/custom_components/` on
   your Home Assistant host, so that `/config/custom_components/hermes_conversation/manifest.json` exists.
2. Restart Home Assistant.

### From a CI build

Each pipeline's `package` job produces `hermes_conversation-<version>-<commit>.zip` (and
`hermes_conversation-<version>.zip` attached to the release on a tag). The zip contains the
`hermes_conversation/` directory: unzip it inside `/config/custom_components/` and restart Home Assistant.

### HACS

HACS installs custom repositories from GitHub only. If this repository is mirrored to GitHub, add the mirror
in HACS as a custom repository of type *Integration*. `hacs.json` is set up for that; it does nothing on
GitLab.

## Configuration

Go to **Settings → Devices & services → Add integration → Hermes Conversation** and enter:

| Field | Description |
|---|---|
| URL | The profile's API base URL, ending in `/v1`. |
| API key | The profile's `API_SERVER_KEY`. |
| Verify SSL certificate | Check the server certificate on `https://` URLs. On by default. |

URL forms:

- `http://192.168.1.10:8642/v1` — a profile with its own API server (the default profile, or one with
  `gateway.standalone: true` and its own port).
- `http://192.168.1.10:8642/p/<profile>/v1` — a secondary profile served through the default profile's
  multiplexing gateway. Use that profile's own `API_SERVER_KEY`, not the default profile's.
- `https://hermes.example.lan/v1` — behind a TLS reverse proxy (see [Serving over TLS](#serving-over-tls)).

The integration checks the URL and key with `GET <url>/models` before saving. The entry is named after the
model id the server advertises, which is the profile name (`hermes-agent` for the default profile). Add the
integration once per profile if you want more than one agent.

### Options

Open the integration's **Configure** dialog to change:

| Option | Default | Description |
|---|---|---|
| Instructions | Short spoken replies: no markdown, lists or URLs; the user is talking through a voice assistant; say one short sentence before using a tool. | Sent as `instructions` on every request. Hermes layers it on top of the profile's own system prompt. |
| Speak progress | On | Speak Hermes's commentary — the short text the model writes alongside tool calls, such as "One sec, I need to check a few things" — ahead of the final answer. Off: only the final answer is spoken. |
| Send request context | On | Add a line to the instructions saying which satellite, area and device a voice request came from, and its language (see [Which satellite asked](#which-satellite-asked)). Off: nothing is added. |
| Timeout | 120 s (10–600) | Longest the integration waits for a turn to finish. Tool-heavy turns can take a while. |
| Conversation prefix | `homeassistant` | Prefix of the Hermes conversation name. Change it if several Home Assistant instances talk to the same profile. |

Speak progress only has something to speak if the profile sends commentary: leave
`display.interim_assistant_messages` enabled for the profile's API server (it is on by default; setting it to
`false` under `display:` or `display.platforms.api_server` suppresses commentary).

### Which satellite asked

With Send request context on, a request from a voice satellite ends its instructions with a line like:

```text
Request context: Home Assistant satellite assist_satellite.kitchen_voice_pe_assist_satellite ("Kitchen HA Voice"), area Kitchen, device Kitchen Voice PE, language en.
```

Hermes can then answer where the user is, also later: a background job that finishes after the turn can speak
its result on the same satellite with `assist_satellite.announce` (or ask a follow-up with
`assist_satellite.ask_question` / `assist_satellite.start_conversation`), given a Home Assistant tool that can
call services. Parts Home Assistant does not know (no area, no friendly name) are left out; requests typed in
the Assist dialog have no satellite or device and get no line. See
[docs/architecture.md](docs/architecture.md#request-context) for where each part comes from.

### Serving over TLS

The Hermes API server has no TLS of its own. To use an `https://` URL, keep the API server on
`127.0.0.1` and put a reverse proxy in front of it. Two settings matter:

- **No buffering** (`proxy_buffering off` in nginx). Replies are Server-Sent Events; a buffering proxy holds
  back the acknowledgement until the answer is done, so nothing is spoken early.
- **A read timeout of at least 660 s.** Hermes only sends keepalive comments during a long tool call, and the
  integration's turn timeout goes up to 600 s; the proxy must not give up first.

nginx example, inside the `server` block that holds the certificate for `hermes.example.lan`:

```nginx
location /v1/ {
    proxy_pass http://127.0.0.1:8642;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header Connection "";
    proxy_buffering off;
    proxy_cache off;
    proxy_read_timeout 660s;
    proxy_send_timeout 660s;
    allow 192.0.2.10;    # the Home Assistant host
    deny all;
}
```

Use `location /p/` as well (same settings) for profiles served through the multiplexing gateway. Home Assistant
then uses `https://hermes.example.lan/v1` with Verify SSL certificate on.

### Use it in an Assist pipeline

1. **Settings → Voice assistants**, open (or add) an assistant.
2. Set **Conversation agent** to the Hermes Conversation entity.
3. Turn on **Prefer handling commands locally** if you want Home Assistant's built-in intents ("turn on the
   kitchen light", timers) handled locally and fast, with everything else going to Hermes. With it off, every
   sentence goes to Hermes.
4. Pick speech-to-text and text-to-speech engines as usual, and assign the assistant to your satellites.

## Security

- **Anyone in earshot of a satellite can use the profile's tools.** Whatever the profile can do — run shell
  commands, read files, send messages, spend API credits — a guest or a TV in the room can ask it to do. Use a
  dedicated voice profile with a restricted toolset (`hermes tools` for that profile, or
  `platform_toolsets.api_server` in its `config.yaml`), and keep approvals on for anything destructive.
- **Memory is per profile.** A dedicated voice profile also keeps what is said in the living room out of the
  memory your other conversations use.
- **The key travels in plain text over `http://`.** On a LAN, anyone who can sniff traffic between Home
  Assistant and Hermes can read the key and the conversation. Put Hermes behind a TLS reverse proxy and use an
  `https://` URL if that matters on your network ([Serving over TLS](#serving-over-tls)).
- The API key is stored in Home Assistant's config entry storage and redacted in diagnostics downloads. It is
  never logged.

## Troubleshooting

| Symptom | Check |
|---|---|
| "Failed to connect" when adding | Is the API server listening on a non-loopback address (`API_SERVER_HOST=0.0.0.0`)? `curl http://<host>:8642/v1/health` from the Home Assistant host. Firewall. |
| "Invalid authentication" | The key must be the profile's `API_SERVER_KEY`. For `/p/<profile>/v1` URLs, the secondary profile's key. Restart the Hermes gateway after changing `.env`. |
| Assist says "Sorry, I couldn't reach Hermes." | Hermes is down, unreachable, or returned a server error. The Home Assistant log has the details (`custom_components.hermes_conversation`). |
| Long pause, then an error | The turn ran past the timeout option. Raise it, or give the voice profile fewer slow tools. |
| Silence while Hermes works | Keep the default instructions (or ask for a short sentence before tool use in your own). For models that send that sentence as commentary, also turn on Speak progress and keep `display.interim_assistant_messages` enabled. |
| The "One sec" line is spoken only together with the answer | A reverse proxy is buffering the stream (`proxy_buffering off`), or the installed integration is an older copy that did not pass tool calls to Home Assistant. |
| Replies read out markdown or URLs | Adjust the Instructions option; the model decides the formatting. |
| Hermes forgets the earlier part of a conversation | Home Assistant starts a new conversation id after about five minutes without a turn, which starts a new Hermes conversation. See [docs/architecture.md](docs/architecture.md#conversations-and-sessions). |

For debug logs, add to `configuration.yaml`:

```yaml
logger:
  logs:
    custom_components.hermes_conversation: debug
```

## Development

Everything runs in throwaway containers; Python packages come from whatever `PIP_INDEX_URL` points at.

```bash
pip install -r requirements-test.txt
pip install --no-deps -r requirements-phacc.txt
ruff check . && ruff format --check .
pytest
python scripts/validate.py
```

The same in one container:

```bash
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -e PIP_INDEX_URL \
  -v "$PWD":/src -w /src python:3.14-slim sh -c \
  'python -m venv /tmp/venv && . /tmp/venv/bin/activate \
   && pip install -q -r requirements-test.txt && pip install -q --no-deps -r requirements-phacc.txt \
   && ruff check . && ruff format --check . && pytest -p no:cacheprovider && python scripts/validate.py'
```

Home Assistant's own validator:

```bash
docker run --rm -v "$PWD":/github/workspace ghcr.io/home-assistant/hassfest:2026.12.0
```

CI (`.gitlab-ci.yml`) runs lint, tests with coverage, `scripts/validate.py`, hassfest, and packages the zip.
On a tag `v<version>` matching `manifest.json`, it also creates a GitLab release with the zip attached; the
CHANGELOG section for that version must no longer say Unreleased.

## License

MIT, see [LICENSE](LICENSE).
