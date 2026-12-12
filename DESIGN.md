# scuttle — Design

> **scuttle**: to deliberately sink one's own ship so that it does not fall into enemy hands.

scuttle is a **distributed kill switch that powers off a set of Linux hosts with a single action**. Each host runs an agent that watches a DNS TXT record. When the record says `KILL`, the host runs operator-defined hooks (for example, closing encrypted volumes or sealing a secrets manager) and then powers itself off, so that encryption keys held in RAM are gone before anyone can seize the running machine.

The trigger is a DNS record hosted by a managed DNS provider (Cloudflare). There is no coordinator server.

The key words "MUST", "MUST NOT", "SHOULD", "SHOULD NOT", and "MAY" in this document are to be interpreted as described in BCP 14 [RFC 2119] [RFC 8174] when, and only when, they appear in all capitals, as shown here.

---

## 1. Threat model

### Protected assets

Hosts that keep data on encrypted storage (dm-crypt/LUKS volumes, encrypted object storage, a secrets manager that holds the keys for other systems). While a host runs, the keys that unlock that data are in RAM.

### Threats in scope

- **Physical seizure or theft of running hosts.** A running host handed to a third party exposes the keys in RAM.
- The goal is to **make the data on every participating host unreadable within seconds to tens of seconds** of a single operator action.

### Threats out of scope

- Cold-boot attacks on RAM after power-off.
- Coercion to disclose passphrases or unseal keys.
- Compromise of the DNS provider account. It allows a false trigger (a denial of service that powers everything off), not data disclosure.

### Operating constraints

- The operator MUST be able to trigger from a mobile device on an arbitrary network, without a VPN connection.
- The trigger path MUST NOT depend on servers the operator runs. Self-hosted servers are among the hosts being shut down and are less available than a managed DNS provider.
- Some mobile automation tools cannot present client certificates, so the trigger MUST work with an HTTPS request authenticated by a bearer token.

---

## 2. Design principles

1. **Serverless.** The flag lives in managed DNS. Nothing on the trigger path can be seized or be down.
2. **Pull and autonomous.** Each host polls the flag over outbound HTTPS and powers itself off. Hosts do not talk to each other and open no listening ports. Adding a host means installing the agent.
3. **Fail-open.** When the flag cannot be read, the agent does nothing. A network or provider outage MUST NOT power hosts off.
4. **Power-off is always reached.** Once firing starts, power-off MUST happen whether the hooks succeed, fail, hang, or are misconfigured. Power-off itself clears the keys from RAM; hooks only make the shutdown cleaner.
5. **Generic core, site-specific hooks.** scuttle itself detects the flag, runs hooks, and powers off. It contains no knowledge of particular storage, services, or secrets managers. Site-specific steps are hooks that the operator writes and lists in the configuration.
6. **Secrets stay out of version control.** Secrets MAY be written in the configuration or read from separate files, so that the configuration can be committed when secrets are referenced by path.
7. **Manual steps are documented, not scripted away.** Record creation, token issuance, trigger setup, and recovery are described in the README.

---

## 3. Architecture

```mermaid
flowchart TB
    subgraph trigger["Trigger (operator)"]
        phone["Mobile device<br/>KILL / OK actions"]
    end

    subgraph cf["Cloudflare (managed, no own server)"]
        txt[("DNS TXT record<br/>OK | KILL:&lt;time&gt;")]
        api["Cloudflare API"]
        doh["DoH resolver"]
        api --- txt
        doh -. "cached for the record TTL" .- txt
    end

    subgraph nodes["Participating hosts (each autonomous)"]
        subgraph n1["Host A"]
            a1["scuttle agent"] --> f1["scuttle fire<br/>hooks → power-off"]
        end
        subgraph n2["Host B"]
            a2["scuttle agent"] --> f2["scuttle fire<br/>hooks → power-off"]
        end
    end

    phone -- "HTTPS PATCH<br/>(edit token)" --> api
    a1 -- "GET (read token)" --> api
    a2 -- "GET (read token)" --> api
    a1 -. "fallback" .-> doh
    a2 -. "fallback" .-> doh
```

