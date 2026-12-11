#!/bin/bash
# tests/e2e.sh — end-to-end tests in a disposable Lima VM (run on the development machine).
#
#   e2e.sh vm          create and start the VM (only start it if it exists)
#   e2e.sh deploy [1]  build the package in the VM, install it, write the test configuration and hooks
#                      (with 1: dry_run = true)
#   e2e.sh stage-a     scuttle check / status, and scuttle fire without power-off: dry run, real hooks,
#                      time limits, a missing configuration, an untrusted hook, the hook environment
#   e2e.sh stage-c     API blocked -> DoH; both blocked -> fail-open; token file missing -> DoH
#   e2e.sh stage-b     live trigger through the test record -> VM powers off -> reboot ->
#                      the stale KILL is ignored -> flag set back to OK
#   e2e.sh all         all of the above, in that order
#   e2e.sh destroy     delete the VM
#
# Requires lima and jq, and tests/.env (see tests/.env.example). stage-b needs the test edit token.
# Set SCUTTLE_E2E_ENV to use an env file elsewhere.

set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
ENV_FILE="${SCUTTLE_E2E_ENV:-$HERE/.env}"
set -a; source "$ENV_FILE"; set +a
export SCUTTLE_E2E_ENV="$ENV_FILE"   # for flag.sh
VM="${SCUTTLE_TEST_VM:-scuttle-test}"
VM_REPO="/home/${USER}.linux/scuttle"
HOOK_LOG=/var/lib/scuttle-e2e/hooks.log

pass=0; fail=0
ok()   { echo "  PASS: $*"; ((pass++)) || true; }
ng()   { echo "  FAIL: $*"; ((fail++)) || true; }
check(){ if [[ "$3" == *"$2"* ]]; then ok "$1"; else ng "$1 — expected '$2' in: $3"; fi; }
check_not(){ if [[ "$3" != *"$2"* ]]; then ok "$1"; else ng "$1 — did not expect '$2' in: $3"; fi; }
hdr()  { echo; echo "=== $* ==="; }

vm()      { limactl shell "$VM" -- bash -c "$*"; }
vmroot()  { limactl shell "$VM" -- sudo bash -c "$*"; }
vmstate() { limactl list --json 2>/dev/null | jq -r --arg n "$VM" 'select(.name==$n) | .status'; }
wait_state() { # wait_state Running 120
  local want="$1" secs="${2:-120}" i
  for ((i=0; i<secs; i++)); do [[ "$(vmstate)" == "$want" ]] && return 0; sleep 1; done
  return 1
}
# When the guest powers itself off, Lima (vz) keeps reporting it as Running, so
# limactl list cannot tell. Wait for the host agent's "vm state change: stopped".
HA_LOG="$HOME/.lima/$VM/ha.stderr.log"
wait_guest_down() { # wait_guest_down <first log line> <seconds>
  local from="$1" secs="${2:-90}" i
  for ((i=0; i<secs; i++)); do
    tail -n +"$from" "$HA_LOG" 2>/dev/null | grep -q 'vm state change: stopped' && { echo "$i"; return 0; }
    sleep 1
  done
  return 1
}

# The test configuration. Hooks: "record" logs its calls; "hang" hangs in fire.
write_config() { # write_config <dry_run: true|false>
  vmroot "install -m 0600 /dev/stdin /etc/scuttle/config.toml" <<TOML
version = 1
dry_run = $1
poll_interval_sec = 2

[flag]
record_name = "$SCUTTLE_RECORD_NAME"

[flag.cloudflare]
zone_id = "$SCUTTLE_CF_ZONE_ID"
record_id = "$SCUTTLE_CF_RECORD_ID"
read_token_file = "cf-read-token"

[hooks]
total_timeout_sec = 6

[[hooks.run]]
name = "record"
command = ["hooks/record"]
timeout_sec = 3
env = { E2E_VALUE = "passed-through" }

[[hooks.run]]
name = "hang"
command = ["hooks/hang"]
timeout_sec = 2
TOML
}

do_vm() {
  hdr "vm"
  if ! limactl list --json 2>/dev/null | jq -e --arg n "$VM" 'select(.name==$n)' >/dev/null; then
    limactl create --name="$VM" --tty=false --vm-type=vz --cpus=2 --memory=4 template://ubuntu-24.04
  fi
  [[ "$(vmstate)" == Running ]] || limactl start --tty=false "$VM"
  check "vm is up" "Linux" "$(vm uname -s)"
}

