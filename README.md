# scuttle

**A kill switch for your Linux hosts, triggered by a Cloudflare DNS record.**

Flip one TXT record in Cloudflare DNS, from a phone shortcut anywhere, and every host that watches it runs your hooks (close encrypted volumes, seal a secrets manager, ...) and powers itself off within seconds. The encryption keys held in RAM are gone before a running machine can be seized.

## How it works

```mermaid
flowchart LR
    phone["Phone shortcut<br/>KILL / OK"]
    subgraph cf["Cloudflare DNS"]
        txt[("TXT record<br/>OK or KILL:#lt;time#gt;")]
    end
    subgraph hosts["Your hosts, each on its own"]
        a["Host A<br/>scuttle agent"]
        b["Host B<br/>scuttle agent"]
        c["Host C<br/>scuttle agent"]
    end
    phone -- "writes via the<br/>Cloudflare API" --> txt
    txt -- "each host reads it every few seconds<br/>(outbound HTTPS)" --> a
    txt --> b
    txt --> c
```

1. You press **KILL**. The shortcut writes `KILL:<current time>` to the record through the Cloudflare API.
2. Every host reads the record every few seconds over outbound HTTPS. Hosts never talk to each other and open no ports.
3. A host that sees a `KILL` newer than its own boot runs its hooks, one at a time, each with a time limit.
4. Then it powers off, whatever the hooks did.

What each host does with the value it reads:

```mermaid
flowchart TD
    read["Read the record<br/>(Cloudflare API, else DoH)"] --> value{"Value?"}
    value -- "cannot read: fail-open" --> idle["Do nothing,<br/>read again later"]
    value -- "OK" --> idle
    value -- "KILL from before this boot<br/>(stale, e.g. after a restart)" --> idle
    idle --> read
    value -- "KILL from after this boot" --> hooks["Run the hooks<br/>in order, time-limited"]
    hooks --> off["Power off"]
```

- **Fail-open**: if the record cannot be read (network or provider outage), nothing happens. An outage never powers hosts off.
- **Power-off is always reached** once firing starts, even if a hook fails, hangs, or the configuration is broken.
- **A stale `KILL` is ignored**, so a host you power on again does not fall straight back down, even if you forgot to set the record back to `OK`.

## Why Cloudflare DNS

The flag is an ordinary TXT record in a zone hosted on Cloudflare. That is what lets scuttle work without any server of your own:

```mermaid
flowchart LR
    host["scuttle agent"]
    subgraph cf["Cloudflare"]
        api["Cloudflare API"]
        doh["DNS over HTTPS<br/>resolver"]
        txt[("TXT record")]
    end
    host -- "1: API with a read token<br/>(immediate)" --> api --> txt
    host -. "2: DoH fallback, DNSSEC-validated<br/>(cached up to the TTL)" .-> doh -.-> txt
```

| | |
|---|---|
| **No server to run, seize or lose** | Cloudflare holds the flag. There is no coordinator, so there is nothing of yours on the trigger path that can be down or taken |
| **Trigger from anywhere** | Firing is one HTTPS request to the Cloudflare API. A phone shortcut sends it over mobile data, without a VPN |
| **Two independent read paths** | Hosts read through the API (instant) and fall back to DNS over HTTPS with DNSSEC validation if the API or the token fails |
| **Least privilege** | Only the phone holds the token that can write. Hosts hold a read-only token, or none at all with DoH only |
| **The free plan is enough** | A 1-minute TTL, DNSSEC and API tokens are all available on Cloudflare's free plan |

At the default 5-second interval, each host makes 60 API requests per 5 minutes. Cloudflare allows 1200 per user in that window, so one account serves about 20 hosts; raise `poll_interval_sec` for more.

The design and the reasons behind it are in [DESIGN.md](DESIGN.md). The rest of this README is the operator's manual.

---

## 1. Requirements

### Hosts