### Communication

- **Trigger → Cloudflare**: only when firing or clearing, directly from the operator's network.
- **Host → Cloudflare**: each agent reads the flag every few seconds over outbound HTTPS.
- **Host ↔ host**: none. A host's hooks act only on that host, so that firing on one host does not depend on the state or reachability of another.

---

## 4. Components

### 4.1 Flag: a DNS TXT record

| Item | Value |
|---|---|
| Name | `<random label>.<zone>` (e.g. `k7x2q9.example.com`) |
| Type | TXT |
| TTL | 60 seconds (the lowest the provider allows; it bounds the detection delay on the DoH path) |
| Proxied | off |
| Value, normal | `OK` |
| Value, fire | `KILL:<ISO 8601 time of the trigger>` (e.g. `KILL:2026-09-20T12:34:56+09:00`) |

- Any value that does not start with `KILL:` means normal. A missing record or an unreadable value also means normal (fail-open).
- The time is the trigger's current time. Agents use it to ignore stale `KILL` values (§6.2).
- The record name SHOULD be a random, unguessable label. Anyone can read a TXT record through public DNS, so the secrecy of the name is the effective read access control. The value only ever contains `OK` or `KILL:<time>`, so reading it reveals nothing else.

### 4.2 Trigger

The trigger is any client that can send `PATCH /zones/{zone_id}/dns_records/{record_id}` to the Cloudflare API with a body of `{"content":"KILL:<time>"}` or `{"content":"OK"}`.

- The trigger MUST authenticate with an API token that can edit DNS in the flag's zone only (`Zone.DNS: Edit`, one zone).
- The edit token MUST NOT be stored on participating hosts. Anyone holding it can power every host off.
- The trigger SHOULD ask for confirmation before writing `KILL`.

### 4.3 Detector: `scuttle agent`

Runs on each host as a root systemd service and watches the flag.

```
at start:
  validate the configuration (exit 1 on error, so that systemd retries)
  boot_ts ← btime from /proc/stat

every poll_interval_sec:
  value ← Cloudflare API, if a read token is available   (timeout http_timeout_sec)
          otherwise or on failure: DoH                    (timeout http_timeout_sec)
          on failure: unavailable
  unavailable       → log only (fail-open)
  not KILL          → nothing
  KILL:ts, ts < boot_ts  → stale; log only
  KILL:ts, ts ≥ boot_ts  → fire

fire:
  launch `scuttle fire` as a separate transient systemd unit, then exit 0
```

- The agent MUST log a line only when the observed state changes, so that a steady state does not fill the journal.
- With `dry_run`, the agent MUST log that it would fire, MUST NOT launch `scuttle fire`, and MUST keep polling. It still reads the flag over the network.
- On SIGTERM the agent MUST exit promptly with status 0.

### 4.4 Executor: `scuttle fire`

```
1. read the configuration
   if it cannot be read or its hooks section is invalid: run no hooks, continue
2. hooks phase: run the configured hooks in order (§7.1)
3. power-off phase (§7.2)
```

- `scuttle fire` MUST reach the power-off phase regardless of any error in steps 1 and 2, including an unreadable or invalid configuration and unexpected exceptions.
- `scuttle fire` MUST validate only what it uses (`dry_run` and the hooks section). An error elsewhere in the configuration MUST NOT prevent the hooks from running.
- Firing is a dry run when `--dry-run` is given or the configuration's `dry_run` is the boolean `true`. Any other value, including a malformed one, MUST be treated as a real run, so that a configuration mistake does not leave a host running.
- In a dry run, `scuttle fire` MUST call each hook with `check` instead of `fire` and MUST NOT power off.
- With `--no-poweroff`, `scuttle fire` MUST run the hooks with `fire` and MUST NOT power off. This exists for testing hooks on a live host.

### 4.5 Hooks

A hook is an executable that performs one site-specific step before power-off. Hooks are listed explicitly in the configuration (§8). scuttle MUST NOT run files that are not listed, for example by scanning a directory.

