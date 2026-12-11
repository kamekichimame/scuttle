"""`scuttle fire`: run the hooks, then power off (DESIGN.md §4.4, §7).

Power-off must be reached on every path, so everything before it runs inside
try/finally and configuration problems only disable the hooks.
"""

from __future__ import annotations

import os
from typing import Callable

from .log import log as default_log


def run(
    config_path: str,
    *,
    dry_run: bool = False,
    no_poweroff: bool = False,
    log: Callable[[str], None] = default_log,
    power_off: Callable[[Callable[[str], None]], None] | None = None,
) -> int:
    try:
        dry_run = _hooks_phase(config_path, dry_run, no_poweroff, log)
    except BaseException as e:  # noqa: BLE001 - includes KeyboardInterrupt: power-off still follows
        log(f"fire: unexpected error before power-off: {e!r} — proceeding to power-off")
    finally:
        if dry_run:
            log("[dry-run] power-off skipped: would sync, sysrq s/u, then 'systemctl poweroff -ff' "
                "(fallbacks: reboot(RB_POWER_OFF), sysrq o, sysrq b)")
        elif no_poweroff:
            log("power-off skipped (--no-poweroff)")
        else:
            if power_off is None:
                from .power import power_off as power_off_impl
                power_off = power_off_impl
            power_off(log)
    return 0


def _hooks_phase(config_path: str, dry_run: bool, no_poweroff: bool, log: Callable[[str], None]) -> bool:
    """Run the hooks. Returns the effective dry_run (the flag or the
    configuration's `dry_run = true`)."""
    # Imported here so that a problem in these modules is caught by run().
    from . import config, hooks, secure

    path = os.path.abspath(config_path)
    hooks_cfg = None
    try:
        data = config.read_toml(path)
    except Exception as e:  # noqa: BLE001 - unreadable or malformed: no hooks, still power off
        log(f"fire: cannot use {path} ({e}) — no hooks will run")
    else:
        cfg_dry_run, hooks_cfg, errors = config.parse_fire_settings(data, path)
        dry_run = dry_run or cfg_dry_run
        if errors:
            log(f"fire: invalid hooks configuration ({'; '.join(errors)}) — no hooks will run")
        problems = secure.write_problems(path)
        if problems and hooks_cfg is not None:
            log(f"fire: {path} is not protected ({'; '.join(problems)}) — no hooks will run")
            hooks_cfg = None

    count = len(hooks_cfg.run) if hooks_cfg else 0
    total = hooks_cfg.total_timeout_sec if hooks_cfg else 0
    log(f"fire: config={path} dry_run={int(dry_run)} no_poweroff={int(no_poweroff)} "
        f"hooks={count} total_timeout={total}s")

    if hooks_cfg and hooks_cfg.run:
        # A dry run calls `check`, which hooks must keep non-destructive.
        hooks.run_hooks(hooks_cfg, "check" if dry_run else "fire", log=log)
        log("fire: hooks phase completed")
    return dry_run