- Debian 12 or later, or Ubuntu 24.04 or later, with systemd (the package needs `python3` 3.11 or later)
- A synchronized clock (`timedatectl` shows `System clock synchronized: yes`). Trigger and boot times are compared
- Swap disabled or encrypted. Unencrypted swap can hold key material; scuttle cannot help with that
- Whatever your hooks need (for example `cryptsetup`)

### Cloudflare

- The DNS of a zone you control is hosted on Cloudflare
- DNSSEC is enabled on the zone, for the DoH fallback (or set `require_dnssec = false`)

---

## 2. Cloudflare setup

### 2.1 Create the flag record

Dashboard → your zone → DNS → Records → Add record

| Field | Value |
|---|---|
| Type | TXT |
| Name | A random, unguessable label (for example the output of `openssl rand -hex 4`) |
| Content | `OK` |
| TTL | 1 min |
| Proxy status | DNS only |

Anyone can read a TXT record, so keeping the name secret is what keeps others from reading the flag. The value is only ever `OK` or `KILL:<time>`, so a reader learns nothing else.

### 2.2 Enable DNSSEC

Dashboard → DNS → Settings → DNSSEC → Enable, then add the DS record at your registrar.

### 2.3 Create two API tokens

Dashboard → My Profile → API Tokens → Create Token → Custom token

| Token | Permission | Zone resources | Where it goes |
|---|---|---|---|
| **edit** | Zone / DNS / **Edit** | Include / Specific zone / your zone | The trigger only (your phone) |
| **read** | Zone / DNS / **Read** | Include / Specific zone / your zone | Every host |

- Never put the edit token on a host: it can power every host off.
- The read token can list **every record in the zone**, including the flag's name and the real addresses behind proxied records. A zone that holds only the flag keeps a leaked read token harmless. See DESIGN.md §10.

### 2.4 Note the zone ID and record ID

The zone ID is on the zone's overview page (API section). Look up the record ID with the read token:

```bash
curl -s -H "Authorization: Bearer <read token>" \
  "https://api.cloudflare.com/client/v4/zones/<zone ID>/dns_records?type=TXT&name=<record name>" \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["result"][0]["id"])'
```

---

## 3. Install on a host

### 3.1 Install the package

Download `scuttle_<version>_all.deb` and `SHA256SUMS` from the releases page and verify them (build provenance attestations exist only for releases made while the repository is public):

```bash
sha256sum -c SHA256SUMS
gh attestation verify scuttle_<version>_all.deb --repo kamekichimame/scuttle
```

```bash
sudo apt install ./scuttle_<version>_all.deb
```

The agent is enabled but does not start until `/etc/scuttle/config.toml` exists.

### 3.2 Write the configuration

Start from the annotated example. It starts in dry-run mode.

```bash
sudo install -m 0600 -o root -g root /usr/share/doc/scuttle/examples/config.toml /etc/scuttle/config.toml
sudoedit /etc/scuttle/config.toml
```

Fill in `record_name`, `zone_id` and `record_id`. Give the read token either inline (`read_token`) or as a file (`read_token_file`). A file can be produced by a secrets tool, rotated, or created after boot; it is read on every poll. To write it by hand:

```bash
sudo install -m 0600 -o root -g root /dev/null /etc/scuttle/cf-read-token
sudoedit /etc/scuttle/cf-read-token
```

Without any token, scuttle uses DoH only, and detection may lag by up to the record TTL.

The configuration decides what runs as root. It must be owned by root and must not be readable or writable by anyone else; scuttle refuses to run hooks from an unprotected configuration. If you keep it in version control, reference secrets by path and treat the record name as confidential.

### 3.3 Check and start

```bash
sudo scuttle check
```

`check` validates the configuration and its permissions, reads the flag through each path, runs every hook with `check`, and looks at the clock and SysRq support. It changes nothing. Fix every `FAIL`; read every `WARN`.

```bash
sudo systemctl start scuttle-agent
sudo scuttle status
# boot_ts=... source=api value=OK decision=ok
sudo journalctl -u scuttle-agent -f
```

`scuttle status` reads the flag once and never fires.

---

## 4. Hooks

