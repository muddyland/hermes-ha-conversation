#!/bin/sh
# Check a Hermes API server endpoint the way the hermes_conversation integration uses it.
#
# Usage: check_voice_api.sh BASE_URL ENV_FILE [--no-recall]
#   BASE_URL  ends in /v1, e.g. http://127.0.0.1:8642/p/voice/v1 or http://127.0.0.1:8643/v1
#   ENV_FILE  the profile's .env holding API_SERVER_KEY (`hermes -p voice config env-path`)
#
# Reads the key from ENV_FILE into a 0600 temp header file; never prints it and never puts it
# on a command line. Needs curl and jq. Exit 0 = every check passed.
set -eu

BASE=${1:?usage: check_voice_api.sh BASE_URL ENV_FILE [--no-recall]}
ENV_FILE=${2:?usage: check_voice_api.sh BASE_URL ENV_FILE [--no-recall]}
RECALL=1
[ "${3:-}" = "--no-recall" ] && RECALL=0
BASE=${BASE%/}

for tool in curl jq; do
  command -v "$tool" >/dev/null 2>&1 || { echo "FAIL: $tool is not installed"; exit 2; }
done
[ -r "$ENV_FILE" ] || { echo "FAIL: cannot read $ENV_FILE"; exit 2; }

HDR=$(mktemp)
trap 'rm -f "$HDR"' EXIT INT TERM
chmod 600 "$HDR"
# Last API_SERVER_KEY line wins (dotenv semantics); strip optional quotes and CR.
sed -n 's/^API_SERVER_KEY=//p' "$ENV_FILE" | tail -n 1 | tr -d '\r' | sed "s/^[\"']//; s/[\"']\$//" |
  { IFS= read -r k || true; [ -n "$k" ] && printf 'Authorization: Bearer %s\n' "$k"; } > "$HDR" || true
[ -s "$HDR" ] || { echo "FAIL: no API_SERVER_KEY in $ENV_FILE"; exit 2; }

fail=0

code=$(curl -s -o /dev/null -w '%{http_code}' -m 10 "$BASE/health" || true)
if [ "$code" = "200" ]; then echo "OK   health ($BASE/health)"; else echo "FAIL health: HTTP $code (000 = nothing listening / wrong host or port)"; fail=1; fi

body=$(curl -s -m 15 -H @"$HDR" -w '\n%{http_code}' "$BASE/models" || true)
code=$(printf '%s' "$body" | tail -n 1)
model=$(printf '%s' "$body" | sed '$d' | jq -r '.data[0].id // empty' 2>/dev/null || true)
case "$code" in
  200) echo "OK   models: '$model' (this becomes the HA entry title)";;
  401|403) echo "FAIL models: HTTP $code — key rejected (wrong key, or the key of another profile)"; fail=1;;
  404) echo "FAIL models: HTTP 404 — unknown/unserved profile in the /p/<profile>/ prefix"; fail=1;;
  *) echo "FAIL models: HTTP $code"; fail=1;;
esac

if [ "$RECALL" = "1" ] && [ "$fail" = "0" ]; then
  conv="ha-setup-check-$(date +%s)"
  ask() {
    jq -n --arg m "$model" --arg t "$1" --arg c "$conv" '{model:$m, input:$t, conversation:$c, store:true}' |
      curl -s -m 180 -H @"$HDR" -H 'Content-Type: application/json' --data-binary @- "$BASE/responses" |
      jq -r '"[" + (.status // "no-status") + "] " +
             (if .error then "error: " + ((.error.message? // (.error | tostring)) | split("\n")[0])
              else ([.output[]? | select(.type == "message" and .phase != "commentary")
                     | .content[]? | .text? // empty] | join(" ")) end)'
  }
  echo "turn 1: $(ask 'For a setup test, remember the code word teal. Reply with just OK.')"
  answer=$(ask 'What was the code word I gave you? Answer with the word only.')
  echo "turn 2: $answer"
  case "$answer" in
    *"[completed]"*[Tt][Ee][Aa][Ll]*) echo "OK   conversation recall ($conv)";;
    *) echo "FAIL conversation recall — turn 2 did not return 'teal' with status completed"; fail=1;;
  esac
fi

exit "$fail"
