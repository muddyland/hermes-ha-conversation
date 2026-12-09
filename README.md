# Hermes Conversation for Home Assistant

A Home Assistant custom integration that makes a [Hermes Agent](https://hermes-agent.nousresearch.com/docs)
profile an Assist conversation agent. You talk to a voice satellite (or type in the Assist dialog), Home
Assistant turns the speech into text, and this integration sends that text to the Hermes API server. Hermes
runs the turn with the profile's own model, tools, skills and memory, and streams the reply back for Home
Assistant to speak.

Hermes runs its tools on its own side. The integration does not expose Home Assistant's LLM API to Hermes; if
you want Hermes to control devices, give the profile a tool for that (for example a Home Assistant MCP server)
and tell the agent so (see [Controlling the home](#controlling-the-home)).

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

Each Assist conversation maps to a named Hermes conversation, `<prefix>-<Home Assistant conversation id>` by
default (a satellite can also keep one conversation per day, see [Conversation memory](#conversation-memory)).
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

### Marketplace

Since Home Assistant 2026.12 the Marketplace is part of Home Assistant and takes the place of HACS. It
installs custom repositories from GitHub only, and adding one needs the Marketplace's GitHub connection. If
this repository is mirrored to GitHub, add the mirror there as a custom repository of type *Integration*.
The Marketplace reads the same `hacs.json` in the repository root that HACS did (the file kept its name);
it does nothing on GitLab.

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
model id the server advertises, which is the profile name (`hermes-agent` for the default profile). A URL
with `user:password@` in it is refused, redirects are not followed, and an `http://` URL to another machine
asks for confirmation first, because the key and everything said would cross the network unencrypted.

To change the URL, the key or certificate checking later, use **Reconfigure** in the entry's menu. The agents
and their settings are kept. Add the integration once per Hermes profile; one profile can serve several
agents.

### Agents

An entry starts with one conversation agent, named after the profile. An agent is what you pick as
**Conversation agent** in a voice assistant. **Add conversation agent** on the integration's page adds another
one on the same profile, with its own name and settings: a terse one for the office and a patient one for the
children's room, say. Agents share the profile's model, tools and memory; give them different conversation
prefixes if they should not share conversation history. Open an agent's **Reconfigure** dialog to change:

| Setting | Default | Description |
|---|---|---|
| Name | The profile name | Name of the agent in Home Assistant. |
| Instructions | Short spoken replies: no markdown, lists or URLs; the user is talking through a voice assistant; say one short sentence before using a tool. | Sent as `instructions` on every request. Hermes layers it on top of the profile's own system prompt. |
| Speak progress messages | On | Speak Hermes's commentary — the short text the model writes alongside tool calls, such as "One sec, I need to check a few things" — ahead of the final answer. Off: only the final answer is spoken. |
| Remove markdown from replies | On | Take asterisks, backticks, heading and list markers and link addresses out of the reply before it is spoken. Models sometimes write them despite the instructions, and a speaker reads them out as symbols. |
| Send request context | On | Add a line to the instructions saying which satellite, area and device a voice request came from, the signed-in user if there is one, and the language (see [Which satellite asked](#which-satellite-asked)). Off: nothing is added. |
| Hermes can control the home | Off | Turn on when the profile has tools of its own that control Home Assistant, such as a Home Assistant MCP server (see [Controlling the home](#controlling-the-home)). |
| Conversation memory | Until the conversation ends | How long Hermes keeps the thread (see [Conversation memory](#conversation-memory)). |

Under **Advanced**:

| Setting | Default | Description |
|---|---|---|
| Timeout | 120 s (10–600) | Longest the integration waits for a turn to finish. Tool-heavy turns can take a while. Separately, a stream that sends nothing at all for 60 s ends the turn as a lost connection; Hermes sends a keepalive every 10 s while it works, so a slow tool does not trigger this. |
| Conversation prefix | `homeassistant` | Prefix of the Hermes conversation name. Change it if several agents or several Home Assistant instances talk to the same profile and should not share history. |
| Record tool details | On | Keep the arguments and output of Hermes's tool calls in Home Assistant's conversation log, shortened to 200 and 500 characters. Off: only the tool names are kept. |

Under **Spoken error messages** you can replace what is said when a turn fails, for example with sentences in
your own language:

| Failure | Default |
|---|---|
| Hermes cannot be reached | "Sorry, I couldn't reach Hermes." |
| The turn took longer than the timeout | "Sorry, that took too long, so I stopped." |
| Hermes is at its limit of concurrent runs | "Sorry, Hermes is busy right now. Try again in a moment." |
| The API key was rejected | "Sorry, Hermes rejected my API key. Please re-authenticate the integration." |
| Hermes reported an error | "Sorry, Hermes ran into a problem answering that." |
| Hermes finished without a spoken answer | "Hermes finished without saying anything more." |

Speak progress only has something to speak if the profile sends commentary: leave
`display.interim_assistant_messages` enabled for the profile's API server (it is on by default; setting it to
`false` under `display:` or `display.platforms.api_server` suppresses commentary).

### Conversation memory

Hermes keeps one history per named conversation, and the agent decides what a conversation covers:

| Choice | Hermes conversation name | Effect |
|---|---|---|
| Until the conversation ends (default) | `<prefix>-<Home Assistant conversation id>` | Home Assistant ends a conversation after five minutes without a request. The next sentence starts without context. |
| One conversation per satellite per day | `<prefix>-<satellite entity id>-<date>` | Everything said to one satellite on one day (local time) is one thread, so "what about tomorrow?" an hour later still works. |
| One conversation per satellite, never reset | `<prefix>-<satellite entity id>` | One endless thread per satellite. It only grows: old topics keep influencing answers, and how a very long history is handled is up to Hermes. |

The satellite choices apply to requests from a voice satellite. Requests typed in the Assist dialog have no
satellite and always use the first form. In a conversation name the dot of the entity id is written as a
dash. A longer thread also means everyone using that satellite shares it: what one person asked in the
morning is context for whoever speaks next.

### Which satellite asked

With Send request context on, a request from a voice satellite ends its instructions with a line like:

```text
Request context: Home Assistant satellite assist_satellite.kitchen_voice_pe_assist_satellite ("Kitchen HA Voice"), area Kitchen, device Kitchen Voice PE, language en.
```

Hermes can then answer where the user is, also later: a background job that finishes after the turn can speak
its result on the same satellite with `assist_satellite.announce` (or ask a follow-up with
`assist_satellite.ask_question` / `assist_satellite.start_conversation`), given a Home Assistant tool that can
call services. Parts Home Assistant does not know (no area, no friendly name) are left out. Requests typed in
the Assist dialog or sent from the app have no satellite; they name the signed-in user instead
(`Request context: user Alice, language en.`), and get no line when there is no user either. See
[docs/architecture.md](docs/architecture.md#request-context) for where each part comes from.

### Controlling the home

Hermes runs its own tools, so whether it can switch a light depends on the profile: give it a tool for Home
Assistant, for example Home Assistant's MCP server integration, which offers the Assist tools for the entities
you exposed. The integration cannot run Home Assistant's tools for Hermes; the Hermes API has no way to hand
a tool call back to the caller.

Home Assistant does not know what tools the profile has, so by default Assist shows "This assistant cannot
control your home" for the agent. When the profile does have such tools, turn on **Hermes can control the
home** for the agent. That does three things:

- The notice goes away: the agent declares that it controls the home.
- With **Prefer handling commands locally** on, Home Assistant stops answering two kinds of sentences itself
  and sends them to Hermes: questions about states ("is the garage door open?") and requests to find and play
  media. Other device commands and timers are still handled locally first.
- The request context says more, because a tool Hermes calls over MCP gets no context from Home Assistant
  (its MCP server runs every call without a device). The line also names the floor and the device id, and
  tells the model to act on the room the request came from:

  ```text
  Request context: Home Assistant satellite assist_satellite.kitchen_voice_pe_assist_satellite ("Kitchen HA Voice"), area Kitchen, floor Ground floor, device Kitchen Voice PE (device id 0a1b2c…), language en. The user is in area Kitchen: when they ask to control or check something in the home without naming a room, use area Kitchen.
  ```

  So "turn on the lights" said in the kitchen reaches the tool with the kitchen as its area. This needs **Send
  request context** on.

One thing this cannot do: start a timer on the satellite that asked. Home Assistant ties a timer to the device
of the request, which a call over MCP does not have. Leave timers to local handling.

The switch is your word that the profile has the tools; Home Assistant cannot check it. Turning it on also
means anyone in earshot can ask Hermes to act on the home, within what the profile's tool allows (see
[Security](#security)).

### Serving over TLS

The Hermes API server has no TLS of its own. To use an `https://` URL, keep the API server on
`127.0.0.1` and put a reverse proxy in front of it. Two settings matter:

- **No buffering** (`proxy_buffering off` in nginx). Replies are Server-Sent Events; a buffering proxy holds
  back the acknowledgement until the answer is done, so nothing is spoken early.
- **A read timeout of at least 660 s.** The integration's turn timeout goes up to 600 s; the proxy must not
  give up first. (Hermes sends a keepalive comment every 10 s during a long tool call, which keeps most
  proxies from timing out anyway.)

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
2. Set **Conversation agent** to one of the integration's agents.
3. Turn on **Prefer handling commands locally** if you want Home Assistant's built-in intents ("turn on the
   kitchen light", timers) handled locally and fast, with everything else going to Hermes. With it off, every
   sentence goes to Hermes.
4. Pick speech-to-text and text-to-speech engines as usual, and assign the assistant to your satellites.

## Security

- **Anyone in earshot of a satellite can use the profile's tools.** Whatever the profile can do — run shell
  commands, read files, send messages, spend API credits — a guest or a TV in the room can ask it to do. Use a
  dedicated voice profile with a restricted toolset (`hermes tools` for that profile, or
  `platform_toolsets.api_server` in its `config.yaml`), and keep approvals on for anything destructive.
- **A profile that controls the home is controlled by voice.** Prefer Home Assistant's own MCP server for a
  voice profile: it only reaches the entities you exposed to Assist and can be set read-only. An MCP server
  running with an administrator token can do anything an administrator can.
- **Memory is per profile.** A dedicated voice profile also keeps what is said in the living room out of the
  memory your other conversations use.
- **The key travels in plain text over `http://`.** On a LAN, anyone who can sniff traffic between Home
  Assistant and Hermes can read the key and the conversation. Put Hermes behind a TLS reverse proxy and use an
  `https://` URL if that matters on your network ([Serving over TLS](#serving-over-tls)).
- **A longer conversation memory is shared.** With one conversation per satellite, whoever speaks next
  continues the previous speaker's thread. Keep the default for satellites in shared rooms if that matters.
- **Home Assistant's conversation log shows what Hermes's tools did.** Tool arguments and output are kept
  there shortened (200 and 500 characters), visible to Home Assistant administrators in the voice assistant
  debug view. Turn **Record tool details** off for an agent whose tools handle secrets.
- The API key is stored in Home Assistant's config entry storage and redacted in diagnostics downloads, as
  are the instructions. It is never logged, redirects are not followed, and URLs are logged without
  credentials or query strings.

## Troubleshooting

| Symptom | Check |
|---|---|
| "Failed to connect" when adding | Is the API server listening on a non-loopback address (`API_SERVER_HOST=0.0.0.0`)? `curl http://<host>:8642/v1/health` from the Home Assistant host. Firewall. |
| "Invalid authentication" | The key must be the profile's `API_SERVER_KEY`. For `/p/<profile>/v1` URLs, the secondary profile's key. Restart the Hermes gateway after changing `.env`. |
| Assist says "Sorry, I couldn't reach Hermes." | Hermes is down or unreachable, returned a server error, or the connection went silent for 60 s mid-turn (a proxy cutting or buffering the stream). The Home Assistant log has the details (`custom_components.hermes_conversation`). |
| Assist says "Sorry, that took too long, so I stopped." | The turn ran past the agent's timeout. Raise it, or give the voice profile fewer slow tools. Hermes stops the run when Home Assistant hangs up. |
| Assist says "Sorry, Hermes is busy right now." | Hermes answered HTTP 429: the listener's `gateway.api_server.max_concurrent_runs` is reached. Another API client may be stuck. |
| Assist says "Sorry, Hermes ran into a problem answering that." | Hermes answered with an error: a failed run (provider down, no credits), an unknown `/p/<profile>/` prefix, or a URL that redirects. The log has the message. |
| Silence while Hermes works | Keep the default instructions (or ask for a short sentence before tool use in your own). For models that send that sentence as commentary, also turn on Speak progress and keep `display.interim_assistant_messages` enabled. |
| The "One sec" line is spoken only together with the answer | A reverse proxy is buffering the stream (`proxy_buffering off`), or the installed integration is an older copy that did not pass tool calls to Home Assistant. |
| Replies read out symbols or URLs | Keep **Remove markdown from replies** on; it removes markup and link addresses. A bare URL in a sentence is still read, so also ask for none in the agent's instructions. |
| Hermes forgets the earlier part of a conversation | Home Assistant starts a new conversation id after about five minutes without a turn, which starts a new Hermes conversation. Set the agent's [Conversation memory](#conversation-memory) to keep a thread per satellite. |
| Assist says "This assistant cannot control your home" | Expected unless the profile has a tool for Home Assistant. If it has, turn on **Hermes can control the home** for the agent ([Controlling the home](#controlling-the-home)). |
| "Turn on the lights" acts on the wrong room, or asks which room | Turn on **Hermes can control the home** and keep **Send request context** on, so Hermes is told the room. The satellite (or its device) needs an area in Home Assistant. |
| The settings are gone from the Configure dialog | Since 0.3 they belong to the agent: open the agent's **Reconfigure** dialog on the integration's page. |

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

The icon in `custom_components/hermes_conversation/brand/` is drawn by `python scripts/make_icon.py` (needs
Pillow, which comes with Home Assistant). Home Assistant serves a custom integration's brand images from that
directory.

CI (`.gitlab-ci.yml`) runs lint, tests with coverage, `scripts/validate.py`, hassfest, and packages the zip.
On a tag `v<version>` matching `manifest.json`, it also creates a GitLab release with the zip attached; the
CHANGELOG section for that version must no longer say Unreleased.

## License

MIT, see [LICENSE](LICENSE).