A hook is an executable that does one site-specific step before power-off. scuttle runs only the hooks listed in the configuration, one at a time, in order:

```toml
[hooks]
total_timeout_sec = 10

[[hooks.run]]
name = "stop-db"
command = ["hooks/stop-db"]     # relative to /etc/scuttle/
timeout_sec = 3
env = { SERVICE = "postgresql" }
```

### The contract

| | |
|---|---|
| Arguments | `command`, then `fire` or `check` as the last argument |
| `fire` | Do the step. Keep going when a sub-step fails: power-off follows anyway |
| `check` | Verify only (dependencies, variables, secret files). Never change anything. Exit non-zero when something is missing. Used by `scuttle check` and by dry runs |
| Anything else | Exit 0 without doing anything |
| Time | Killed (with its child processes) after `timeout_sec`, or when `total_timeout_sec` for all hooks runs out. Put `timeout` on sub-steps that can hang |
| Environment | Only `PATH`, `HOME`, `SCUTTLE_HOOK_NAME` and the hook's `env`. Nothing else from scuttle's environment |
| Input / output | Standard input is `/dev/null`. Output goes to the journal, prefixed with the hook name |
| Runs as | root, in `/` |

### Placement

Put hooks in `/etc/scuttle/hooks/`, owned by root and not writable by group or others; the same applies to every directory above them. scuttle refuses to run a hook that fails this check, because anyone who can change it could run code as root. Do not point `command` into a user's checkout; copy the file:

```bash
sudo install -o root -g root -m 0755 stop-db /etc/scuttle/hooks/
```

### Secrets

Pass the **path** of a secret file in `env`, and have the hook read it. Never pass a secret as a command-line argument (other processes can see it) and never print it (it ends up in the journal).

### Example

```sh
#!/bin/sh
# Stop a service whose data must not stay in use. SERVICE comes from env.
set -u
case "${1:-}" in
  check)
    command -v systemctl >/dev/null || { echo "systemctl not found"; exit 1; }
    [ -n "${SERVICE:-}" ] || { echo "SERVICE is not set"; exit 1; } ;;
  fire)
    timeout 3 systemctl kill --signal=SIGKILL "$SERVICE" ;;
  *)
    exit 0 ;;
esac
```

Run a hook on its own while writing it:

```bash
sudo env SERVICE=postgresql /etc/scuttle/hooks/stop-db check
```

---

## 5. The trigger

Anything that can send this request triggers every host:

```bash
curl -X PATCH "https://api.cloudflare.com/client/v4/zones/<zone ID>/dns_records/<record ID>" \
  -H "Authorization: Bearer <edit token>" -H "Content-Type: application/json" \
  --data "{\"content\":\"KILL:$(date -Iseconds)\"}"
```

`{"content":"OK"}` clears it. The time must be ISO 8601 (`2026-09-20T12:34:56+09:00`); a time without an offset is read as each host's local time.

### Example: iOS Shortcuts

Create two shortcuts.

**KILL**

| # | Action | Setting |
|---|---|---|
| 1 | Show Alert | "Power off all hosts?", with a Cancel button (guards against accidental taps) |
| 2 | Date | Current Date |
| 3 | Format Date | ISO 8601, include time |
| 4 | Text | `KILL:` followed by the output of step 3 |
| 5 | Get Contents of URL | see below |
| 6 | Show Result | the `success` field of step 5 |

Step 5: URL `https://api.cloudflare.com/client/v4/zones/<zone ID>/dns_records/<record ID>`, method PATCH, header `Authorization: Bearer <edit token>`, request body JSON with the text field `content` = output of step 4.

**OK**: the same without steps 2–4, with `content` set to `OK`.

Put KILL on the home screen or a lock screen widget: in an emergency there is no time to search for it. If the platform can lock the Shortcuts app behind biometrics, do so.

---

## 6. Testing on your hosts

Go from least to most disruptive. **All hosts that watch the same record react to it**: before writing `KILL`, make sure every host watching that record is in dry-run mode, or it will power off.

