"""Running hooks (DESIGN.md §4.5, §7.1)."""

from __future__ import annotations

import os
import pwd
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Callable

from . import secure
from .config import HookConfig, HooksConfig
from .log import log as default_log

BASE_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

# How long to wait for output and for the killed process to be reaped. A hook
# may leave a detached child that keeps the output pipe open; firing must not
# wait for it.
DRAIN_SEC = 1.0


@dataclass(frozen=True)
class HookResult:
    name: str
    status: str  # "ok", "failed", "timeout", "skipped" or "error"
    returncode: int | None = None
    detail: str = ""


def _home() -> str:
    try:
        return pwd.getpwuid(os.geteuid()).pw_dir
    except KeyError:
        return "/"


def hook_env(hook: HookConfig) -> dict[str, str]:
    """A minimal environment: scuttle's own environment (which may hold
    secrets) is never passed on."""
    env = {"PATH": BASE_PATH, "HOME": _home()}
    env.update(hook.env)
    env["SCUTTLE_HOOK_NAME"] = hook.name
    return env


def trust_problems(hook: HookConfig) -> list[str]:
    path = hook.command[0]
    return secure.executable_problems(path) or secure.write_problems(path)


def run_hook(
    hook: HookConfig,
    mode: str,
    timeout: float,
    *,
    log: Callable[[str], None] = default_log,
) -> HookResult:
    """Run one hook with `mode` ("fire" or "check") appended. Never raises."""
    problems = trust_problems(hook)
    if problems:
        log(f"hook {hook.name}: not run: {'; '.join(problems)}")
        return HookResult(hook.name, "skipped", detail="; ".join(problems))

    log(f"hook {hook.name}: {mode} (timeout {timeout:g}s)")
    started = time.monotonic()
    try:
        proc = subprocess.Popen(
            [*hook.command, mode],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd="/",
            env=hook_env(hook),
            start_new_session=True,  # own process group, so that a timeout kills its children too
            close_fds=True,
        )
    except OSError as e:
        log(f"hook {hook.name}: cannot start: {e.strerror or e}")
        return HookResult(hook.name, "error", detail=str(e))

    reader = threading.Thread(target=_relay_output, args=(proc, hook.name, log), daemon=True)
    reader.start()

    try:
        rc = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            proc.wait(timeout=DRAIN_SEC)
        except subprocess.TimeoutExpired:
            pass
        _finish_output(proc, reader)
        log(f"hook {hook.name}: timed out after {timeout:g}s — killed")
        return HookResult(hook.name, "timeout", detail=f"timed out after {timeout:g}s")

    _finish_output(proc, reader)
    elapsed = time.monotonic() - started
    if rc == 0:
        log(f"hook {hook.name}: ok ({elapsed:.1f}s)")
        return HookResult(hook.name, "ok", returncode=0)
    log(f"hook {hook.name}: exited with status {rc} ({elapsed:.1f}s)")
    return HookResult(hook.name, "failed", returncode=rc)


def _finish_output(proc: subprocess.Popen, reader: threading.Thread) -> None:
    """Wait briefly for the remaining output, then close the pipe. When a
    detached child still holds the pipe open, the reader stays blocked and the
    pipe is left to it: closing it here would wait on the reader's lock."""
    reader.join(DRAIN_SEC)
    if not reader.is_alive() and proc.stdout is not None:
        try:
            proc.stdout.close()
        except Exception:  # noqa: BLE001
            pass


def _relay_output(proc: subprocess.Popen, name: str, log: Callable[[str], None]) -> None:
    try:
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            log(f"hook {name}: {line}")
    except Exception:  # noqa: BLE001 - output relay must never break firing
        pass


def run_hooks(
    hooks: HooksConfig,
    mode: str,
    *,
    use_total_budget: bool = True,
    log: Callable[[str], None] = default_log,
    clock: Callable[[], float] = time.monotonic,
) -> list[HookResult]:
    """Run the hooks in order. With `use_total_budget`, the whole phase is
    bounded by `total_timeout_sec` and hooks left when it runs out are skipped."""
    results: list[HookResult] = []
    start = clock()
    for hook in hooks.run:
        timeout: float = hook.timeout_sec
        if use_total_budget:
            remaining = hooks.total_timeout_sec - (clock() - start)
            if remaining <= 0:
                log(f"hook {hook.name}: skipped — total hook budget of {hooks.total_timeout_sec}s used up")
                results.append(HookResult(hook.name, "skipped", detail="total budget used up"))
                continue
            timeout = min(timeout, remaining)
        try:
            results.append(run_hook(hook, mode, timeout, log=log))
        except Exception as e:  # noqa: BLE001 - one hook must not stop the others
            log(f"hook {hook.name}: unexpected error: {e!r}")
            results.append(HookResult(hook.name, "error", detail=repr(e)))
    return results