#### Contract

| Item | Requirement |
|---|---|
| Invocation | scuttle MUST run `command` with `fire` or `check` appended as the last argument |
| `fire` | Perform the step. A hook SHOULD continue past failures of its own sub-steps, because power-off follows anyway |
| `check` | Verify without changing anything: dependencies, required variables, readable secret files. A hook MUST NOT make destructive changes in `check`. A non-zero exit means the check failed |
| Other arguments | A hook SHOULD exit 0 without doing anything, so that future scuttle versions can add invocations |
| Order | scuttle MUST run hooks one at a time, in the order listed |
| Time limit | scuttle MUST stop a hook when its `timeout_sec` or the remaining `total_timeout_sec` budget runs out, whichever comes first, by sending SIGKILL to the hook's process group. When the total budget is exhausted, scuttle MUST skip the remaining hooks |
| Exit status | In `fire`, scuttle MUST log it and continue with the next hook. In `check`, a non-zero status MUST make `scuttle check` fail |
| Standard input | scuttle MUST connect it to `/dev/null` |
| Output | scuttle MUST log standard output and standard error line by line, prefixed with the hook name |
| Working directory | `/` |
| Environment | scuttle MUST NOT pass its own environment to hooks. A hook MUST receive only `PATH`, `HOME`, `SCUTTLE_HOOK_NAME`, and the variables in its `env` table (which MAY override `PATH` and `HOME`) |

#### Trust

Hooks run as root, so a hook file that someone other than root can modify is a privilege escalation path.

- scuttle MUST refuse to run a hook unless the hook file and every directory on its path are owned by root (or by the user running scuttle) and are not writable by group or others. A world-writable directory with the sticky bit set is acceptable, because others cannot replace entries in it. The same check applies to the resolved path when the hook is a symbolic link.
- In `scuttle check`, a refused hook MUST be an error. In `scuttle fire`, a refused hook MUST be skipped with a log line, and firing MUST continue. Power-off still clears the keys; running a possibly tampered file as root does not help.
- scuttle MUST NOT log the values of a hook's `env` or the arguments of its `command`, because operators may put secrets in them.

#### Secrets used by hooks

Hooks read their own secrets. scuttle passes only what is in `env` and does not interpret it.

- A hook SHOULD receive the path of a secret file through `env`, not the secret itself.
- A hook MUST NOT pass a secret on its command line, where other processes can see it, and MUST NOT print it.

### 4.6 systemd integration

| Unit | Kind | Role |
|---|---|---|
| `scuttle-agent.service` | long-running, `Restart=on-failure` | Detector. Exits 0 after launching `scuttle fire`, so it is not restarted |
| `scuttle-fire.service` | transient, created with `systemd-run` | Executor. Started with `DefaultDependencies=no` |

- The agent unit MUST have `ConditionPathExists=` on the default configuration path, so that installing the package before writing a configuration does not start a restart loop.
- `scuttle-fire` MUST be a separate unit, so that stopping or restarting the agent does not affect a fire in progress.
- `scuttle-fire` MUST be started with `DefaultDependencies=no`. By default a unit gets `Conflicts=shutdown.target` and is stopped when a shutdown transaction starts. The primary power-off path does not go through systemd, but the SysRq `o` fallback starts an orderly shutdown (§7.2); without this property the executor would be killed before it reaches the later fallbacks.
- The units MUST NOT use sandboxing that changes the mount namespace or restricts file system access (`ProtectSystem`, `ProtectHome`, `PrivateTmp`, `PrivateDevices`, and similar). Hooks unmount file systems, read secret files, and close devices in the host's namespace. This also applies to the agent unit, because when `systemd-run` fails, the agent replaces itself with `scuttle fire` (`exec`) and the hooks then run inside the agent's unit.
- If `systemd-run` fails, the agent MUST `exec` `scuttle fire` in place of itself instead of starting it in the background, because systemd kills a background child together with the agent's control group when the agent exits.

---

