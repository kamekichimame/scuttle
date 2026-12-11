#!/bin/bash
# tests/flag.sh — set or read the test TXT record (run on the development machine).
#
#   flag.sh kill    write "KILL:<now>" (what the trigger does)
#   flag.sh ok      write "OK"
#   flag.sh show    read the current value (read token)
#
# The edit token is SCUTTLE_TEST_CF_EDIT_TOKEN in tests/.env and never goes to the VM.

set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
set -a; source "${SCUTTLE_E2E_ENV:-$HERE/.env}"; set +a

url="https://api.cloudflare.com/client/v4/zones/${SCUTTLE_CF_ZONE_ID}/dns_records/${SCUTTLE_CF_RECORD_ID}"

write() {
  [[ -n "${SCUTTLE_TEST_CF_EDIT_TOKEN:-}" ]] || { echo "SCUTTLE_TEST_CF_EDIT_TOKEN is not set" >&2; exit 1; }
  # Tokens go to curl as configuration on stdin, not as arguments.
  printf 'header = "Authorization: Bearer %s"\nheader = "Content-Type: application/json"\n' "$SCUTTLE_TEST_CF_EDIT_TOKEN" \
    | curl -sS --fail --max-time 10 -K - -X PATCH "$url" --data "$(jq -cn --arg c "$1" '{content: $c}')" \
    | jq -r '"\(.result.name) = \(.result.content)"'
}

case "${1:-}" in
  kill) write "KILL:$(date -u +%Y-%m-%dT%H:%M:%SZ)" ;;
  ok)   write "OK" ;;
  show) printf 'header = "Authorization: Bearer %s"\n' "$SCUTTLE_CF_READ_TOKEN" \
          | curl -sS --fail --max-time 10 -K - "$url" | jq -r '"\(.result.name) = \(.result.content)"' ;;
  *) echo "usage: $0 kill|ok|show" >&2; exit 2 ;;
esac