1. **Dry run with the real trigger (no effect).** With `dry_run = true` on every host, tail the journal, press KILL, and look for `[dry-run] would fire now`. Press OK and see `decision=ok` again. Do not leave the flag at KILL.
2. **Hooks in check mode (no effect).**
   ```bash
   sudo scuttle fire --dry-run
   ```
   Calls each hook with `check` and does not power off.
3. **Hooks for real, no power-off (planned maintenance of one host).**
   ```bash
   sudo scuttle fire --no-poweroff
   ```
   Runs each hook with `fire`. **Forgetting `--no-poweroff` powers the host off.** Then restore what the hooks stopped (or reboot and follow §7).
4. **Everything (planned outage of all hosts).** Set `dry_run = false` everywhere, restart the agents, press KILL, confirm every host went down, recover with §7, and read the previous boot's log:
   ```bash
   sudo journalctl -b -1 -u scuttle-agent -u scuttle-fire --no-pager
   ```
   The previous boot's log only exists if the journal is persistent (`/var/log/journal`), and the last lines before power-off may be lost.

---

## 7. Recovery

1. Set the flag back to `OK`.
2. Power the hosts on.
3. Unlock encrypted storage, unseal secrets managers, and start services that depend on them.
4. On each host, check that `sudo journalctl -u scuttle-agent -b` shows `decision=ok`.

Forgetting step 1 does not power hosts off again: a `KILL` older than the host's boot is ignored. Still set it back, so that the next KILL is unambiguous.

---

## 8. Operations

- **Logs**: `sudo journalctl -u scuttle-agent` (only state changes are logged) and `-u scuttle-fire`
- **Upgrade**: install the new package. The agent restarts; if the flag holds a `KILL` newer than the boot, it fires, as it should
- **Dry run on / off**: edit `dry_run`, then `sudo systemctl restart scuttle-agent`
- **Configuration changes**: `sudo scuttle check`, then restart the agent. A token file is re-read without a restart
- **Token rotation**: roll the token in Cloudflare and update the token file (or the configuration) and the trigger
- **Adding a host**: install, configure, check (§3)

### Troubleshooting

| Symptom | Where to look |
|---|---|
| `flag unavailable, fail-open` keeps appearing | Can the host reach `api.cloudflare.com` and the DoH resolver over HTTPS? Has the read token expired? |
| `src=doh` instead of `src=api` | The bracketed note says why the API was not used: a missing token file, an HTTP error, a wrong zone or record ID |
| DoH fails with `AD=false` | DNSSEC is not enabled on the zone. Enable it or set `require_dnssec = false` |
| KILL pressed but `decision=stale` | The host clock is off (`timedatectl`), or the trigger did not write an ISO 8601 time |
| `hook ...: not run:` | The hook or a directory above it is not owned by root, or is writable by others. `scuttle check` lists the details |
| A hook did not finish | `sudo journalctl -u scuttle-fire -b -1`. Power-off still cleared the keys |
| `check` warns that `/proc/sysrq-trigger` is missing | The kernel was built without SysRq support. Power-off still works through `systemctl poweroff -ff` and `reboot(2)`; only the sync, read-only remount and SysRq fallbacks are skipped. `kernel.sysrq` (often `0` after OS hardening) does not matter: it restricts only the keyboard |

---

## 9. Development

```bash
python3 -m unittest discover -s tests/unit     # unit tests (Python 3.11+)
packaging/build-deb.sh 0.0.0~dev dist          # build the package (on Debian or Ubuntu)
```

End-to-end tests run in a disposable virtual machine and power it off for real: see [tests/README.md](tests/README.md).

Releases are built by CI from version tags: `v1.2.3` is a release, `v1.2.3-rc1` a prerelease (Debian version `1.2.3~rc1`).

Every push to `develop` replaces the `dev` prerelease with a build of that commit, versioned `<last release>+dev<commit time>.g<commit>`. It upgrades cleanly to the next release. It is for testing only: do not run it on hosts you rely on.

---

## License

scuttle is licensed under the [Apache License 2.0](LICENSE).
