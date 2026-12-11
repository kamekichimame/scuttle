"""`scuttle check`: verify the configuration and the host without changing
anything (DESIGN.md §9)."""

from __future__ import annotations

import os
import shutil
import subprocess
from typing import Callable

from . import config, flag, hooks, secure

SYSRQ_PATH = "/proc/sys/kernel/sysrq"
SYSRQ_NEEDED = 16 | 32 | 128  # sync, remount read-only, power-off/reboot


class Report:
    def __init__(self, out: Callable[[str], None] = print):
        self.out = out
        self.errors = 0
        self.warnings = 0

    def ok(self, message: str) -> None:
        self.out(f"ok    {message}")

    def warn(self, message: str) -> None:
        self.warnings += 1
        self.out(f"WARN  {message}")

    def error(self, message: str) -> None:
        self.errors += 1
        self.out(f"FAIL  {message}")


def run(
    config_path: str,
    *,
    out: Callable[[str], None] = print,
    http_get: flag.HttpGet = flag.http_get_json,
    host_checks: bool = True,
) -> int:
    r = Report(out)
    path = os.path.abspath(config_path)

    try:
        cfg = config.load(path)
    except config.ConfigError as e:
        for message in e.errors:
            r.error(f"config: {message}")
        cfg = None
    else:
        r.ok(f"config: {path} is valid")

    if os.path.exists(path):
        problems = secure.write_problems(path) + secure.read_problems(path)
        if problems:
            for p in problems:
                r.error(f"config protection: {p}")
        else:
            r.ok("config protection: owned by root, not writable or readable by others")

    if cfg is not None:
        _check_flag(cfg, r, http_get)
        _check_hooks(cfg, r)
    if host_checks:
        _check_host(r)

    out(f"{r.errors} error(s), {r.warnings} warning(s)")
    return 1 if r.errors else 0


def _check_flag(cfg: config.Config, r: Report, http_get: flag.HttpGet) -> None:
    cf = cfg.flag.cloudflare
    if cf is None or not cf.has_token:
        r.warn("flag: no read token configured — DoH only; detection may lag by up to the record TTL")
    else:
        token, reason = flag.read_token(cf)
        if token is None:
            r.warn(f"flag: {reason} — the agent uses DoH until the token is available")
        else:
            try:
                value = flag.normalize(flag.read_via_api(cf, token, cfg.http_timeout_sec, http_get))
                r.ok(f"flag: api read {value!r}")
            except flag.FlagReadError as e:
                r.error(f"flag: api read failed: {e}")

    try:
        value = flag.normalize(flag.read_via_doh(cfg, http_get))
        r.ok(f"flag: doh read {value!r}")
    except flag.FlagReadError as e:
        message = f"flag: doh read failed: {e}"
        if "AD=false" in str(e):
            message += " (enable DNSSEC on the zone, or set flag.doh.require_dnssec = false)"
        # Without the API path, DoH is the only way to see the flag.
        (r.error if not cfg.flag.api_enabled else r.warn)(message)


def _check_hooks(cfg: config.Config, r: Report) -> None:
    if not cfg.hooks.run:
        r.ok("hooks: none configured (firing only powers off)")
        return
    budget = sum(h.timeout_sec for h in cfg.hooks.run)
    if budget > cfg.hooks.total_timeout_sec:
        r.warn(f"hooks: timeouts add up to {budget}s, more than total_timeout_sec={cfg.hooks.total_timeout_sec}s;"
               " later hooks may be cut short or skipped when firing")
    lines: list[str] = []
    for hook in cfg.hooks.run:
        problems = hooks.trust_problems(hook)
        if problems:
            for p in problems:
                r.error(f"hook {hook.name}: {p}")
            continue
        lines.clear()
        result = hooks.run_hook(hook, "check", hook.timeout_sec, log=lines.append)
        for line in lines:
            r.out(f"      {line}")
        if result.status == "ok":
            r.ok(f"hook {hook.name}: check passed")
        else:
            r.error(f"hook {hook.name}: check {result.status}"
                    + (f" (status {result.returncode})" if result.returncode is not None else ""))


def _check_host(r: Report) -> None:
    if os.geteuid() != 0:
        r.warn("host: not running as root — run 'sudo scuttle check' for an accurate result")

    try:
        flag.boot_time()
        r.ok("host: boot time readable")
    except (OSError, ValueError) as e:
        r.error(f"host: cannot read boot time: {e}")

    for cmd in ("systemd-run", "systemctl"):
        if shutil.which(cmd):
            r.ok(f"host: {cmd} found")
        else:
            r.warn(f"host: {cmd} not found — firing falls back to running in the agent / other power-off paths")

    try:
        synced = subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
                                capture_output=True, text=True, timeout=5, check=False).stdout.strip()
    except Exception:  # noqa: BLE001
        synced = ""
    if synced == "yes":
        r.ok("host: clock synchronized (NTP)")
    else:
        r.warn("host: clock not known to be synchronized — the stale-KILL rule compares trigger and boot times")

    try:
        with open(SYSRQ_PATH) as f:
            value = int(f.read().strip())
    except (OSError, ValueError):
        r.warn(f"host: cannot read {SYSRQ_PATH}")
    else:
        if value == 1 or value & SYSRQ_NEEDED == SYSRQ_NEEDED:
            r.ok(f"host: kernel.sysrq={value} allows sync, remount read-only and power-off")
        else:
            r.warn(f"host: kernel.sysrq={value} does not allow sync/remount-ro/power-off "
                   "(need 1 or bits 16+32+128, e.g. 176); the primary power-off path still works")
