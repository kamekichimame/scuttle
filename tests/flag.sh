#!/bin/bash
# tests/flag.sh — テスト用 TXT レコードを切り替える (Mac 側で実行)。
#
#   flag.sh kill    "KILL:<現在時刻>" を書く (iPhone Shortcut の KILL と同じ)
#   flag.sh ok      "OK" を書く
#   flag.sh show    現在の値を読む (Read トークン)
#
# Edit トークンは tests/.env の SCUTTLE_TEST_CF_EDIT_TOKEN。VM には渡さない。

set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
set -a; source ./.env; set +a

url="https://api.cloudflare.com/client/v4/zones/${SCUTTLE_CF_ZONE_ID}/dns_records/${SCUTTLE_CF_RECORD_ID}"

write() {
  [[ -n "${SCUTTLE_TEST_CF_EDIT_TOKEN:-}" ]] || { echo "SCUTTLE_TEST_CF_EDIT_TOKEN is not set in tests/.env" >&2; exit 1; }
  # トークンは argv に載せず curl の設定として stdin から渡す
  printf 'header = "Authorization: Bearer %s"\nheader = "Content-Type: application/json"\n' "$SCUTTLE_TEST_CF_EDIT_TOKEN" \
    | curl -sS --fail --max-time 10 -K - -X PATCH "$url" --data "$(jq -cn --arg c "$1" '{content: $c}')" \
    | jq -r '"\(.result.name) = \(.result.content)"'
}

case "${1:-}" in
  kill) write "KILL:$(date -Iseconds)" ;;
  ok)   write "OK" ;;
  show) printf 'header = "Authorization: Bearer %s"\n' "$SCUTTLE_CF_READ_TOKEN" \
          | curl -sS --fail --max-time 10 -K - "$url" | jq -r '"\(.result.name) = \(.result.content)"' ;;
  *) echo "usage: $0 kill|ok|show" >&2; exit 2 ;;
esac
