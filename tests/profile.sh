# shellcheck shell=bash
# tests/profile.sh — e2e テスト用 VM (Lima, hostname: lima-scuttle-test) のノードスクリプト。
# deploy 時に profiles/lima-scuttle-test.sh として VM 内に配置される。
#
# 役割:  vm-setup.sh が作った使い捨ての環境 — loop デバイス上の LUKS ボリュームと Vault dev コンテナ — を閉じる。
#        local-media-server.sh と vps-hashicorp-vault.sh の両方の手順を 1 ノードで通すための合成。
# 秘密:  SCUTTLE_VAULT_SEAL_TOKEN (.env) — Vault dev の root トークン。deploy が "root" を書く
# 依存:  docker, fuser, umount, cryptsetup, dmsetup, curl

MEDIA_MOUNT="/mnt/scuttle-test"
LUKS_MAPPER="scuttle_test"
VAULT_ADDR="http://127.0.0.1:8200"
VAULT_CONTAINER="vault-test"

profile_check() {
  need docker fuser umount cryptsetup dmsetup curl || return 1
  require_vars SCUTTLE_VAULT_SEAL_TOKEN || return 1
  [[ -e "/dev/mapper/$LUKS_MAPPER" ]] || log "warning: /dev/mapper/$LUKS_MAPPER does not exist (run vm-setup.sh)"
}

phase1() {
  # Vault を先に seal する。docker kill でコンテナを消してからでは seal API の経路を検証できない。
  if printf 'header = "X-Vault-Token: %s"\n' "$SCUTTLE_VAULT_SEAL_TOKEN" \
       | run curl -sS --fail --max-time 5 -X PUT -K - "$VAULT_ADDR/v1/sys/seal"; then
    log "vault sealed via API"
  else
    log "seal API failed — stopping container $VAULT_CONTAINER"
    run timeout 8 docker stop -t 5 "$VAULT_CONTAINER"
  fi

  # LUKS: local-media-server.sh と同じ手順 (docker kill 対象は無し)
  run timeout 1 fuser -km "$MEDIA_MOUNT"
  run timeout 1 umount -lf "$MEDIA_MOUNT"
  if run timeout 2 cryptsetup close "$LUKS_MAPPER"; then
    return 0
  fi
  run timeout 2 dmsetup remove --force --deferred "$LUKS_MAPPER"
}