do_deploy() {  # do_deploy [dry_run=0]
  local dry=false; [[ "${1:-0}" == 1 ]] && dry=true
  hdr "deploy (dry_run=$dry)"
  # The shared home is read-only in the VM, so build from a copy.
  vm "rm -rf '$VM_REPO' && mkdir -p '$VM_REPO' && cp -r '$REPO'/. '$VM_REPO'/ && rm -rf '$VM_REPO/.git' '$VM_REPO/tests/.env' '$VM_REPO/dist'"
  local deb; deb="$(vm "cd '$VM_REPO' && packaging/build-deb.sh 0.0.0~e2e dist")"
  vmroot "DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --reinstall '$VM_REPO/$deb' >/dev/null"
  check "package installed" "0.0.0~e2e" "$(vm 'scuttle --version')"
  vmroot "install -o root -g root -m 0755 '$VM_REPO'/tests/e2e-hooks/* /etc/scuttle/hooks/ && rm -rf /var/lib/scuttle-e2e"
  printf '%s\n' "$SCUTTLE_CF_READ_TOKEN" | vmroot "install -m 0600 /dev/stdin /etc/scuttle/cf-read-token"
  write_config "$dry"
  local out
  if out="$(vmroot "scuttle check" 2>&1)"; then ok "scuttle check passes"; else ng "scuttle check failed: $out"; fi
  check "check: hook record passed" "hook record: check passed" "$out"
  vmroot "systemctl restart scuttle-agent"
  sleep 3
  if vmroot "systemctl is-active scuttle-agent" >/dev/null; then ok "agent active"; else ng "agent not active"; fi
  out="$(vmroot "scuttle status" 2>&1 || true)"
  check "status reads OK via api" "source=api value=OK decision=ok" "$out"
}

do_stage_a() {
  local out env_names elapsed start
  hdr "stage-a: fire --dry-run calls hooks with check, no power-off"
  vmroot "rm -rf /var/lib/scuttle-e2e"
  # --no-poweroff as well: if --dry-run ever stops working, the VM stays up and the test reports it.
  out="$(vmroot "scuttle fire --dry-run --no-poweroff" 2>&1 || true)"
  check "dry run" "dry_run=1" "$out"
  check "power-off skipped" "[dry-run] power-off skipped" "$out"
  check "record hook called with check" "record check" "$(vmroot "cat $HOOK_LOG" 2>&1)"

  hdr "stage-a: fire --no-poweroff runs the hooks for real within the time limits"
  vmroot "rm -rf /var/lib/scuttle-e2e"
  start=$(date +%s)
  out="$(vmroot "scuttle fire --no-poweroff" 2>&1 || true)"
  elapsed=$(( $(date +%s) - start ))
  check "record hook ran" "hook record: ok" "$out"
  check "record hook output relayed" "hook record: recorded fire (E2E_VALUE=passed-through)" "$out"
  check "hang hook killed" "hook hang: timed out after 2s" "$out"
  check "power-off skipped" "power-off skipped (--no-poweroff)" "$out"
  if (( elapsed < 15 )); then ok "fire finished in ${elapsed}s"; else ng "fire took ${elapsed}s"; fi
  check "record hook called with fire" "record fire" "$(vmroot "cat $HOOK_LOG" 2>&1)"
  # Anchored: an unanchored pattern also matches the sudo / bash -c running pgrep.
  if vmroot "pgrep -f '^sleep 300\$'" >/dev/null; then ng "hang hook's child survived"; else ok "hang hook's children killed"; fi

  hdr "stage-a: hooks get a minimal environment"
  env_names="$(vmroot "cat /var/lib/scuttle-e2e/env-fire" 2>&1)"
  check "SCUTTLE_HOOK_NAME passed" "SCUTTLE_HOOK_NAME" "$env_names"
  check "configured env passed" "E2E_VALUE" "$env_names"
  check_not "invocation id not inherited" "INVOCATION_ID" "$env_names"
  check_not "sudo variables not inherited" "SUDO_USER" "$env_names"

  hdr "stage-a: a missing configuration still reaches power-off"
  out="$(vmroot "scuttle fire --no-poweroff --config /nonexistent.toml" 2>&1 || true)"
  check "no hooks" "no hooks will run" "$out"
  check "reaches power-off phase" "power-off skipped (--no-poweroff)" "$out"

  hdr "stage-a: an untrusted hook is not run"
  vmroot "install -d -m 0700 /etc/scuttle/e2e && install -m 0777 /etc/scuttle/hooks/record /etc/scuttle/e2e/open-hook && \
    printf 'version = 1\n[flag]\nrecord_name = \"x.example\"\n[[hooks.run]]\nname = \"open\"\ncommand = [\"open-hook\"]\n' \
    | install -m 0600 /dev/stdin /etc/scuttle/e2e/config.toml && chmod 0777 /etc/scuttle/e2e/open-hook"
  vmroot "rm -rf /var/lib/scuttle-e2e"
  out="$(vmroot "scuttle fire --no-poweroff --config /etc/scuttle/e2e/config.toml" 2>&1 || true)"
  check "untrusted hook refused" "hook open: not run" "$out"
  if vmroot "test -e $HOOK_LOG"; then ng "untrusted hook ran"; else ok "untrusted hook did not run"; fi
  out="$(vmroot "scuttle check --config /etc/scuttle/e2e/config.toml" 2>&1 || true)"
  check "check reports it" "FAIL  hook open:" "$out"
  vmroot "rm -rf /etc/scuttle/e2e"
}

