---
name: hermes-ha-voice-setup
description: "Use when linking HA Assist to Hermes. Sets up voice access."
version: 0.2.0
author: Hermes Agent
license: MIT
platforms: [linux, macos]
metadata:
  hermes:
    tags: [home-assistant, assist, voice, api-server, profiles, setup]
    related_skills: [hermes-agent]
---

# Hermes voice for Home Assistant

Sets up a Hermes profile as a Home Assistant Assist conversation agent through the
`hermes_conversation` custom integration: Hermes side first (profile, restrictions, API server,
key, checks), then HA (install, config entry, voice pipeline). Not for Hermes's own `ha_*` tools.

## When to Use

- The user wants to talk to Hermes through HA Assist, voice satellites, or the HA app.
- The user is setting up or fixing the `hermes_conversation` integration ("couldn't reach Hermes").
- Don't use for: giving Hermes tools to control HA devices (`hermes plugins install
  homeassistant`, or an MCP server), or changing the integration's code. If the voice profile
  already has such tools, step 5 says which integration switch to turn on.

## Ground rules

- **Never print a secret.** Generate `API_SERVER_KEY` straight into the file. Check it by its
  length, never its value. The user copies it into HA themselves. Same for HA tokens.
- **Ask before every change** to a profile, `.env`, or `config.yaml`, and before any restart.
  Settings go through `hermes -p <profile> config set`. Only the key goes in `.env`.
- **Restarts are the user's job.** Hermes running inside the gateway cannot restart that gateway.
  The terminal guard blocks it. Give the user the exact command to run in their own shell.
- Run all Hermes-host commands through `terminal`. `<skill>` below is this skill's directory.

## Procedure

### 1. Choose the profile

Recommend a dedicated `voice` profile over the main agent. Anyone in earshot can drive it: guests,
kids, a TV. Spoken turns need their own short-reply persona and a small toolset. It also gets its
own memory, sessions, model, and API key, so a leaked key exposes only voice.

```sh
hermes profile list
hermes profile create voice --clone --no-alias
```

- `--clone` copies `config.yaml` (model/provider), provider keys, `SOUL.md`, skills, and
  `memories/MEMORY.md` + `USER.md` from the active profile. It strips messaging channels and every
  `API_SERVER_*` line. If the main agent's memory must not be spoken aloud, delete those two
  memory files in the voice profile. Or create the profile without `--clone`, then run
  `hermes -p voice model`.
- `--no-alias` skips the wrapper script named `voice` on PATH. That name is too generic. Use
  `hermes -p voice …` instead.
- On a multiplexing host the running gateway serves the new profile at once.

Done when `hermes profile list` shows `voice`.

### 2. Restrict what voice can do

```sh
# either switch off the risky toolsets one by one …
hermes -p voice tools disable --platform api_server terminal file browser code_execution delegation cronjob image_gen
# … or pin the exact list (replaces whatever was enabled)
hermes -p voice config set platform_toolsets.api_server '[web, memory, session_search, todo]'
hermes -p voice tools list --platform api_server
hermes -p voice config set agent.max_turns 10      # optional: caps tool loops per spoken turn
```

- Install the persona. Show `<skill>/references/SOUL.voice.md` to the user, adapt the household
  details, and get approval. Then write it to `SOUL.md` in the directory of
  `hermes -p voice config path`. This replaces the cloned persona.
- **Acknowledge before tools.** SOUL.voice.md tells the model to say one short line ("One sec, I
  need to check a few things.") before its first tool call. How that line reaches HA depends on the
  model. Claude models write it as normal answer text right before the tool call, in the same
  message as the answer, so it is spoken whatever `speak_progress` says. Other models may send it
  as a separate `"phase": "commentary"` item; the integration's `speak_progress` option (default
  on) speaks those, which depends on `display.interim_assistant_messages` (default true). Check it:
  `hermes -p voice config get display.interim_assistant_messages`.

Done when `tools list --platform api_server` shows only the intended toolsets and SOUL.md is the
voice persona.

### 3. Enable the API server

**a. Find the mode.**

```sh
hermes config get gateway.multiplex_profiles   # true (default) = one host gateway serves all profiles
hermes gateway status                          # served profiles; "standalone by config: voice" if opted out
hermes -p voice gateway status                 # "running via the default-profile multiplexer" + its api_server URL
```

- **Multiplexed (default, recommended):** HA uses `http://<host>:<port>/p/voice/v1`. The listener
  belongs to the **default** profile's API server. Voice only provides its own key; don't enable a
  listener in voice. If the default profile has no API server yet, enabling one changes the main
  profile. Say so, and give it its own strong key too.