## 5. Sequences

### 5.1 Firing

```mermaid
sequenceDiagram
    autonumber
    participant P as Trigger
    participant CF as Cloudflare
    participant A as agent (each host)
    participant F as fire (each host)
    participant H as hooks

    P->>CF: PATCH TXT = KILL:<now>
    CF-->>P: 200 OK

    loop every poll_interval_sec (each host independently)
        A->>CF: GET TXT (API, then DoH)
        CF-->>A: KILL:<ts>
    end

    Note over A: ts ≥ boot_ts → fire
    A->>F: systemd-run scuttle fire
    A-->>A: exit 0

    F->>H: hook 1 fire (timeout)
    F->>H: hook 2 fire (timeout)
    Note over F: total budget bounds the hooks phase
    F->>F: power-off: sync, SysRq s/u → systemctl poweroff -ff → fallbacks
```

### 5.2 Agent states

```mermaid
stateDiagram-v2
    [*] --> Idle: start / record boot_ts
    Idle --> Reading: tick
    Reading --> Idle: unavailable (fail-open, log only)
    Reading --> Idle: not KILL
    Reading --> Idle: KILL with ts < boot_ts (stale, log only)
    Reading --> Idle: KILL with dry_run (log only, keep polling)
    Reading --> Firing: KILL with ts ≥ boot_ts
    Firing --> [*]: launch scuttle fire → exit 0
```

---

## 6. Reading the flag

### 6.1 Paths

| Order | Path | Freshness | Authenticity | Notes |
|---|---|---|---|---|
| 1 | Cloudflare API `GET /zones/{zone_id}/dns_records/{record_id}` | immediate | TLS and read token | Used when a read token is configured and available |
| 2 | DoH JSON API (`application/dns-json`), Cloudflare's resolver by default | delayed by up to the record TTL | TLS; the resolver validates DNSSEC (`AD` flag) | Fallback, or the only path when no token is configured |

- The agent MUST use the first path that returns an answer.
- With `require_dnssec` (the default), the agent MUST reject a DoH answer whose `AD` flag is not `true`. The zone SHOULD have DNSSEC enabled.
- A DoH answer with a non-zero `Status` (for example NXDOMAIN) or without a TXT answer MUST count as a failed read, not as `OK`.
- The agent MUST NOT query authoritative name servers directly. Their answers are fresh but unauthenticated plain DNS, so an on-path attacker could inject a false `KILL`.
- The value MUST be normalized by trimming whitespace and removing one pair of surrounding double quotes, because both the API and DoH return TXT data quoted.

#### Read token

- The token MAY be written in the configuration (`read_token`) or read from a file (`read_token_file`). Giving both MUST be a configuration error.
- When `read_token_file` is used, the agent MUST read the file on every poll, so that a rotated token or a file created after the agent started (for example by a secrets service at boot) takes effect without a restart. A missing or unreadable file MUST disable only the API path for that poll; the agent MUST NOT exit.
- When neither is given, the agent MUST use DoH only. `scuttle check` MUST warn that detection is then delayed by up to the record TTL.
- The token MUST NOT appear in logs or in any process's command line.

### 6.2 Stale KILL

DoH caching can return an old `KILL` shortly after the operator clears the flag and restarts a host. A host restarted while the flag is still `KILL` would also fall again. Hence:

> **A host fires only when the `KILL` time is at or after the host's boot time (`btime`).**

| Situation | Decision |
|---|---|
| `KILL` written while the host runs | `ts ≥ boot_ts` → fire |
| Flag cleared and host restarted, DoH returns the old `KILL` | `ts < boot_ts` → ignore |
| Host restarted without clearing the flag | `ts < boot_ts` → ignore (the next trigger has a new time and fires) |
| Host that missed the trigger notices it later | `ts ≥ boot_ts` → fire |

- Host clocks MUST be synchronized (NTP). `scuttle check` MUST warn when the clock is not synchronized.
- The time MUST be parsed as ISO 8601. A time without a UTC offset MUST be interpreted in the host's local time zone. A time that cannot be parsed MUST be treated as stale (fail-open), with a log line.
- Triggers a few seconds before boot are not considered; the person who powers a host on knows the situation.

