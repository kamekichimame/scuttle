#!/bin/bash
# agent.sh — scuttle の検出器。
#
# Cloudflare DNS の TXT レコードを定期的に読み、"KILL:<発動時刻>" を見つけたら
# fire.sh を独立した systemd unit として起動して自身は終了する。
# 設計の詳細は DESIGN.md §4.3 / §5.2 / §6 を参照。
#
# 使い方:
#   agent.sh [--dry-run] [--once]
#   --dry-run  発動と判定してもログに出すだけで fire.sh を呼ばず、監視を続ける
#              (SCUTTLE_DRY_RUN=1 でも同じ)
#   --once     1 回だけ読んで判定結果を表示し、終了する。設定確認用

set -uo pipefail
# -e は付けない。curl や jq の失敗はループ内で扱い、agent 自体は落とさない。

SCUTTLE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$SCUTTLE_DIR/lib.sh"

ENV_FILE="${SCUTTLE_ENV_FILE:-/etc/scuttle.env}"
ONCE=0
DRY_RUN_FLAG=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN_FLAG=1 ;;
    --once)    ONCE=1 ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *)         die "unknown argument: $arg" ;;
  esac
done

load_env "$ENV_FILE"
# .env 側の SCUTTLE_DRY_RUN=1 も有効にする。unit ファイルを触らずに dry-run へ切り替えられるようにするため。
# --dry-run は .env より優先する。load_env より前に設定すると .env の SCUTTLE_DRY_RUN="0" で上書きされる。
# unit は引数なしで起動するので、この分岐は常駐の agent には影響しない。
if (( DRY_RUN_FLAG )); then SCUTTLE_DRY_RUN=1; fi
export SCUTTLE_DRY_RUN="${SCUTTLE_DRY_RUN:-0}"
require_vars SCUTTLE_PROFILE SCUTTLE_CF_ZONE_ID SCUTTLE_CF_RECORD_ID SCUTTLE_CF_READ_TOKEN SCUTTLE_RECORD_NAME \
  || exit 1

INTERVAL="${SCUTTLE_POLL_INTERVAL:-5}"
HTTP_TIMEOUT="${SCUTTLE_HTTP_TIMEOUT:-3}"
DOH_REQUIRE_AD="${SCUTTLE_DOH_REQUIRE_AD:-1}"
API_URL="https://api.cloudflare.com/client/v4/zones/${SCUTTLE_CF_ZONE_ID}/dns_records/${SCUTTLE_CF_RECORD_ID}"
DOH_URL="https://cloudflare-dns.com/dns-query?name=${SCUTTLE_RECORD_NAME}&type=TXT"

# ノードの起動時刻。uptime から逆算すると tick ごとに秒未満のずれが出るので、
# カーネルが持つ固定値 btime を使う。
BOOT_TS="$(awk '/^btime/ {print $2}' /proc/stat)"
[[ -n "$BOOT_TS" ]] || die "cannot read btime from /proc/stat"

# --- 読取り経路 --------------------------------------------------------------
# 成功時は正規化前の値を stdout に出し、失敗時は非ゼロで返す。

read_via_api() {
  # トークンは argv に載せると ps や journal に出るため、curl の設定として stdin から渡す。
  printf 'header = "Authorization: Bearer %s"\n' "$SCUTTLE_CF_READ_TOKEN" \
    | curl -sS --fail --max-time "$HTTP_TIMEOUT" -K - "$API_URL" \
    | jq -er '.result.content'
}

read_via_doh() {
  curl -sS --fail --max-time "$HTTP_TIMEOUT" -H 'accept: application/dns-json' "$DOH_URL" \
    | jq -er --argjson require_ad "$DOH_REQUIRE_AD" '
        # Status 0 = NOERROR。NXDOMAIN 等は「読めなかった」扱いにして fail-open に倒す。
        if .Status != 0 then error("dns status \(.Status)") else . end
        # DNSSEC 検証済み (AD) でない応答は、偽装された可能性を排除できないので採用しない。
        | if ($require_ad == 1 and .AD != true) then error("answer not DNSSEC-validated (AD=false)") else . end
        | [.Answer[]? | select(.type == 16)] | .[0].data // error("no TXT answer")'
}