- **Standalone:** `hermes -p voice config set gateway.standalone true` (Hermes warns "not a
  recognized config key"; it is honored, and documented as a temporary shim). Voice then runs its
  own gateway on its own port, and HA uses `http://<host>:<port>/v1`.

**b. Generate the key into the voice profile's `.env` (both modes).** Repeat with
`"$(hermes config env-path)"` for the default profile's listener key, if it has none.

```sh
ENV_FILE="$(hermes -p voice config env-path)"
if grep -q '^API_SERVER_KEY=' "$ENV_FILE" 2>/dev/null; then echo "key already present"; else
  (umask 077; printf 'API_SERVER_KEY=%s\n' "$(openssl rand -hex 32)" >> "$ENV_FILE"); fi
chmod 600 "$ENV_FILE"; awk -F= '/^API_SERVER_KEY=/{print "key length:", length($2)}' "$ENV_FILE"
```

Expect `key length: 64`. The server refuses keys under 16 characters and placeholder keys.

**c. Bind and port.** Set these on the profile that owns the listener: default when multiplexed,
voice when standalone. Add `-p voice` for standalone. `--force` only silences the
"not a recognized config key" notice.

```sh
hermes config set --force gateway.api_server.enabled true
hermes config set --force gateway.api_server.host 127.0.0.1   # see table
hermes config set --force gateway.api_server.port 8642        # standalone voice: e.g. 8643
grep -E '^API_SERVER_(ENABLED|HOST|PORT)=' "$(hermes config env-path)"   # env vars here override config.yaml
```

| Where HA runs | Hermes `host` | URL host in HA |
|---|---|---|
| HA Core venv, or HA container with `network_mode: host`, same machine | `127.0.0.1` | `127.0.0.1` |
| HA container on a bridge network, same machine | `0.0.0.0` | LAN IP, or `host.docker.internal` with `extra_hosts: host.docker.internal:host-gateway` |
| HA OS / another machine | `0.0.0.0` | Hermes host's LAN IP |

With a LAN bind, allow only HA's IP through the firewall, for example
`sudo ufw allow from <HA-IP> to any port 8642 proto tcp`.

**TLS (preferred when the host has a cert).** The API server has no TLS option of its own. Bind
the voice API to `127.0.0.1:<port+1>` and put an nginx `server` block on the public port in front
of it, using the host's existing cert. Use `proxy_buffering off` (replies are SSE; buffered, the
"One sec…" line arrives with the answer), `proxy_read_timeout 660s` (integration timeout max 600 s),
and `allow <HA-IP>; allow <host-IP>; deny all;` instead of a firewall rule. Writing the conf file,
`nginx -t` and `systemctl reload nginx` need root: if this agent has no such access, hand the user
the file and the three commands to run themselves rather than asking for broad sudo. Check that the
certificate's renewal hook reloads nginx so renewals reach the new block. HA then uses
`https://<cert-name>:<port>/v1` with Verify SSL on.

**d. Restart, with the user's agreement, in their shell.**

- Host listener changed: `hermes gateway restart`. This reconnects every served profile and bot.
- Only voice changed: `hermes -p voice gateway restart`.
- Standalone first start: `hermes -p voice gateway start` (or `install` for a service).

Done when `hermes -p voice gateway status` shows it running with an `api_server` URL.

### 4. Verify from the Hermes host

```sh
sh <skill>/scripts/check_voice_api.sh http://127.0.0.1:8642/p/voice/v1 "$(hermes -p voice config env-path)"
```

The script checks `/v1/health`, then `/v1/models`, which prints the model id. That id (`voice`)
becomes the HA entry title. Then it sends two `/v1/responses` turns on one `conversation` name and
expects the second turn to recall the first. Exit 0 means pass.

Then check from HA's network. Health needs no key:
`docker exec homeassistant curl -s http://<host>:8642/p/voice/v1/health`. On HA OS, run curl from
the Terminal & SSH add-on.

### 5. Home Assistant side

1. **Install the integration.** Copy `custom_components/hermes_conversation` into HA's
   `/config/custom_components/`, or unzip the CI release zip there. The Marketplace (which replaced HACS in HA
   2026.12) installs custom repositories from GitHub only, so it works for a GitHub mirror, not
   GitLab. Then restart HA. Done when `/config/custom_components/hermes_conversation/manifest.json`
   exists.
2. **Key handoff.** The user reads the key in their own terminal, not through Hermes:
   `sed -n 's/^API_SERVER_KEY=//p' "$(hermes -p voice config env-path)"`.
