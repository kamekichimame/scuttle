#!/bin/bash
# tests/e2e.sh — Lima VM で scuttle の全経路を通す (Mac 側で実行)。
#
#   e2e.sh vm        VM を作成・起動する (存在すれば起動のみ)
#   e2e.sh setup     VM 内に使い捨て環境を作る (vm-setup.sh setup)
#   e2e.sh deploy    リポジトリを VM にコピーし、テスト用 .env とノードスクリプトを置いて install.sh
#   e2e.sh stage-a   fire.sh --no-poweroff を 2 回実走: 通常経路 (cryptsetup close) と強制経路 (dmsetup --force)
#   e2e.sh stage-b   agent 稼働中に flag.sh kill -> VM が電源断 -> 再起動 -> 古い KILL を無視 -> flag.sh ok
#   e2e.sh stage-c   API を遮断して DoH 経路、両方遮断して fail-open を確認
#   e2e.sh all       上を順に全部
#   e2e.sh destroy   VM を削除
#
# 前提: brew install lima、tests/.env (tests/.env.example 参照)。stage-b には Edit トークンが要る。

set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
set -a; source "$HERE/.env"; set +a
VM="${SCUTTLE_TEST_VM:-scuttle-test}"
PROFILE="lima-$VM"                 # Lima は hostname を lima-<name> にする
VM_REPO="/home/${USER}.linux/scuttle"

pass=0; fail=0
ok()   { echo "  PASS: $*"; ((pass++)) || true; }
ng()   { echo "  FAIL: $*"; ((fail++)) || true; }
check(){ if [[ "$3" == *"$2"* ]]; then ok "$1"; else ng "$1 — expected '$2' in: $3"; fi; }
hdr()  { echo; echo "=== $* ==="; }

vm()      { limactl shell "$VM" -- bash -c "$*"; }
vmroot()  { limactl shell "$VM" -- sudo bash -c "$*"; }
vmstate() { limactl list --json 2>/dev/null | jq -r --arg n "$VM" 'select(.name==$n) | .status'; }
wait_state() { # wait_state Running 120
  local want="$1" secs="${2:-120}" i
  for ((i=0; i<secs; i++)); do [[ "$(vmstate)" == "$want" ]] && return 0; sleep 1; done
  return 1
}
# ゲストが自分で電源を切っても Lima (vz) のホストエージェントは STATUS を Running のまま保持するので、
# limactl list では検知できない。ホストエージェントのログに出る "vm state change: stopped" を待つ。
HA_LOG="$HOME/.lima/$VM/ha.stderr.log"
wait_guest_down() { # wait_guest_down <ログの開始行> <秒>
  local from="$1" secs="${2:-90}" i
  for ((i=0; i<secs; i++)); do
    tail -n +"$from" "$HA_LOG" 2>/dev/null | grep -q 'vm state change: stopped' && { echo "$i"; return 0; }
    sleep 1
  done
  return 1
}

do_vm() {
  hdr "vm"
  if ! limactl list --json 2>/dev/null | jq -e --arg n "$VM" 'select(.name==$n)' >/dev/null; then
    limactl create --name="$VM" --tty=false --vm-type=vz --cpus=2 --memory=4 template://ubuntu-24.04
  fi
  [[ "$(vmstate)" == Running ]] || limactl start --tty=false "$VM"
  check "vm hostname" "$PROFILE" "$(vm hostname)"
}

do_setup() {
  hdr "setup"
  vmroot "bash -s setup" < "$HERE/vm-setup.sh"
}