do_stage_b() {
  hdr "stage-b: live trigger -> power-off -> reboot -> stale KILL ignored"
  [[ -n "${SCUTTLE_TEST_CF_EDIT_TOKEN:-}" ]] || { ng "SCUTTLE_TEST_CF_EDIT_TOKEN not set — cannot flip the flag"; return; }
  do_deploy 0 >/dev/null
  vmroot "rm -rf /var/lib/scuttle-e2e"
  if vmroot "systemctl is-active scuttle-agent" >/dev/null; then ok "agent active"; else ng "agent not active"; fi
  local before; before="$(vm 'awk "/^btime/{print \$2}" /proc/stat')"
  local mark; mark=$(( $(wc -l < "$HA_LOG") + 1 ))
  "$HERE/flag.sh" kill
  local secs
  if secs="$(wait_guest_down "$mark" 90)"; then ok "VM powered off ${secs}s after KILL was written"; else ng "VM still running 90s after KILL"; fi
  # The host agent keeps the dead guest as Running: force-stop before starting again.
  limactl stop -f "$VM" >/dev/null 2>&1 || true
  limactl start --tty=false "$VM" >/dev/null 2>&1
  wait_state Running 120 || ng "VM did not come back"
  sleep 5
  local j; j="$(vmroot 'journalctl -b -1 -o cat -u scuttle-agent -u scuttle-fire' 2>&1 || true)"
  check "agent decided to fire" "decision=fire" "$j"
  check "fire launched as a transient unit" "FIRE: launching scuttle fire as transient unit" "$j"
  check "record hook ran" "hook record: ok" "$j"
  check "hang hook killed" "hook hang: timed out" "$j"
  check "power-off reached" "power-off: syncing and powering off" "$j"
  check "hook output survived power-off" "record fire" "$(vmroot "cat $HOOK_LOG" 2>&1)"
  local after; after="$(vm 'awk "/^btime/{print \$2}" /proc/stat')"
  if (( after > before )); then ok "rebooted (btime $before -> $after)"; else ng "btime did not advance"; fi
  local out; out="$(vmroot "scuttle status" 2>&1 || true)"
  check "stale KILL ignored after reboot" "decision=stale" "$out"
  if vmroot "systemctl is-active scuttle-agent" >/dev/null; then ok "agent running after reboot"; else ng "agent not running after reboot"; fi
  "$HERE/flag.sh" ok
  sleep 3
  out="$(vmroot "scuttle status" 2>&1 || true)"
  check "back to ok" "decision=ok" "$out"
}

do_stage_c() {
  local out
  hdr "stage-c: API blocked -> DoH; both blocked -> fail-open"
  vmroot "sed -i '/scuttle-e2e/d' /etc/hosts; echo '127.0.0.1 api.cloudflare.com # scuttle-e2e' >> /etc/hosts"
  out="$(vmroot "scuttle status" 2>&1 || true)"
  check "falls back to doh" "source=doh value=OK decision=ok" "$out"
  vmroot "echo '127.0.0.1 cloudflare-dns.com # scuttle-e2e' >> /etc/hosts"
  out="$(vmroot "scuttle status" 2>&1 || true)"
  check "unavailable when both are unreachable" "decision=unavailable" "$out"
  vmroot "sed -i '/scuttle-e2e/d' /etc/hosts"
  out="$(vmroot "scuttle status" 2>&1 || true)"
  check "api restored" "source=api" "$out"

  hdr "stage-c: token file missing -> DoH, without a restart"
  vmroot "mv /etc/scuttle/cf-read-token /etc/scuttle/cf-read-token.e2e"
  out="$(vmroot "scuttle status" 2>&1 || true)"
  check "doh while the token file is missing" "source=doh" "$out"
  check "reason reported" "cannot read read_token_file" "$out"
  sleep 3
  check "agent logs the reason" "cannot read read_token_file" "$(vmroot 'journalctl -u scuttle-agent -n 5 -o cat')"
  vmroot "mv /etc/scuttle/cf-read-token.e2e /etc/scuttle/cf-read-token"
  sleep 3
  check "agent back on the api" "src=api" "$(vmroot 'journalctl -u scuttle-agent -n 1 -o cat')"
}

do_destroy() { hdr "destroy"; limactl delete -f "$VM" || true; }

case "${1:-}" in
  vm)      do_vm ;;
  deploy)  do_deploy "${2:-0}" ;;
  stage-a) do_stage_a ;;
  stage-b) do_stage_b ;;
  stage-c) do_stage_c ;;
  all)     do_vm; do_deploy 0; do_stage_a; do_stage_c; do_stage_b ;;
  destroy) do_destroy ;;
  *) sed -n '2,17p' "$0"; exit 2 ;;
esac
echo; echo "passed=$pass failed=$fail"
(( fail == 0 ))