---

## 7. Firing in detail

### 7.1 Hooks phase

- Hooks run in the listed order, each bounded by `min(timeout_sec, remaining total_timeout_sec)` (§4.5).
- The phase as a whole is bounded by `total_timeout_sec`, after which power-off starts.
- A hook SHOULD put its own time limits on sub-steps that can hang (for example, a call to a container runtime that is not responding), so that one sub-step does not use up the hook's whole limit.

### 7.2 Power-off phase

```
sync
SysRq s                                  emergency sync
SysRq u                                  remount all file systems read-only
systemctl poweroff -ff                   primary: reboot(2) without going through PID 1
--- each step below runs only if the host is still up a few seconds later ---
reboot(RB_POWER_OFF) from the process    for hosts where systemctl is missing or fails
kernel.poweroff_cmd ← /nonexistent
SysRq o                                  kernel-forced power-off (see below)
SysRq b                                  last resort: immediate reboot
```

- Every step MUST be attempted even if earlier steps fail, and a failing step MUST NOT stop the sequence.
- **No graceful shutdown.** In a seizure, seconds matter. A normal `systemctl poweroff` waits up to 90 seconds for units that fail to stop. Services on the hosts are expected to be crash-safe (write-ahead logs, fsync).
- **`systemctl poweroff -ff`** calls `reboot(2)` directly without asking PID 1, so the kernel powers off at once. The preceding SysRq `s` and `u` keep the next boot's file system check short.
- **`reboot(RB_POWER_OFF)`** is the same system call made from scuttle's own process. It covers hosts where the `systemctl` binary is missing or broken.
- **SysRq `o` and `kernel.poweroff_cmd`.** `o` asks the kernel for an orderly power-off: it first executes `kernel.poweroff_cmd`, which on systemd hosts starts a graceful shutdown. Only if executing that command fails does the kernel itself sync and power off. Writing a nonexistent path first turns `o` into a power-off that does not depend on user space.
- **SysRq `b`** calls `emergency_restart()`, the most unconditional operation available. It reboots instead of powering off, so RAM stays powered, but a host whose storage is encrypted stops at the passphrase prompt. It is better than staying up.
- The SysRq steps write to `/proc/sysrq-trigger` as root. `kernel.sysrq` restricts only SysRq from the keyboard, so hardening that sets it to `0` does not affect them, and scuttle MUST NOT require any particular value. They need a kernel with SysRq support (`/proc/sysrq-trigger` exists); `scuttle check` MUST warn when it does not. The primary path works without SysRq.
- **Known limit**: on a kernel without a power-off handler (some virtual machines without ACPI power-off), `reboot(RB_POWER_OFF)` halts: the CPU stops, but RAM stays powered. Common x86 servers and cloud instances are not affected.

---

## 8. Configuration

The configuration is a TOML file, by default `/etc/scuttle/config.toml`. TOML is used because it allows comments and its types are explicit.

- The configuration MUST be read only from the file given by `--config` (or the default) and from command-line options. scuttle MUST NOT read configuration from environment variables.
- `scuttle check` and `scuttle agent` MUST reject unknown keys, values of the wrong type, and a missing or unsupported `version`, so that a misspelled key is not silently ignored.
- Relative paths in `read_token_file` and in the first element of a hook's `command` MUST be resolved against the directory that contains the configuration file. This lets the configuration and its hooks be moved together.

### 8.1 Keys