# --- 判定 --------------------------------------------------------------------

# 出力: ok | stale | fire
decide() {
  local value="$1"
  [[ "$value" == KILL:* ]] || { echo ok; return; }

  local ts="${value#KILL:}" kill_epoch
  if ! kill_epoch="$(date -d "$ts" +%s 2>/dev/null)"; then
    # 解釈できない時刻は「いつ発動されたか分からない」ので、古いものとして無視する (fail-open)。
    log "unparseable KILL timestamp '$ts' — treating as stale"
    echo stale
    return
  fi
  # 発動時刻が自分の起動より前なら、DoH のキャッシュに残った古い KILL か、
  # 解除し忘れて再起動した状況。いずれも落とすべきではない (DESIGN.md §6.2)。
  if (( kill_epoch >= BOOT_TS )); then echo fire; else echo stale; fi
}

fire() {
  log "FIRE: launching fire.sh as transient unit scuttle-fire"
  # 前回の fire が失敗して unit が failed のまま残っていると同名で起動できないので先に片付ける。
  systemctl reset-failed scuttle-fire.service 2>/dev/null || true
  # agent とは別 unit にする理由: agent の終了・再起動・停止と fire の運命を切り離すため。
  # DefaultDependencies=no: 電源断のフォールバック経路 (SysRq o) が shutdown を始めても、
  # この unit が停止対象に含まれないようにする。
  if systemd-run --quiet --collect --unit=scuttle-fire \
       --property=DefaultDependencies=no "$SCUTTLE_DIR/fire.sh"; then
    return 0
  fi
  # systemd-run が使えない場合の最終手段: 自分自身を fire.sh に置き換える。
  # バックグラウンド起動して exit すると、agent の cgroup ごと systemd に殺されるので exec にする。
  log "systemd-run failed — exec'ing fire.sh in place of agent"
  exec "$SCUTTLE_DIR/fire.sh"
}

# --- メインループ ------------------------------------------------------------

# systemctl stop を sleep の途中でも即座に受け付けるため、sleep は子プロセスにして wait する。
trap 'exit 0' TERM INT

log "started: profile=$SCUTTLE_PROFILE record=$SCUTTLE_RECORD_NAME boot_ts=$BOOT_TS interval=${INTERVAL}s dry_run=$SCUTTLE_DRY_RUN"

last_state=""
while true; do
  src="" value="" err=""
  if out="$(read_via_api 2>&1)"; then
    src=api; value="$out"
  else
    api_err="$out"
    if out="$(read_via_doh 2>&1)"; then
      src=doh; value="$out"
    else
      err="api: ${api_err//$'\n'/ } / doh: ${out//$'\n'/ }"
    fi
  fi

  if [[ -z "$src" ]]; then
    decision=unavailable
    state="unavailable"
  else
    value="$(normalize_txt "$value")"
    decision="$(decide "$value")"
    state="src=$src decision=$decision value=$value"
  fi

  # 平常時に 5 秒ごとに journal を埋めないよう、状態が変わったときだけログに出す。
  if [[ "$state" != "$last_state" ]]; then
    case "$decision" in
      unavailable) log "flag unavailable, fail-open (doing nothing): $err" ;;
      fire)
        if [[ "$SCUTTLE_DRY_RUN" == 1 ]]; then
          log "[dry-run] would fire now ($state); continuing to monitor"
        else
          log "$state"
        fi ;;
      *) log "$state" ;;
    esac
    last_state="$state"
  fi

  if [[ "$decision" == fire && "$SCUTTLE_DRY_RUN" != 1 ]]; then
    fire
    exit 0
  fi

  if (( ONCE )); then
    echo "boot_ts=$BOOT_TS source=${src:-none} value=${value:-} decision=$decision"
    exit 0
  fi

  sleep "$INTERVAL" &
  wait $!
done
