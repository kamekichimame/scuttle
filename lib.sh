# shellcheck shell=bash
# lib.sh — agent.sh / fire.sh / profiles/*.sh が共有する関数群。
# 単体では実行せず、source して使う。

# ログは stderr に出す。systemd 配下では stderr が journald に届き、
# タイムスタンプや unit 名は journald が付けるのでここでは付けない。
log() {
  printf 'scuttle: %s\n' "$*" >&2
}

die() {
  log "$*"
  exit 1
}

# /etc/scuttle.env を読み、全変数を export する。
# fire.sh は Phase 1 を timeout 配下の子 bash で実行するため、export しないと
# ノードスクリプトから SCUTTLE_* が見えない。
load_env() {
  local file="$1"
  [[ -r "$file" ]] || die "env file not readable: $file"
  set -a
  # shellcheck disable=SC1090  # パスは実行時に決まる
  source "$file"
  set +a
}

# 必須変数が全て空でないことを確認する。足りない変数名を全部ログに出してから失敗する。
# 1 つずつ止まると設定ミスの発見に何度も往復することになるため。
require_vars() {
  local missing=()
  local name
  for name in "$@"; do
    [[ -n "${!name:-}" ]] || missing+=("$name")
  done
  if (( ${#missing[@]} > 0 )); then
    log "missing required variables: ${missing[*]}"
    return 1
  fi
}

# 必要なコマンドが全て PATH にあることを確認する。無いものを全部ログに出してから失敗する。
# 発動時に「コマンドが無い」で失敗するのは最悪なので、install.sh とノードスクリプトの
# profile_check がインストール時点で呼ぶ。
need() {
  local missing=()
  local cmd
  for cmd in "$@"; do
    command -v "$cmd" >/dev/null 2>&1 || missing+=("$cmd")
  done
  if (( ${#missing[@]} > 0 )); then
    log "missing commands: ${missing[*]}"
    return 1
  fi
}

# run: 破壊的コマンドは全てこれを経由して呼ぶ。
# SCUTTLE_DRY_RUN=1 のときは実行せずログに出すだけなので、ノードスクリプト側は
# dry-run かどうかを意識しなくてよい。
# 引数に秘密情報を含めてはならない（ログと ps に出る）。トークンは stdin 経由で渡す。
run() {
  if [[ "${SCUTTLE_DRY_RUN:-0}" == 1 ]]; then
    log "[dry-run] $*"
    return 0
  fi
  log "[run] $*"
  "$@"
}

# TXT レコードの値を正規化する。
# Cloudflare API の content も DoH JSON の data も TXT を "\"OK\"" のように
# 二重引用符で包んで返すため、外側の引用符を 1 組だけ剥がす。
normalize_txt() {
  local v="$1"
  v="${v#\"}"
  v="${v%\"}"
  printf '%s' "$v"
}
