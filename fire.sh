#!/bin/bash
# fire.sh — scuttle の執行器。
#
# Phase 1: ノード固有の処理 (ノードスクリプト profiles/<SCUTTLE_PROFILE>.sh の phase1) をタイムアウト付きで実行する
# Phase 2: Phase 1 の成否にかかわらず電源を落とす
# 設計の詳細は DESIGN.md §4.4 / §7 を参照。
#
# 使い方:
#   fire.sh [--dry-run] [--no-poweroff] [--profile NAME]
#   --dry-run       破壊的コマンドを実行せずログに出すだけ (SCUTTLE_DRY_RUN=1 でも同じ)。Phase 2 も行わない
#   --no-poweroff   Phase 1 は実行し、Phase 2 (電源断) だけ行わない。テスト用 LUKS ボリュームでの検証用
#   --profile NAME  .env の SCUTTLE_PROFILE を上書きする。テスト用

set -uo pipefail
# -e は付けない。どのステップが失敗しても Phase 2 に到達させることが最優先。

SCUTTLE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$SCUTTLE_DIR/lib.sh"

ENV_FILE="${SCUTTLE_ENV_FILE:-/etc/scuttle.env}"
NO_POWEROFF=0
DRY_RUN_FLAG=0
PROFILE_OVERRIDE=""
while (( $# > 0 )); do
  case "$1" in
    --dry-run)     DRY_RUN_FLAG=1 ;;
    --no-poweroff) NO_POWEROFF=1 ;;
    --profile)     PROFILE_OVERRIDE="${2:-}"; shift ;;
    -h|--help)     sed -n '2,12p' "$0"; exit 0 ;;
    *)             die "unknown argument: $1" ;;
  esac
  shift
done

# .env が読めなくても止まらない。agent の起動後にファイルが消えた・権限が変わった場合でも Phase 2 に到達させる。
# 読めなければ既定値 (実走、profile=generic) で続け、Phase 1 を飛ばして電源断だけ行う。
# 読む間だけ set -u を外すのは、.env 内の未定義変数の展開で fire.sh ごと終了させないため。
if [[ -r "$ENV_FILE" ]]; then
  set +u
  load_env "$ENV_FILE"
  set -u
else
  log "env file not readable: $ENV_FILE — continuing with defaults"
fi
# --dry-run は .env より優先する。.env を読む前に設定すると .env の SCUTTLE_DRY_RUN="0" で上書きされる。
# agent からの発動は引数なしで起動されるので、この分岐は本番の発動経路に影響しない。
# dry-run になるのは --dry-run か値がちょうど "1" のときだけで、未設定や typo は実走として扱う
# (「設定ミスで落ちない」側には倒さない)。
if (( DRY_RUN_FLAG )); then SCUTTLE_DRY_RUN=1; fi
export SCUTTLE_DRY_RUN="${SCUTTLE_DRY_RUN:-0}"
PROFILE="${PROFILE_OVERRIDE:-${SCUTTLE_PROFILE:-generic}}"
PROFILE_FILE="$SCUTTLE_DIR/profiles/$PROFILE.sh"
PHASE1_TIMEOUT="${SCUTTLE_PHASE1_TIMEOUT:-10}"

log "fire: profile=$PROFILE dry_run=$SCUTTLE_DRY_RUN no_poweroff=$NO_POWEROFF phase1_timeout=${PHASE1_TIMEOUT}s"

# --- Phase 1 -----------------------------------------------------------------

if [[ -f "$PROFILE_FILE" ]]; then
  # ノードスクリプトは別プロセスの bash で実行する。coreutils の timeout は外部コマンドしか
  # 扱えないためで、timeout は子をプロセスグループごと殺すので、phase1 が起動した
  # コマンド (ハングした dmsetup 等) も道連れになる。
  # SCUTTLE_* は load_env が export 済みなので子からも見える。
  # shellcheck disable=SC2016  # $1 $2 は子 bash 側で展開させる
  timeout --kill-after=2 "$PHASE1_TIMEOUT" \
    bash -c 'source "$1" && source "$2" && phase1' _ "$SCUTTLE_DIR/lib.sh" "$PROFILE_FILE"
  rc=$?
  case $rc in
    0)       log "phase1 completed" ;;
    124|137) log "phase1 timed out after ${PHASE1_TIMEOUT}s — proceeding to phase2 anyway" ;;
    *)       log "phase1 exited with rc=$rc — proceeding to phase2 anyway" ;;
  esac
else
  # ノードスクリプトが無くても止まらない。「設定ミスで何も落ちない」が最悪の結果だから。
  log "profile file not found: $PROFILE_FILE — skipping phase1"
fi

# --- Phase 2 -----------------------------------------------------------------

sysrq() {
  # kernel.sysrq で該当キーが無効だと書き込みは失敗するが、次の手段へ進めばよいので無視する。
  echo "$1" > /proc/sysrq-trigger 2>/dev/null || log "sysrq '$1' not accepted (check kernel.sysrq)"
}

if [[ "$SCUTTLE_DRY_RUN" == 1 ]]; then
  log "[dry-run] phase2 skipped: would sync, sysrq s/u, then 'systemctl poweroff -ff' (fallbacks: poweroff -f, sysrq o, sysrq b)"
  exit 0
fi
if (( NO_POWEROFF )); then
  log "phase2 skipped (--no-poweroff)"
  exit 0
fi

log "phase2: powering off"
sync
sysrq s   # 緊急 sync。ダーティページを書き出し、電源断後の fsck を軽くする
sleep 1
sysrq u   # 全ファイルシステムを読み取り専用で再マウント。以後の書き込みを止める
sleep 1

# 主経路: systemd (PID 1) を経由せず reboot(2) を直接呼ぶ。unit の停止もプロセスの終了も待たない。
# 通常の poweroff は停止に失敗した unit を最大 90 秒待つため、押収シナリオでは使えない。
systemctl poweroff -ff
sleep 3

# systemd でないホスト向け (busybox / sysvinit では直接 syscall)。
# systemd では -f 1 つの systemctl と同じで PID 1 に依頼するため、上が失敗した状況では効きにくいが害もない。
log "still alive after 'systemctl poweroff -ff' — trying 'poweroff -f'"
poweroff -f
sleep 3

# SysRq 'o' (orderly poweroff) はカーネルがまず poweroff_cmd (既定 /sbin/poweroff) を起動し、
# systemd 環境では graceful shutdown になってしまう。exec に失敗した場合だけカーネルが
# 直接電源を切る (emergency_sync + kernel_power_off) 仕様なので、存在しないパスを書いてから 'o' を送り、
# ユーザー空間を一切経由しない即時電源断にする。
log "still alive — falling back to sysrq o (kernel-forced poweroff)"
echo /nonexistent > /proc/sys/kernel/poweroff_cmd 2>/dev/null \
  || log "could not override kernel.poweroff_cmd — sysrq o will be an orderly (slow) poweroff"
sysrq o
sleep 5

# 最終手段。emergency_restart() を直接呼ぶ、カーネル内で最も無条件な操作。
# 電源断ではなく再起動なので RAM は通電したままだが、root も media も LUKS なので
# 再起動後はパスフレーズ待ちで止まり、データは読めない。動き続けるよりは良い。
log "still alive — last resort: sysrq b (emergency reboot)"
sysrq b