3. **Add the integration.** Settings → Devices & services → Add integration → **Hermes
   Conversation**. Enter the URL ending in `/v1`, the API key, and Verify SSL (keep on for
   https). A plain `http://` URL to another machine asks for one more confirmation, because the
   key travels unencrypted. The entry comes with one conversation agent. Its settings are on the
   agent (the entry's row for it → **Reconfigure**): `instructions`, `speak_progress` (keep on),
   `strip_markdown`, `send_context`, `conversation_scope`, and under Advanced `timeout` (default
   120 s), `conversation_prefix` and `tool_details`. **Add conversation agent** adds another agent
   on the same profile with its own settings, for example different instructions per room.
   **If the voice profile has tools that control HA** (check `hermes -p voice tools list
   --platform api_server` for a Home Assistant toolset or MCP server), turn on the agent's
   `control_home` switch ("Hermes can control the home"). Assist then stops saying the assistant
   cannot control the home, and the request context tells Hermes the room, floor and device, with
   the instruction to act on that room when none is named. Also replace the "Home Assistant
   handles lights…" line in the profile's SOUL.md with one that fits, for example: "You can
   control the home with your Home Assistant tools. Use the area in the request context when the
   user names no room. Timers are handled by Home Assistant, not by you." Leave the switch off for
   a profile without such tools.
4. **Pipeline.** Settings → Voice assistants → choose an assistant → Conversation agent = the
   Hermes entity. Turn on **Prefer handling commands locally**, so lights and timers use HA's
   built-in intents and only the rest goes to Hermes.
5. **Optional, by API.** If the user gives an HA admin long-lived token **in a file**, create the
   entry and test it via REST. Follow `<skill>/references/ha-rest-api.md`
   (`POST /api/config/config_entries/flow`, then `POST /api/conversation/process` with
   `agent_id`).

Done when an Assist question that is not a device command gets a spoken answer from Hermes.

## Pitfalls

- **Spoken errors name the kind of failure.** "Couldn't reach Hermes" is the gateway down, a wrong
  host or port, or a dead connection. A wrong key says the key was rejected (under the multiplexer,
  only voice's own key opens `/p/voice/`), a turn past the timeout says it took too long, the 429
  concurrency cap says Hermes is busy, and anything else (a wrong `/p/<profile>/` prefix, a failed
  run) says Hermes ran into a problem. See `references/troubleshooting.md`.
- **Docker and 127.0.0.1:** in a bridged HA container, `127.0.0.1` is the container itself.
- **A LAN bind on the multiplexer exposes the default profile's API too** (same listener, its own
  key). Keep that key strong and different from voice's.
- **Key over plain HTTP:** anyone on the LAN path can sniff it and run voice's toolset. Firewall
  to HA's IP, keep toolsets small, or put a TLS reverse proxy in front.
- **Memory is profile-wide:** every voice user and every HA conversation shares one memory.
  Anyone in the room can ask what it knows.
- **`control_home` on, but no HA tool in the profile:** Assist stops warning, state questions
  and media requests skip local handling and go to Hermes, and Hermes cannot answer them. The
  switch only declares the capability; the tools must exist in the profile.
- **Timers through Hermes do not work:** a tool call over MCP has no device, and HA ties a timer
  to the device of the request. Keep "Prefer handling commands locally" on so HA starts timers.
- **HA conversation ids reset after 5 min idle.** The next utterance gets a fresh Hermes
  `conversation` (no context), and only memory/session_search carry over. The agent's
  `conversation_scope` can instead keep one conversation per satellite, per day or without end.
- **Long tool runs vs satellites:** keepalives hold the HTTP stream open, but the listener hears
  nothing until text arrives. The agent's `timeout` ends the turn, and Hermes interrupts the run
  when HA hangs up. Keep the toolset and `agent.max_turns` small.
- **Acknowledgement lost:** if `display.interim_assistant_messages` is false for the profile, or
  `display.platforms.api_server.interim_assistant_messages` is false (the per-platform value wins),
  Hermes installs no commentary callback. For models that send the "One sec…" line as
  commentary it never reaches the API server, so `speak_progress` has nothing to say. Models that
  write it as normal text (Claude) are not affected.
- **Ack spoken only together with the answer:** HA's Assist pipeline starts streaming TTS only
  once the reply passes 60 characters, or when text is followed by a tool call. A short ack
  ("Let me look that up.", 20 characters) on its own waits for more text, which arrives only
  after the tool. The integration reports Hermes's tool calls to HA's chat log as external tool
  calls, so text followed by a tool call starts TTS at once. If the ack still comes late, check
  that the Hermes stream has a `function_call` item right after the ack text (`curl -N` a
  `/v1/responses` request with `"stream": true`), and that the installed integration is this
  version (older copies only passed text to HA).
- **Ack still held back by the TTS engine:** streaming TTS engines (Home Assistant Cloud, Wyoming)
  split text with `sentence_stream`'s `SentenceBoundaryDetector`, which releases a sentence only
  when the next one starts or a blank line follows. "Let me look that up." followed by a single
  space or newline waits for the answer's first word. Since 0.2.1 the integration ends text before
  a tool call with `\n\n`. Check it in a venv with `sentence-stream` installed: feed the chunks to
  `SentenceBoundaryDetector().add_chunk()` and see when the ack comes out.
- **Throwaway tests:** a `HERMES_HOME` inside `~/.hermes`, or an empty one, resolves to the
  **live** root, so `hermes profile create` lands in the real install. To test a flow, use
  `env -i PATH=… HOME=<tmpdir> hermes …` with the tmpdir outside `~/.hermes`.

## Verification

- `check_voice_api.sh` exits 0 on the Hermes host. Health returns 200 from HA's network.
- `hermes -p voice tools list --platform api_server` shows only the intended toolsets.
- In Assist, ask "what's the weather tomorrow?", then a follow-up within 5 minutes. The reply is
  spoken plainly, the "One sec…" line comes before the tool work, and the follow-up keeps context.
