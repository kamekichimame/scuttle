#!/bin/bash
# tests/vm-setup.sh — VM 内で root として実行する。使い捨てのテスト環境を作る (冪等)。
#
#   vm-setup.sh setup     パッケージ導入、LUKS ボリューム作成・マウント、Vault dev 起動、利用者プロセス配置
#   vm-setup.sh reopen    発動後に LUKS を開け直し、Vault dev を起動し直し、利用者を置き直す
#   vm-setup.sh hold-dev  ブロックデバイスを開いたまま握るプロセスを置く (cryptsetup close を失敗させ dmsetup 経路を通すため)
#   vm-setup.sh status    現在の状態を表示

set -euo pipefail

IMG=/var/tmp/scuttle-test.img
KEY=/root/scuttle-test.key
MAPPER=scuttle_test
MOUNT=/mnt/scuttle-test
VAULT_CONTAINER=vault-test

log() { printf 'vm-setup: %s\n' "$*" >&2; }

ensure_packages() {
  if ! command -v docker >/dev/null; then
    log "installing docker.io"
    DEBIAN_FRONTEND=noninteractive apt-get -qq update >/dev/null
    DEBIAN_FRONTEND=noninteractive apt-get -qq install -y docker.io cryptsetup psmisc jq curl >/dev/null
  fi
  systemctl is-active -q docker || systemctl start docker
}

ensure_luks() {
  if [[ ! -f "$IMG" ]]; then
    log "creating LUKS image $IMG"
    fallocate -l 64M "$IMG"
    head -c 32 /dev/urandom | base64 > "$KEY"; chmod 600 "$KEY"
    cryptsetup -q luksFormat "$IMG" --key-file "$KEY"
    cryptsetup open "$IMG" "$MAPPER" --key-file "$KEY"
    mkfs.ext4 -q "/dev/mapper/$MAPPER"
  fi
  if [[ ! -e "/dev/mapper/$MAPPER" ]]; then
    log "opening LUKS volume as $MAPPER"
    cryptsetup open "$IMG" "$MAPPER" --key-file "$KEY"
  fi
  mkdir -p "$MOUNT"
  mountpoint -q "$MOUNT" || mount "/dev/mapper/$MAPPER" "$MOUNT"
  # 発動時に fuser -km が殺す対象。マウント内を cwd にしたプロセスを systemd の transient unit で置く。
  systemctl is-active -q scuttle-test-busy.service \
    || systemd-run --quiet --collect --unit=scuttle-test-busy --working-directory="$MOUNT" sleep 86400
}

ensure_vault() {
  if docker ps --format '{{.Names}}' | grep -qx "$VAULT_CONTAINER"; then
    return
  fi
  docker rm -f "$VAULT_CONTAINER" >/dev/null 2>&1 || true
  log "starting Vault dev container"
  docker run -d --name "$VAULT_CONTAINER" --cap-add IPC_LOCK -p 127.0.0.1:8200:8200 \
    -e VAULT_DEV_ROOT_TOKEN_ID=root -e VAULT_DEV_LISTEN_ADDRESS=0.0.0.0:8200 hashicorp/vault >/dev/null
  for _ in $(seq 1 30); do
    curl -sf http://127.0.0.1:8200/v1/sys/seal-status >/dev/null && return
    sleep 1
  done
  log "vault did not become ready"; return 1
}

hold_dev() {
  # ブロックデバイスを fd で握る。fuser -km <mount> では殺せず umount -lf は成功するので、
  # cryptsetup close だけが Device busy で失敗し、dmsetup remove --force の経路を通せる。
  systemctl is-active -q scuttle-test-holder.service && return
  systemd-run --quiet --collect --unit=scuttle-test-holder \
    bash -c "exec 3</dev/mapper/$MAPPER; sleep 86400"
  sleep 1
}

status() {
  echo "mapper:  $([[ -e /dev/mapper/$MAPPER ]] && echo present || echo absent)"
  echo "table:   $(dmsetup table "$MAPPER" 2>/dev/null | awk '{print $3}' || echo none)"
  echo "mounted: $(mountpoint -q "$MOUNT" && echo yes || echo no)"
  echo "busy:    $(systemctl is-active scuttle-test-busy.service 2>/dev/null || true)"
  echo "holder:  $(systemctl is-active scuttle-test-holder.service 2>/dev/null || true)"
  echo "vault:   $(curl -sf --max-time 2 http://127.0.0.1:8200/v1/sys/seal-status | jq -r '"sealed=\(.sealed)"' || echo unreachable)"
}

case "${1:-}" in
  setup)    ensure_packages; ensure_luks; ensure_vault; status ;;
  reopen)   systemctl stop scuttle-test-holder.service 2>/dev/null || true
            ensure_luks; ensure_vault; status ;;
  hold-dev) hold_dev; status ;;
  status)   status ;;
  *) echo "usage: $0 setup|reopen|hold-dev|status" >&2; exit 2 ;;
esac
