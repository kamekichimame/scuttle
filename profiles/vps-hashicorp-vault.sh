# shellcheck shell=bash
# profiles/vps-hashicorp-vault.sh — HashiCorp Vault を動かす VPS
#
# 役割:  minio-kes の KMS バックエンド (HashiCorp Vault)。Docker でホストネットワークにて稼働
# 秘密:  SCUTTLE_VAULT_SEAL_TOKEN (.env) — sys/seal だけを許可したポリシーのトークン
# 依存:  curl, docker
#
# このファイルがこのノードの発動手順の唯一の定義。値は .env ではなくここに書く。
# fire.sh から source され phase1 が、install.sh から source され profile_check が呼ばれる。

# Vault のリスナーは NetBird の IP にしかバインドしていない (127.0.0.1 では届かない) ので、
# このノードの NetBird IP を書く。
VAULT_ADDR="http://100.83.23.14:8200"
VAULT_CONTAINER="hashicorp-vault"

profile_check() {
  need curl docker || return 1
  require_vars SCUTTLE_VAULT_SEAL_TOKEN || return 1
  if [[ "$VAULT_ADDR" == *NETBIRD_IP* ]]; then
    log "VAULT_ADDR still has the NETBIRD_IP placeholder — edit profiles/vps-hashicorp-vault.sh"
    return 1
  fi
}

phase1() {
  # seal を優先する。barrier key を即座に RAM から消す、Vault として正規の操作だから。
  # トークンは argv に載せると ps や journal に出るため、curl の設定として stdin から渡す。
  # 既に sealed の場合 API は 400 を返すが、目的は達成されているので docker stop へ進んでも害はない。
  if printf 'header = "X-Vault-Token: %s"\n' "$SCUTTLE_VAULT_SEAL_TOKEN" \
       | run curl -sS --fail --max-time 5 -X PUT -K - "$VAULT_ADDR/v1/sys/seal"; then
    log "vault sealed via API"
    return 0
  fi

  # API が応答しない場合の保険。プロセスを終了させれば鍵はメモリから消える。
  log "seal API failed — stopping container $VAULT_CONTAINER"
  run timeout 8 docker stop -t 5 "$VAULT_CONTAINER"
}
