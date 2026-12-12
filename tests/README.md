# tests

| Suite | Runs on | Command |
|---|---|---|
| Unit tests | anywhere with Python 3.11+ | `python3 -m unittest discover -s tests/unit` |
| End-to-end tests | a disposable Lima VM (powered off for real) | `./tests/e2e.sh all` |

To check a production host, follow [README §6](../README.md#6-testing-on-your-hosts) instead.

---

## Unit tests

Standard library only. They cover configuration validation, flag parsing and decisions, the stale-KILL rule, DoH checks, token handling, hook execution (environment, time limits, process groups, trust checks), and that `scuttle fire` reaches power-off on every error path. Power-off itself is replaced by a test double.

CI runs them on Python 3.11 and 3.13 and builds and installs the package (`.github/workflows/ci.yml`).

---

## End-to-end tests

### What they cover

| Covered | Not covered |
|---|---|
| Building and installing the package, `scuttle check`, `scuttle status` | Site-specific hooks (they are tested where they are maintained) |
| Hooks for real with `--no-poweroff`: order, output, time limits, killing child processes, the minimal environment, refusing an untrusted hook | Production records and tokens |
| A missing configuration still reaching power-off | |
| The DoH fallback, fail-open, and a missing token file | |
| A live trigger through a test record: real power-off, reboot, and the stale `KILL` being ignored afterwards | |

The test hooks are in `tests/e2e-hooks/`: `record` logs each call to a file that survives power-off, and `hang` hangs in `fire`.

### Preparation

1. Install Lima and jq: `brew install lima jq`
2. Create a **test** TXT record in the zone, under a different name from the production record (Content `OK`, TTL 1 min, DNS only; see README §2). Using the production record would power off every production host when the test writes `KILL`.
3. Create a test edit token (Zone / DNS / Edit, this zone only, **client IP restricted** to the development machine, **short TTL**). Cloudflare cannot restrict a token to one record, so this token could also change the production record. It stays on the development machine; the VM only gets the read token.
4. `cp tests/.env.example tests/.env` and fill it in. `tests/.env` is ignored by git. To use a file elsewhere, set `SCUTTLE_E2E_ENV=/path/to/env`.

### Running

```bash
./tests/e2e.sh all
```

It ends with `passed=N failed=0` and exits non-zero on any failure. `all` runs these stages in order:

| Stage | What it does |
|---|---|
| `vm` | Create and start an Ubuntu 24.04 VM (only start it if it exists) |
| `deploy` | Build the package inside the VM, install it, install the test hooks and configuration, run `scuttle check`, start the agent, and read the flag with `scuttle status` |
| `stage-a` | `scuttle fire --dry-run --no-poweroff` and `scuttle fire --no-poweroff`, a missing configuration, and an untrusted hook |
| `stage-c` | Block `api.cloudflare.com` in `/etc/hosts` (DoH), then also the DoH resolver (fail-open), then remove the token file (DoH, picked up without a restart) |
| `stage-b` | With the agent running, `flag.sh kill` → the VM powers off → restart → check the previous boot's journal and the hook log → `decision=stale` → `flag.sh ok` |

Stages can also run on their own:

```bash
./tests/e2e.sh stage-a
./tests/e2e.sh deploy 1     # reinstall with dry_run = true
./tests/e2e.sh destroy      # delete the VM
```

### Manual control of the test record

```bash
./tests/flag.sh show        # current value (read token)
./tests/flag.sh kill        # write "KILL:<now>"
./tests/flag.sh ok          # write "OK"
```

### Notes

- If a run stops halfway, check `./tests/flag.sh show` and set the record back with `./tests/flag.sh ok` if it still says `KILL`.
- Lima (vz) keeps reporting a guest that powered itself off as `Running`. `e2e.sh` detects the power-off in the host agent's log (`~/.lima/<VM>/ha.stderr.log`) and runs `limactl stop -f` before starting the VM again.
- The VM name can be changed with `SCUTTLE_TEST_VM` in `tests/.env` (default `scuttle-test`).
