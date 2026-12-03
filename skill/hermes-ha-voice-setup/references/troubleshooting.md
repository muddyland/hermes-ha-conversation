# Troubleshooting Hermes ↔ Home Assistant voice

Work from the Hermes side first, then the network path, then HA. Never print the API key while
debugging. `scripts/check_voice_api.sh` reports HTTP codes without showing it.

## "Sorry, I couldn't reach Hermes"

The integration says this for any connection, auth, or response failure. Its log has the details
(HA: Settings → System → Logs, filter `hermes_conversation`). Match the cause:

| What HA logged / what you see | Cause | Check / fix |
|---|---|---|
| connection refused, `Cannot connect` | nothing listening at that host:port | `hermes -p voice gateway status` prints the served `api_server` URL. Is the gateway up (`hermes gateway status`)? Is the API server enabled on the profile that owns the listener? |
| timeout | wrong IP, firewall drop, or a turn longer than the integration's `timeout` option (default 120 s) | `curl -s -m 5 http://<host>:<port>/v1/health` from HA's network. Raise the timeout, or shrink the toolset / `agent.max_turns` |
| 401 / `invalid_auth` / reauth prompt | key mismatch | Under the multiplexer, `/p/voice/...` accepts **only** voice's own `API_SERVER_KEY`. The default profile's key gets 401 there. Re-copy from the voice profile's `.env` |
| 404 `profile_unknown` | profile not served under that prefix: typo, parked, deleted, or set to standalone | `hermes gateway status` lists served profiles. `hermes -p voice gateway start` unparks a parked profile |
| 429 `Too many concurrent runs` | `gateway.api_server.max_concurrent_runs` (default 10) reached on that listener | Shared with every other API client of the listener. Raise it on the listener's profile or find the stuck client |
| 5xx / `response.failed` | the agent failed: provider down, no model or credentials, budget | `hermes -p voice logs errors` (or `hermes logs gateway`). Test the profile alone: `hermes -p voice chat -q "say hi"` |
| HA entry title "Hermes" instead of `voice` | `/models` returned nothing usable | `check_voice_api.sh` prints the model id |

## Network path

- `127.0.0.1` in HA's URL means "HA's own network namespace". It reaches Hermes only for HA Core
  on the same host, or an HA container with `network_mode: host`.
- HA container on a bridge network: use the host's LAN IP, or add
  `extra_hosts: ["host.docker.internal:host-gateway"]` and use `host.docker.internal`. Either way
  Hermes must bind `0.0.0.0` (or the bridge IP), not `127.0.0.1`.
- Prove the path from HA's side: `docker exec homeassistant curl -s http://<host>:<port>/v1/health`
  (on HA OS, use the Terminal & SSH add-on). For the multiplexer use `/p/voice/v1/health`. Health
  needs no key and returns `{"status": "ok", ...}`.
- After changing `gateway.api_server.host` or `port`, nothing changes until the listener's gateway
  restarts. `API_SERVER_HOST` / `API_SERVER_PORT` in that profile's `.env` override `config.yaml`.

## Voice-specific behaviour

- **Silence while tools run**: the acknowledgement line ("One sec…") is commentary-phase text. It
  only reaches HA when `display.interim_assistant_messages` resolves true for the `api_server`
  platform. Check both `hermes -p voice config get display.interim_assistant_messages` and
  `display.platforms.api_server.interim_assistant_messages`; the per-platform value wins. Also
  check that the integration's `speak_progress` option is on and that SOUL.md still has the "Before
  you use a tool" rule.
- **Forgets after a pause**: HA starts a new conversation id after 5 minutes idle
  (`CONVERSATION_TIMEOUT` in `homeassistant/helpers/chat_session.py`), so Hermes gets a new
  `conversation` name and a fresh context. Only memory and `session_search` carry across.
- **Says markdown or reads URLs aloud**: SOUL.md was not replaced, or the integration's
  `instructions` option was cleared. Both layer on the core prompt.
- **Device commands go to Hermes**: "Prefer handling commands locally" is off in the voice
  assistant pipeline.
- **Answers about private things**: memory is profile-wide. Every voice user shares it. Trim
  `memories/MEMORY.md` / `USER.md` in the voice profile, or disable the `memory` toolset for
  `api_server`.

## Gateway restarts

Hermes running inside the gateway cannot restart or stop that gateway. The terminal guard blocks
it because the restart would kill the command. Ask the user to run, in their own shell:

- `hermes gateway restart` after changing the host listener (default profile). This reconnects every bot.
- `hermes -p voice gateway restart` after changing only the voice profile (multiplexed: reconnects
  just that profile; standalone: restarts its own gateway).