| Key | Type | Default | Meaning |
|---|---|---|---|
| `version` | integer | required | Configuration format version. MUST be `1` |
| `dry_run` | boolean | `false` | Log instead of firing (§4.3, §4.4) |
| `poll_interval_sec` | integer ≥ 1 | `5` | Interval between flag reads |
| `http_timeout_sec` | integer ≥ 1 | `3` | Timeout of each HTTP request. One poll takes at most twice this |
| `[flag]` `record_name` | string | required | FQDN of the TXT record, used for DoH |
| `[flag.cloudflare]` `zone_id`, `record_id` | string | required when the table is present | The record for the API path |
| `[flag.cloudflare]` `read_token` / `read_token_file` | string | none | Read token, inline or as a file path (at most one) |
| `[flag.doh]` `url` | string | `https://cloudflare-dns.com/dns-query` | DoH JSON endpoint |
| `[flag.doh]` `require_dnssec` | boolean | `true` | Accept only answers with `AD: true` |
| `[hooks]` `total_timeout_sec` | integer ≥ 1 | `10` | Upper bound of the whole hooks phase |
| `[[hooks.run]]` `name` | string | required | Unique; letters, digits, `_`, `.`, `-` |
| `[[hooks.run]]` `command` | array of strings | required | Executable and its arguments. `fire` or `check` is appended |
| `[[hooks.run]]` `timeout_sec` | integer ≥ 1 | `total_timeout_sec` | Upper bound for this hook |
| `[[hooks.run]]` `env` | table of strings | `{}` | Environment for this hook only. Names MUST NOT start with `SCUTTLE_` |

### 8.2 Protection of the configuration

The configuration decides which executables run as root and may contain secrets.

- The configuration file and the directories on its path MUST pass the same ownership and write checks as hook files (§4.5). If they do not, `scuttle check` MUST fail, the agent MUST log a warning, and `scuttle fire` MUST run no hooks.
- The configuration file MUST NOT be readable by users other than root (or the user running scuttle). If it is, `scuttle check` MUST fail and the agent MUST log a warning. This holds whether or not it contains secrets, because `read_token` and hook `env` values can.
- When the configuration is kept in version control, secrets SHOULD be referenced by path (`read_token_file`, file paths in hook `env`), and the record name SHOULD be treated as confidential (§4.1).

---

## 9. Command-line interface

