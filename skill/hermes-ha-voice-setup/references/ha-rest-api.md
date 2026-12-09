# Home Assistant REST setup (optional)

Use this only when the user hands you a Home Assistant **admin** long-lived access token in a
file (HA profile page → Security → Long-lived access tokens). Never ask them to paste it in chat.
Both endpoints below are admin-only in HA 2026.12
(`homeassistant/components/config/config_entries.py`, `@require_admin`), and
`/api/conversation/process` is in `homeassistant/components/conversation/http.py`.

Both secrets stay out of chat output and out of process arguments: the HA token goes into a
0600 header file, and the Hermes key reaches `jq` through its environment (`env.API_SERVER_KEY`).

```sh
HA=http://homeassistant.local:8123            # the user's HA base URL
HAT_FILE=$HOME/.config/hermes-ha/ha-token     # user-created, chmod 600, token only
URL=http://192.0.2.10:8642/p/voice/v1         # what HA should call (ends in /v1)
ENV_FILE="$(hermes -p voice config env-path)"

H=$(mktemp); chmod 600 "$H"
printf 'Authorization: Bearer %s\n' "$(cat "$HAT_FILE")" > "$H"

# 1. Start a config flow for the integration (it must already be installed and HA restarted).
FLOW=$(curl -s -H @"$H" -H 'Content-Type: application/json' \
  -d '{"handler":"hermes_conversation","show_advanced_options":false}' \
  "$HA/api/config/config_entries/flow" | jq -r '.flow_id // empty')
echo "flow: ${FLOW:-none (integration not installed or token not admin)}"

# 2. Submit the user step: url, api_key, verify_ssl.
API_SERVER_KEY=$(sed -n 's/^API_SERVER_KEY=//p' "$ENV_FILE" | tail -n 1) \
  jq -n --arg url "$URL" '{url:$url, api_key:env.API_SERVER_KEY, verify_ssl:true}' |
  curl -s -H @"$H" -H 'Content-Type: application/json' --data-binary @- \
    "$HA/api/config/config_entries/flow/$FLOW" | jq '{type, title, errors, reason}'
```

Expected: `"type": "create_entry"` with `title` = the profile's model id (`voice`). The flow can
return instead:

- `"errors": {"base": "invalid_auth"}`: wrong key, or the key belongs to another profile.
- `"errors": {"base": "cannot_connect"}`: HA can't reach the URL. Check the URL from HA's network.
- `"errors": {"base": "url_credentials"}`: the URL holds `user:password@`. Leave it out.
- `"type": "abort", "reason": "already_configured"`: an entry for this URL already exists.
- `"type": "form", "step_id": "insecure"`: the URL is plain `http://` to another machine, so the
  key will cross the network unencrypted. Tell the user. If they accept that, confirm with an
  empty submit to the same flow:
  `curl -s -H @"$H" -H 'Content-Type: application/json' -d '{}' "$HA/api/config/config_entries/flow/$FLOW" | jq '{type, title}'`

If step 2 fails, start a new flow for the next attempt instead of reusing `$FLOW`.

## Find the agent and test a turn

```sh
curl -s -H @"$H" "$HA/api/states" | jq -r '.[].entity_id | select(startswith("conversation."))'
AGENT=conversation.voice          # pick the Hermes entity from the list above

ask() {  # $1 = text, $2 = conversation_id (optional)
  jq -n --arg t "$1" --arg a "$AGENT" --arg c "${2:-}" \
    '{text:$t, language:"en", agent_id:$a} + (if $c != "" then {conversation_id:$c} else {} end)' |
  curl -s -m 180 -H @"$H" -H 'Content-Type: application/json' --data-binary @- \
    "$HA/api/conversation/process"
}
R=$(ask "Remember the code word teal and just say OK.")
echo "$R" | jq -r '.response.speech.plain.speech'
CID=$(echo "$R" | jq -r '.conversation_id')
ask "What was the code word?" "$CID" | jq -r '.response.speech.plain.speech'   # expect: teal
rm -f "$H"
```

`response.response_type` is `error` when the integration failed, and the speech says which kind of
failure it was. See `troubleshooting.md`.
