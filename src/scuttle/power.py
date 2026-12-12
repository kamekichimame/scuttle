"""The power-off phase (DESIGN.md §7.2).

Every step is attempted even when an earlier one fails. Nothing here may raise.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import time
from typing import Callable

from .log import log as default_log

SYSRQ_TRIGGER = "/proc/sysrq-trigger"
POWEROFF_CMD = "/proc/sys/kernel/poweroff_cmd"
LINUX_REBOOT_CMD_POWER_OFF = 0x4321FEDC


def _write(path: str, value: str) -> bool:
    try:
        with open(path, "w") as f:
            f.write(value)
        return True
    except OSError:
        return False


def _sysrq(key: str, log: Callable[[str], None]) -> None:
    # kernel.sysrq does not apply here: it restricts only the keyboard. The write
    # fails only on a kernel without SysRq support or without root; the next step
    # follows anyway.
    if not _write(SYSRQ_TRIGGER, key):
        log(f"sysrq '{key}' not accepted (no SysRq support, or not root)")


def _reboot_syscall(log: Callable[[str], None]) -> None:
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.reboot(ctypes.c_int(LINUX_REBOOT_CMD_POWER_OFF)) != 0:
            log(f"reboot(RB_POWER_OFF) failed: {os.strerror(ctypes.get_errno())}")
    except Exception as e:  # noqa: BLE001
        log(f"reboot(RB_POWER_OFF) unavailable: {e!r}")


def power_off(log: Callable[[str], None] = default_log, sleep: Callable[[float], None] = time.sleep) -> None:
    log("power-off: syncing and powering off")
    try:
        os.sync()
    except Exception:  # noqa: BLE001
        pass
    _sysrq("s", log)  # emergency sync: write out dirty pages so the next fsck is short
    sleep(1)
    _sysrq("u", log)  # remount all file systems read-only: no further writes
    sleep(1)

    # Primary path: reboot(2) without going through PID 1. Units are not stopped
    # and processes are not waited for. A normal poweroff can wait 90 seconds for
    # units that fail to stop.
    try:
        subprocess.run(
            ["systemctl", "poweroff", "-ff"],
            stdin=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except Exception as e:  # noqa: BLE001
        log(f"'systemctl poweroff -ff' failed: {e!r}")
    sleep(3)

    # The same system call from this process, for hosts where systemctl is
    # missing or broken.
    log("still running after 'systemctl poweroff -ff' — calling reboot(RB_POWER_OFF)")
    _reboot_syscall(log)
    sleep(3)

    # SysRq 'o' first runs kernel.poweroff_cmd, which on systemd hosts starts a
    # graceful shutdown. Only when that command cannot be executed does the
    # kernel sync and power off by itself, so point it at a nonexistent path.
    log("still running — falling back to sysrq o (kernel-forced power-off)")
    if not _write(POWEROFF_CMD, "/nonexistent"):
        log("could not override kernel.poweroff_cmd — sysrq o will start an orderly (slow) shutdown")
    _sysrq("o", log)
    sleep(5)

    # Last resort: emergency_restart(). A reboot rather than a power-off, so RAM
    # stays powered, but encrypted storage then waits for its passphrase.
    log("still running — last resort: sysrq b (emergency reboot)")
    _sysrq("b", log)