do_deploy() {  # do_deploy [dry_run=0]
  local dry="${1:-0}"
  hdr "deploy (dry_run=$dry)"
  # リポジトリの共有マウントは読み取り専用なので、VM 内にコピーして .env を書く
  vm "rm -rf '$VM_REPO' && mkdir -p '$VM_REPO' && cp -r '$REPO'/. '$VM_REPO'/ && rm -rf '$VM_REPO/.git' '$VM_REPO/.env' '$VM_REPO/tests/.env'"
  vm "cp '$VM_REPO/tests/profile.sh' '$VM_REPO/profiles/$PROFILE.sh'"
  vm "cat > '$VM_REPO/.env'" <<ENV
SCUTTLE_PROFILE="$PROFILE"
SCUTTLE_RECORD_NAME="$SCUTTLE_RECORD_NAME"
SCUTTLE_CF_ZONE_ID="$SCUTTLE_CF_ZONE_ID"
SCUTTLE_CF_RECORD_ID="$SCUTTLE_CF_RECORD_ID"
SCUTTLE_CF_READ_TOKEN="$SCUTTLE_CF_READ_TOKEN"
SCUTTLE_DRY_RUN="$dry"
SCUTTLE_VAULT_SEAL_TOKEN="root"
ENV
  vmroot "cd '$VM_REPO' && ./install.sh"
  local out; out="$(vmroot "/usr/local/lib/scuttle/agent.sh --once" 2>&1 || true)"
  check "agent --once reads OK via api" "source=api value=OK decision=ok" "$out"
}

do_stage_a() {
  hdr "stage-a: --dry-run wins over SCUTTLE_DRY_RUN=0 in .env"
  vmroot "bash -s reopen" < "$HERE/vm-setup.sh" >/dev/null
  # --no-poweroff も付ける。--dry-run が効かない退行が起きても VM を落とさず、FAIL として報告させるため
  local out; out="$(vmroot "/usr/local/lib/scuttle/fire.sh --dry-run --no-poweroff" 2>&1 || true)"
  check "fire --dry-run: dry_run=1" "dry_run=1" "$out"
  check "fire --dry-run: seal only logged" "[dry-run] curl" "$out"
  local st; st="$(vmroot "bash -s status" < "$HERE/vm-setup.sh" 2>/dev/null)"
  check "fire --dry-run: mapper still present" "mapper:  present" "$st"
  check "fire --dry-run: vault still unsealed" "sealed=false" "$st"
  out="$(vmroot "/usr/local/lib/scuttle/agent.sh --dry-run --once" 2>&1 || true)"
  check "agent --dry-run: dry_run=1" "dry_run=1" "$out"

  hdr "stage-a: fire reaches phase2 even without a readable .env"
  # 既定値は実走なので --no-poweroff で止める。profile=generic なので Phase 1 では何も起きない
  out="$(vmroot "SCUTTLE_ENV_FILE=/nonexistent /usr/local/lib/scuttle/fire.sh --no-poweroff" 2>&1 || true)"
  check "missing .env: continues" "continuing with defaults" "$out"
  check "missing .env: generic profile" "profile=generic dry_run=0" "$out"
  check "missing .env: reaches phase2" "phase2 skipped (--no-poweroff)" "$out"

  hdr "stage-a: fire --no-poweroff, normal path"
  vmroot "bash -s reopen" < "$HERE/vm-setup.sh" >/dev/null
  out="$(vmroot "/usr/local/lib/scuttle/fire.sh --no-poweroff" 2>&1 || true)"
  check "vault sealed via API" "vault sealed via API" "$out"
  check "cryptsetup close ran" "[run] timeout 2 cryptsetup close scuttle_test" "$out"
  check "phase1 completed" "phase1 completed" "$out"
  check "phase2 skipped" "phase2 skipped (--no-poweroff)" "$out"
  st="$(vmroot "bash -s status" < "$HERE/vm-setup.sh" 2>/dev/null)"
  check "mapper gone" "mapper:  absent" "$st"
  check "vault sealed" "sealed=true" "$st"

  hdr "stage-a: fire --no-poweroff, forced path (block device held open)"
  vmroot "bash -s reopen" < "$HERE/vm-setup.sh" >/dev/null
  vmroot "bash -s hold-dev" < "$HERE/vm-setup.sh" >/dev/null
  out="$(vmroot "/usr/local/lib/scuttle/fire.sh --no-poweroff" 2>&1 || true)"
  check "cryptsetup close failed as expected" "Device scuttle_test is still in use" "$out"
  check "dmsetup --force ran" "[run] timeout 2 dmsetup remove --force --deferred scuttle_test" "$out"
  st="$(vmroot "bash -s status" < "$HERE/vm-setup.sh" 2>/dev/null)"
  check "crypt table replaced by error target" "table:   error" "$st"
  vmroot "systemctl stop scuttle-test-holder.service" || true
}

