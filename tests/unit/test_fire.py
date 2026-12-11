import os
import unittest
from unittest import mock

import support
from support import Logs

from scuttle import fire


class FireTest(support.TempDirTestCase):
    def setUp(self):
        super().setUp()
        self.powered_off = []
        self.logs = Logs()

    def power_off(self, log):
        self.powered_off.append(True)

    def fire(self, path: str, **kwargs) -> int:
        return fire.run(path, log=self.logs, power_off=self.power_off, **kwargs)

    def config_with_hook(self, hook_body: str, extra: str = "") -> str:
        self.script("hooks/h", hook_body)
        return self.write("config.toml", f"""
version = 1
{extra}
[flag]
record_name = "flag.example.com"
[[hooks.run]]
name = "h"
command = ["hooks/h"]
timeout_sec = 5
""")

    def test_runs_hooks_with_fire_then_powers_off(self):
        out = self.path("mode")
        path = self.config_with_hook(f'echo "$1" > {out}\n')
        self.assertEqual(self.fire(path), 0)
        with open(out) as f:
            self.assertEqual(f.read().strip(), "fire")
        self.assertEqual(self.powered_off, [True])

    def test_missing_config_still_powers_off(self):
        self.fire(self.path("missing.toml"))
        self.assertEqual(self.powered_off, [True])
        self.assertIn("no hooks will run", self.logs.text())

    def test_malformed_config_still_powers_off(self):
        self.fire(self.write("config.toml", "version = \n"))
        self.assertEqual(self.powered_off, [True])

    def test_invalid_hooks_section_runs_no_hooks_but_powers_off(self):
        self.fire(self.write("config.toml", '[[hooks.run]]\nname = "h"\n'))
        self.assertEqual(self.powered_off, [True])
        self.assertIn("invalid hooks configuration", self.logs.text())

    def test_failing_and_hanging_hooks_still_power_off(self):
        self.script("hooks/fail", "exit 1\n")
        self.script("hooks/hang", "sleep 30\n")
        path = self.write("config.toml", """
[hooks]
total_timeout_sec = 1
[[hooks.run]]
name = "fail"
command = ["hooks/fail"]
[[hooks.run]]
name = "hang"
command = ["hooks/hang"]
""")
        self.fire(path)
        self.assertEqual(self.powered_off, [True])

    def test_unexpected_exception_still_powers_off(self):
        path = self.config_with_hook("exit 0\n")
        with mock.patch("scuttle.hooks.run_hooks", side_effect=RuntimeError("boom")):
            self.fire(path)
        self.assertEqual(self.powered_off, [True])
        self.assertIn("unexpected error", self.logs.text())

    def test_keyboard_interrupt_still_powers_off(self):
        path = self.config_with_hook("exit 0\n")
        with mock.patch("scuttle.hooks.run_hooks", side_effect=KeyboardInterrupt):
            self.fire(path)
        self.assertEqual(self.powered_off, [True])

    def test_dry_run_flag_calls_check_and_does_not_power_off(self):
        out = self.path("mode")
        path = self.config_with_hook(f'echo "$1" > {out}\n')
        self.fire(path, dry_run=True)
        with open(out) as f:
            self.assertEqual(f.read().strip(), "check")
        self.assertEqual(self.powered_off, [])

    def test_dry_run_from_config(self):
        out = self.path("mode")
        path = self.config_with_hook(f'echo "$1" > {out}\n', extra="dry_run = true")
        self.fire(path)
        with open(out) as f:
            self.assertEqual(f.read().strip(), "check")
        self.assertEqual(self.powered_off, [])

    def test_malformed_dry_run_is_a_real_run(self):
        path = self.config_with_hook("exit 0\n", extra='dry_run = "true"')
        self.fire(path)
        self.assertEqual(self.powered_off, [True])

    def test_no_poweroff_runs_hooks_for_real(self):
        out = self.path("mode")
        path = self.config_with_hook(f'echo "$1" > {out}\n')
        self.fire(path, no_poweroff=True)
        with open(out) as f:
            self.assertEqual(f.read().strip(), "fire")
        self.assertEqual(self.powered_off, [])

    def test_unprotected_config_runs_no_hooks(self):
        out = self.path("mode")
        path = self.config_with_hook(f'echo "$1" > {out}\n')
        os.chmod(path, 0o666)
        self.fire(path)
        self.assertFalse(os.path.exists(out))
        self.assertIn("is not protected", self.logs.text())
        self.assertEqual(self.powered_off, [True])


if __name__ == "__main__":
    unittest.main()
