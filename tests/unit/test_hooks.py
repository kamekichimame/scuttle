import os
import time
import unittest

import support
from support import Logs

from scuttle import hooks
from scuttle.config import HookConfig, HooksConfig


def wait_until_gone(pid: int, seconds: float = 3.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


class RunHookTest(support.TempDirTestCase):
    def hook(self, body: str, *, name: str = "h", args: tuple[str, ...] = (), timeout: int = 5,
             env: dict[str, str] | None = None) -> HookConfig:
        path = self.script(f"hooks/{name}", body)
        return HookConfig(name=name, command=(path, *args), timeout_sec=timeout, env=env or {})

    def test_mode_is_appended_and_output_is_logged(self):
        hook = self.hook('echo "args: $*"\necho "to stderr" >&2\n', args=("--x", "y"))
        logs = Logs()
        result = hooks.run_hook(hook, "fire", 5, log=logs)
        self.assertEqual(result.status, "ok")
        self.assertIn("hook h: args: --x y fire", logs.lines)
        self.assertIn("hook h: to stderr", logs.lines)

    def test_environment_is_minimal(self):
        os.environ["SCUTTLE_TEST_PARENT_SECRET"] = "must-not-leak"
        self.addCleanup(os.environ.pop, "SCUTTLE_TEST_PARENT_SECRET", None)
        hook = self.hook("env\n", env={"VAULT_TOKEN_FILE": "/run/secrets/x"})
        logs = Logs()
        hooks.run_hook(hook, "check", 5, log=logs)
        env = {line.split(": ", 1)[1].split("=", 1)[0] for line in logs.lines if "=" in line}
        self.assertNotIn("SCUTTLE_TEST_PARENT_SECRET", env)
        self.assertIn("hook h: VAULT_TOKEN_FILE=/run/secrets/x", logs.lines)
        self.assertIn("hook h: SCUTTLE_HOOK_NAME=h", logs.lines)
        self.assertIn(f"hook h: PATH={hooks.BASE_PATH}", logs.lines)
        self.assertNotIn("must-not-leak", logs.text())

    def test_env_may_override_path(self):
        hook = self.hook('echo "PATH=$PATH"\n', env={"PATH": "/opt/x/bin:/usr/bin:/bin"})
        logs = Logs()
        hooks.run_hook(hook, "fire", 5, log=logs)
        self.assertIn("hook h: PATH=/opt/x/bin:/usr/bin:/bin", logs.lines)

    def test_stdin_is_closed_and_cwd_is_root(self):
        hook = self.hook('read line && echo "got input" || echo "eof"\npwd\n')
        logs = Logs()
        hooks.run_hook(hook, "fire", 5, log=logs)
        self.assertIn("hook h: eof", logs.lines)
        self.assertIn("hook h: /", logs.lines)

    def test_env_values_and_arguments_are_not_logged_by_scuttle(self):
        hook = self.hook("exit 0\n", args=("--token=secret-arg",), env={"TOKEN": "secret-env"})
        logs = Logs()
        hooks.run_hook(hook, "fire", 5, log=logs)
        self.assertNotIn("secret-arg", logs.text())
        self.assertNotIn("secret-env", logs.text())

    def test_failure_is_reported(self):
        result = hooks.run_hook(self.hook("exit 3\n"), "fire", 5, log=Logs())
        self.assertEqual((result.status, result.returncode), ("failed", 3))

    def test_timeout_kills_the_process_group(self):
        pidfile = self.path("child.pid")
        hook = self.hook(f"sleep 30 &\necho $! > {pidfile}\nsleep 30\n")
        logs = Logs()
        started = time.monotonic()
        result = hooks.run_hook(hook, "fire", 1, log=logs)
        self.assertLess(time.monotonic() - started, 4)
        self.assertEqual(result.status, "timeout")
        with open(pidfile) as f:
            child = int(f.read())
        self.assertTrue(wait_until_gone(child), "background child of the hook survived")

    def test_detached_child_holding_output_does_not_block(self):
        # The child keeps stdout open after the hook exits.
        hook = self.hook("(sleep 5; echo late) &\necho done\n")
        started = time.monotonic()
        result = hooks.run_hook(hook, "fire", 5, log=Logs())
        self.assertEqual(result.status, "ok")
        self.assertLess(time.monotonic() - started, 3)

    def test_group_writable_hook_is_not_run(self):
        marker = self.path("ran")
        hook = self.hook(f"touch {marker}\n")
        os.chmod(hook.command[0], 0o775)
        logs = Logs()
        result = hooks.run_hook(hook, "fire", 5, log=logs)
        self.assertEqual(result.status, "skipped")
        self.assertIn("writable by group or others", logs.text())
        self.assertFalse(os.path.exists(marker))

    def test_hook_in_writable_directory_is_not_run(self):
        hook = self.hook("exit 0\n")
        os.chmod(os.path.dirname(hook.command[0]), 0o777)
        self.addCleanup(os.chmod, os.path.dirname(hook.command[0]), 0o755)
        result = hooks.run_hook(hook, "fire", 5, log=Logs())
        self.assertEqual(result.status, "skipped")

    def test_sticky_world_writable_directory_is_accepted(self):
        hook = self.hook("exit 0\n")
        os.chmod(os.path.dirname(hook.command[0]), 0o1777)
        self.addCleanup(os.chmod, os.path.dirname(hook.command[0]), 0o755)
        self.assertEqual(hooks.run_hook(hook, "fire", 5, log=Logs()).status, "ok")

    def test_symlink_target_is_checked(self):
        target = self.script("elsewhere/real", "exit 0\n")
        os.chmod(os.path.dirname(target), 0o777)
        self.addCleanup(os.chmod, os.path.dirname(target), 0o755)
        os.makedirs(self.path("hooks"), exist_ok=True)
        link = self.path("hooks/link")
        os.symlink(target, link)
        result = hooks.run_hook(HookConfig("link", (link,), 5), "fire", 5, log=Logs())
        self.assertEqual(result.status, "skipped")

    def test_non_executable_hook_is_not_run(self):
        hook = self.hook("exit 0\n")
        os.chmod(hook.command[0], 0o644)
        result = hooks.run_hook(hook, "fire", 5, log=Logs())
        self.assertEqual(result.status, "skipped")
        self.assertIn("not executable", result.detail)

    def test_missing_hook(self):
        result = hooks.run_hook(HookConfig("m", (self.path("missing"),), 5), "fire", 5, log=Logs())
        self.assertEqual(result.status, "skipped")


class RunHooksTest(support.TempDirTestCase):
    def test_order_and_continue_after_failure(self):
        out = self.path("order")
        hs = []
        for name, code in (("one", 1), ("two", 0), ("three", 0)):
            path = self.script(f"hooks/{name}", f"echo {name} >> {out}\nexit {code}\n")
            hs.append(HookConfig(name, (path,), 5))
        results = hooks.run_hooks(HooksConfig(10, tuple(hs)), "fire", log=Logs())
        self.assertEqual([r.status for r in results], ["failed", "ok", "ok"])
        with open(out) as f:
            self.assertEqual(f.read().split(), ["one", "two", "three"])

    def test_total_budget_cuts_and_skips(self):
        slow = self.script("hooks/slow", "sleep 30\n")
        quick = self.script("hooks/quick", "exit 0\n")
        cfg = HooksConfig(1, (HookConfig("slow", (slow,), 5), HookConfig("quick", (quick,), 5)))
        logs = Logs()
        started = time.monotonic()
        results = hooks.run_hooks(cfg, "fire", log=logs)
        self.assertLess(time.monotonic() - started, 4)
        self.assertEqual([r.status for r in results], ["timeout", "skipped"])
        self.assertIn("total hook budget of 1s used up", logs.text())

    def test_without_total_budget_each_hook_gets_its_own_timeout(self):
        clock = iter([0, 100, 200, 300]).__next__  # the total budget would be long gone
        quick = self.script("hooks/quick", "exit 0\n")
        cfg = HooksConfig(1, (HookConfig("a", (quick,), 5), HookConfig("b", (quick,), 5)))
        results = hooks.run_hooks(cfg, "check", use_total_budget=False, log=Logs(), clock=clock)
        self.assertEqual([r.status for r in results], ["ok", "ok"])


if __name__ == "__main__":
    unittest.main()