do_stage_b() {
  hdr "stage-b: live fire via DNS flag -> poweroff -> reboot -> stale KILL ignored"
  [[ -n "${SCUTTLE_TEST_CF_EDIT_TOKEN:-}" ]] || { ng "SCUTTLE_TEST_CF_EDIT_TOKEN not set — cannot flip the flag"; return; }
  vmroot "bash -s reopen" < "$HERE/vm-setup.sh" >/dev/null
  do_deploy 0 >/dev/null
  if vmroot "systemctl is-active scuttle-agent" >/dev/null; then ok "agent active"; else ng "agent not active"; fi
  local before; before="$(vm 'awk "/^btime/{print \$2}" /proc/stat')"
  local mark; mark=$(( $(wc -l < "$HA_LOG") + 1 ))
  "$HERE/flag.sh" kill
  local secs
  if secs="$(wait_guest_down "$mark" 90)"; then ok "VM powered off ${secs}s after KILL was written"; else ng "VM still alive 90s after KILL"; fi
  # ホストエージェントは死んだゲストを Running 扱いのまま抱えているので、強制停止してから起動し直す
  limactl stop -f "$VM" >/dev/null 2>&1 || true
  limactl start --tty=false "$VM" >/dev/null 2>&1
  wait_state Running 120 || ng "VM did not come back"
  sleep 5
  local j; j="$(vmroot 'journalctl -b -1 -o cat -u scuttle-agent -u scuttle-fire' 2>&1 || true)"
  check "agent decided fire" "decision=fire" "$j"
  check "fire launched as transient unit" "FIRE: launching fire.sh" "$j"
  check "vault sealed during fire" "vault sealed via API" "$j"
  check "phase2 reached" "phase2: powering off" "$j"
  local after; after="$(vm 'awk "/^btime/{print \$2}" /proc/stat')"
  if (( after > before )); then ok "rebooted (btime $before -> $after)"; else ng "btime did not advance"; fi
  local out; out="$(vmroot "/usr/local/lib/scuttle/agent.sh --once" 2>&1 || true)"
  check "stale KILL ignored after reboot" "decision=stale" "$out"
  if vmroot "systemctl is-active scuttle-agent" >/dev/null; then ok "agent running after reboot"; else ng "agent not running after reboot"; fi
  "$HERE/flag.sh" ok
  sleep 3
  out="$(vmroot "/usr/local/lib/scuttle/agent.sh --once" 2>&1 || true)"
  check "back to ok" "decision=ok" "$out"
  st="$(vmroot "bash -s status" < "$HERE/vm-setup.sh" 2>/dev/null)"
  check "mapper stays closed after reboot" "mapper:  absent" "$st"
}

do_stage_c() {
  hdr "stage-c: API blocked -> DoH; both blocked -> fail-open"
  vmroot "sed -i '/scuttle-e2e/d' /etc/hosts; echo '127.0.0.1 api.cloudflare.com # scuttle-e2e' >> /etc/hosts"
  local out; out="$(vmroot "/usr/local/lib/scuttle/agent.sh --once" 2>&1 || true)"
  check "falls back to doh" "source=doh value=OK decision=ok" "$out"
  vmroot "echo '127.0.0.1 cloudflare-dns.com # scuttle-e2e' >> /etc/hosts"
  out="$(vmroot "/usr/local/lib/scuttle/agent.sh --once" 2>&1 || true)"
  check "fail-open when both unreachable" "fail-open" "$out"
  vmroot "sed -i '/scuttle-e2e/d' /etc/hosts"
  out="$(vmroot "/usr/local/lib/scuttle/agent.sh --once" 2>&1 || true)"
  check "api restored" "source=api" "$out"
}

do_destroy() { hdr "destroy"; limactl delete -f "$VM" || true; }

case "${1:-}" in
  vm)      do_vm ;;
  setup)   do_setup ;;
  deploy)  do_deploy "${2:-0}" ;;
  stage-a) do_stage_a ;;
  stage-b) do_stage_b ;;
  stage-c) do_stage_c ;;
  all)     do_vm; do_setup; do_deploy 0; do_stage_a; do_stage_c; do_stage_b ;;
  destroy) do_destroy ;;
  *) sed -n '2,14p' "$0"; exit 2 ;;
esac
echo; echo "passed=$pass failed=$fail"
(( fail == 0 ))
