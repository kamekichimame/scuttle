#!/bin/bash
# install.sh — scuttle をこのノードに配置し、agent を有効化する。冪等なので更新時も同じコマンドで良い。
#
# 使い方:  sudo ./install.sh
#
# 行うこと:
#   1. 共通の依存コマンドの確認
#   2. .env の必須変数と、ノードスクリプトの profile_check による固有検証
#   3. スクリプト一式を /usr/local/lib/scuttle/ へコピー
#   4. .env を /etc/scuttle.env (root:root 0600) へコピー
#   5. systemd unit を配置して enable + restart

set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST=/usr/local/lib/scuttle
ENV_SRC="$SRC/.env"
ENV_DEST=/etc/scuttle.env
UNIT=scuttle-agent.service

# shellcheck source=lib.sh
source "$SRC/lib.sh"

[[ $EUID -eq 0 ]] || die "run as root (sudo ./install.sh)"
[[ -f "$ENV_SRC" ]] || die "$ENV_SRC not found — copy .env.example to .env and fill it in first"

# --- 1. 共通の依存コマンド ------------------------------------------------------

need curl jq date awk timeout systemd-run systemctl sync || exit 1

# --- 2. .env とノードスクリプトの検証 --------------------------------------------

load_env "$ENV_SRC"
require_vars SCUTTLE_PROFILE SCUTTLE_CF_ZONE_ID SCUTTLE_CF_RECORD_ID SCUTTLE_CF_READ_TOKEN SCUTTLE_RECORD_NAME \
  || die "fill in the missing variables in $ENV_SRC"

# ノードスクリプトが無ければ中止する。generic に黙って落とすと「電源は落ちるが LUKS を閉じない」
# 状態で稼働し続け、気付きにくい。generic にしたいなら明示させる。
PROFILE_FILE="$SRC/profiles/$SCUTTLE_PROFILE.sh"
[[ -f "$PROFILE_FILE" ]] || die "no such profile: $PROFILE_FILE"

# ノード固有の検証 (依存コマンド、秘密、デバイスの存在など) はノードスクリプト自身が知っている。
# profile_check を定義していれば呼び、失敗したら中止する。
# shellcheck disable=SC1090  # パスは実行時に決まる
source "$PROFILE_FILE"
if declare -F profile_check >/dev/null; then
  profile_check || die "profile_check failed for $SCUTTLE_PROFILE"
fi

# kernel.sysrq が s/u/o を許可していないと Phase 2 の前段が効かない。
# 電源断自体は systemctl poweroff -ff で行うので致命ではないが、知らせておく。
# sysctl は使わない。procps が無い環境では見つからず、値を 0 と取り違えるため。
# 数値でない値を算術式に渡すと set -u でインストールごと止まるので、先に確かめる。
if ! sysrq_val="$(cat /proc/sys/kernel/sysrq 2>/dev/null)" || [[ ! "$sysrq_val" =~ ^[0-9]+$ ]]; then
  log "warning: cannot read /proc/sys/kernel/sysrq — check it manually (need 1 or bits 16+32+128, e.g. 176)"
elif [[ "$sysrq_val" != 1 ]] && (( (sysrq_val & 176) != 176 )); then
  log "warning: kernel.sysrq=$sysrq_val does not allow sync/remount-ro/poweroff (need 1 or bits 16+32+128, e.g. 176)"
fi

# --- 3. スクリプト配置 -----------------------------------------------------------

install -d -m 0755 "$DEST" "$DEST/profiles"
install -m 0755 "$SRC/agent.sh" "$SRC/fire.sh" "$DEST/"
install -m 0644 "$SRC/lib.sh" "$DEST/"
install -m 0644 "$SRC"/profiles/*.sh "$DEST/profiles/"
[[ -f "$SRC/DESIGN.md" ]] && install -m 0644 "$SRC/DESIGN.md" "$DEST/"

# --- 4. .env 配置 ----------------------------------------------------------------
# トークンを含むので root 以外に読ませない。

install -m 0600 -o root -g root "$ENV_SRC" "$ENV_DEST"

# --- 5. systemd ------------------------------------------------------------------

install -m 0644 "$SRC/$UNIT" "/etc/systemd/system/$UNIT"
systemctl daemon-reload
systemctl enable "$UNIT" >/dev/null
systemctl restart "$UNIT"

log "installed: profile=$SCUTTLE_PROFILE dry_run=${SCUTTLE_DRY_RUN:-0}"
log "check:     sudo journalctl -u $UNIT -f"
log "one-shot:  sudo $DEST/agent.sh --once"
