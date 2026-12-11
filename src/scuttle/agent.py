"""`scuttle agent`: watch the flag and launch `scuttle fire` (DESIGN.md §4.3)."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from typing import Callable

from . import flag, secure
from .config import Config
from .log import log as default_log

FIRE_UNIT = "scuttle-fire"
MAIN_PY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "__main__.py")


def fire_command(config_path: str) -> list[str]:
    """The command that runs `scuttle fire` with this interpreter, in isolated
    mode so that the environment cannot inject modules."""
    return [sys.executable, "-I", MAIN_PY, "fire", "--config", config_path]


def launch_fire(config_path: str, log: Callable[[str], None] = default_log) -> None:
    """Start `scuttle fire` as its own transient unit. Does not return when it
    has to fall back to exec."""
    cmd = fire_command(config_path)
    log(f"FIRE: launching scuttle fire as transient unit {FIRE_UNIT}")
    # A previous fire that failed leaves the unit name taken until it is reset.
    try:
        subprocess.run(["systemctl", "reset-failed", f"{FIRE_UNIT}.service"],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=5, check=False)
    except Exception:  # noqa: BLE001
        pass
    # A separate unit so that the agent stopping or restarting does not affect
    # the fire. DefaultDependencies=no keeps it out of a shutdown transaction
    # that the sysrq o fallback may start (DESIGN.md §4.6).
    try:
        result = subprocess.run(
            ["systemd-run", "--quiet", "--collect", f"--unit={FIRE_UNIT}",
             "--property=DefaultDependencies=no", "--", *cmd],
            stdin=subprocess.DEVNULL, timeout=10, check=False,
        )
        if result.returncode == 0:
            return
        log(f"systemd-run exited with status {result.returncode}")
    except Exception as e:  # noqa: BLE001
        log(f"systemd-run failed: {e!r}")
    # Replace the agent with fire. Starting it in the background and exiting
    # would let systemd kill it together with the agent's control group.
    log("exec'ing scuttle fire in place of the agent")
    os.execv(cmd[0], cmd)


def warn_about_host(cfg: Config, log: Callable[[str], None]) -> None:
    problems = secure.write_problems(cfg.path) + secure.read_problems(cfg.path)
    if problems:
        log(f"warning: configuration is not protected: {'; '.join(problems)} (see 'scuttle check')")
    if os.geteuid() != 0:
        log("warning: not running as root — firing would not be able to power off")
    if not cfg.flag.api_enabled:
        log("warning: no read token configured — using DoH only; detection may lag by up to the record TTL")


def run(
    cfg: Config,
    *,
    dry_run: bool,
    log: Callable[[str], None] = default_log,
    http_get: flag.HttpGet = flag.http_get_json,
    sleep: Callable[[float], None] = time.sleep,
    launch: Callable[[str, Callable[[str], None]], None] = launch_fire,
    boot_time: Callable[[], int] = flag.boot_time,
    max_polls: int | None = None,
) -> int:
    def on_signal(signum, frame):  # noqa: ANN001, ARG001
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    try:
        boot_ts = boot_time()
    except (OSError, ValueError) as e:
        log(f"cannot read boot time: {e}")
        return 1

    warn_about_host(cfg, log)
    log(f"started: record={cfg.flag.record_name} boot_ts={boot_ts} interval={cfg.poll_interval_sec}s "
        f"api={'on' if cfg.flag.api_enabled else 'off'} dry_run={int(dry_run)}")

    last_state = None
    polls = 0
    while max_polls is None or polls < max_polls:
        polls += 1
        reading = flag.read_flag(cfg, http_get)
        if reading.source is None:
            decision, state = "unavailable", "unavailable"
        else:
            decision, note = flag.decide(reading.value or "", boot_ts)
            state = f"src={reading.source} decision={decision} value={reading.value}"
            if note:
                state += f" ({note})"
            if reading.errors:
                # Why the API path was not used, e.g. a missing token file.
                state += f" [{' / '.join(reading.errors)}]"

        # Log only state changes, so a steady state does not fill the journal.
        if state != last_state:
            if decision == "unavailable":
                log(f"flag unavailable, fail-open (doing nothing): {' / '.join(reading.errors)}")
            elif decision == "fire" and dry_run:
                log(f"[dry-run] would fire now ({state}); continuing to monitor")
            else:
                log(state)
            last_state = state

        if decision == "fire" and not dry_run:
            launch(cfg.path, log)
            return 0

        sleep(cfg.poll_interval_sec)
    return 0