| Command | Purpose |
|---|---|
| `scuttle agent [--dry-run]` | Watch the flag (the service's main process) |
| `scuttle fire [--dry-run] [--no-poweroff]` | Fire now. Started by the agent; operators use it to test |
| `scuttle check` | Verify the configuration and the host; exits non-zero on any error |
| `scuttle status` | Read the flag once and print the decision |

All commands accept `--config PATH`.

- `scuttle status` MUST NOT fire, whatever the flag says. It is a read-only diagnostic.
- `scuttle check` MUST verify: the configuration (§8), its protection (§8.2), each hook's trust (§4.5) and `check` result, a live read through each configured path, the read token's availability, clock synchronization, SysRq support (`/proc/sysrq-trigger`), the presence of `systemd-run` and `systemctl`, and whether it runs as root. It MUST NOT change anything.

---

## 10. Security considerations

| Aspect | Assessment |
|---|---|
| Edit token leaked (for example, a lost phone) | Anyone can power every host off: a denial of service, not a disclosure. Cloudflare scopes tokens per zone, not per record, so the token can also change other records in the zone. A dedicated zone removes that exposure. Mitigations: confirmation on the trigger, rotation, client IP restrictions for test tokens |
| Read token leaked (for example, a seized host) | The token can read **every record in the zone through the API**, including the flag's record name and the origin addresses behind proxied records, which public DNS does not reveal. A zone that holds only the flag (or no proxied records) limits this to reading the flag |
| False `KILL` injected | Both read paths authenticate Cloudflare with TLS, and DoH answers are DNSSEC-validated, so an attacker needs the Cloudflare account or an edit token. No additional signature is used |
| Record name exposed | Anyone can then read the flag value, which contains no secret |
| Attack surface on hosts | No listening ports; outbound HTTPS only |
| Code run as root | Only hooks listed in a protected configuration, from protected paths (§4.5, §8.2). Configuration is never executed as code |
| Secrets in hooks | Hooks get a minimal environment, so scuttle's own secrets do not reach them, and scuttle does not log `env` values or hook arguments |
| Flag availability | Depends on Cloudflare DNS and API, which are far more available than a self-hosted server. DoH covers API outages |
| RAM after power-off | Cold-boot attacks are out of scope |
| Unencrypted swap | Key material can reach swap. Swap MUST be disabled or encrypted on participating hosts; this is outside scuttle |

---

## 11. Packaging and layout

scuttle is written in Python, using only the standard library, and is distributed as a Debian package. Python 3.11 or later is required for `tomllib`.

| Path | Content |
|---|---|
| `/usr/bin/scuttle` | Entry point. Runs Python in isolated mode (`-I`) so that environment variables and the working directory cannot inject modules |
| `/usr/lib/scuttle/scuttle/` | The Python package |
| `/usr/lib/systemd/system/scuttle-agent.service` | Agent unit |
| `/etc/scuttle/config.toml` | Configuration, written by the operator (not shipped) |
| `/etc/scuttle/hooks/` | Conventional location for hook files. Nothing in it runs unless listed in the configuration |
| `/usr/share/doc/scuttle/` | README, this document, and an annotated example configuration |

- The package MUST NOT ship `/etc/scuttle/config.toml`, so that an upgrade never changes a host's configuration.
- The package MUST NOT write Python bytecode caches into its installation directory at run time, so that removing the package leaves no files behind.
- Installing or upgrading the package MUST enable the agent unit and (re)start it. Without a configuration, the unit's condition keeps it from starting.
- Releases SHOULD be published with checksums and build provenance attestations.
- Development builds MAY be published as a single prerelease that each build replaces. Their version MUST sort after the last release and before the next one (`<last release>+dev<commit time>.g<commit>`), so that a host can move between releases and development builds with normal upgrades. Packages SHOULD NOT be served from an APT repository that hosts update automatically: a defective release would then reach every host at once, and a broken kill switch, or a false trigger, on all hosts is the failure that matters most.
- The package depends on `python3 (>= 3.11)`, `systemd`, and `ca-certificates`. Hooks bring their own dependencies.

### Source tree

```
src/scuttle/          the Python package
packaging/            Debian packaging: entry point, unit, maintainer scripts, build script
examples/config.toml  annotated example configuration
tests/unit/           unit tests (standard library unittest)
tests/e2e.sh          end-to-end tests in a disposable virtual machine
```

---

## 12. Testing

| Level | Covers |
|---|---|
| Unit tests | Configuration validation, flag parsing and decisions, the stale-KILL rule, DoH answer checks, token handling, hook execution (environment, time limits, process group termination, trust checks), and that `scuttle fire` reaches power-off on every error path (with power-off replaced by a test double) |
| End-to-end tests in a VM | Installing the package, `scuttle check`, hooks with `--no-poweroff`, the DoH fallback and fail-open, and a live trigger through a dedicated test record: real power-off, reboot, and the stale `KILL` being ignored afterwards |
| On participating hosts | Dry run with a live trigger, then `scuttle fire --no-poweroff` per host, then a planned full power-off. See the README |

- End-to-end tests MUST use a test record separate from the production record, so that a test trigger cannot power off production hosts.
- The formats of `KILL` times produced by the trigger in use SHOULD be covered by unit tests, because the parser is strict ISO 8601.

---

## 13. Non-goals and possible extensions

### Non-goals

- **Dead man's switch** (firing when the flag cannot be read for some time). It contradicts fail-open and would power everything off on a network or power outage. If needed, it belongs in a separately designed switch.
- Push notifications to hosts, a coordinator server, or an mTLS endpoint.
- Running inside a container. Unmounting host file systems and powering off the host require the host's namespaces and privileges, so a container would add a dependency on the container runtime without isolating anything.

### Possible extensions

- **Additional flag sources** (another DNS provider, object storage), read in parallel; any `KILL` fires. The `[flag]` table can grow an array of sources for this.
- **Acknowledgement**: send a notification just before power-off, so that the operator can see which hosts went down.
- **Authoritative name servers as a third read path**, if freshness matters more than the risk of a false `KILL` (a denial of service).
