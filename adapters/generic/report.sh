#!/bin/sh
# Generic adapter: report one skill.invoked event with curl (SPEC §10 BL-04).
# Usage: report.sh <event.json>
# Needs WORKSHOP_ORIGIN, WORKSHOP_CLIENT_ID and WORKSHOP_CLIENT_SECRET.
# The generic client reports invocations only; outcome, duration and subagent are
# shown as unavailable. Never put prompt text, file contents or credentials in the event.
set -eu
event=${1:?usage: report.sh <event.json>}
origin=${WORKSHOP_ORIGIN%/}
token=$(curl -fsS "$origin/o/token/" \
  --data-urlencode grant_type=client_credentials \
  --data-urlencode "client_id=$WORKSHOP_CLIENT_ID" \
  --data-urlencode "client_secret=$WORKSHOP_CLIENT_SECRET" \
  --data-urlencode "scope=events:write" \
  --data-urlencode "resource=$origin/api" |
  python3 -c 'import json, sys; print(json.load(sys.stdin)["access_token"])')
curl -fsS "$origin/api/events" \
  -H "Authorization: Bearer $token" \
  -H "Content-Type: application/json" \
  --data-binary "@$event"
