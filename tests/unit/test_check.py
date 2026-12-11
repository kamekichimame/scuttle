import os
import unittest

import support
from support import API, DOH, FakeHttp, api_answer, doh_answer

from scuttle import check, flag

BASE = 'version = 1\n[flag]\nrecord_name = "f.example.com"\n'
CF = '[flag.cloudflare]\nzone_id = "z"\nrecord_id = "r"\nread_token = "t"\n'


class CheckTest(support.TempDirTestCase):
    def check(self, text: str, http=None, mode=0o600) -> tuple[int, str]:
        path = self.write("config.toml", text, mode)
        lines: list[str] = []
        rc = check.run(path, out=lines.append, http_get=http or FakeHttp({API: api_answer("OK"), DOH: doh_answer("OK")}),
                       host_checks=False)
        return rc, "\n".join(lines)

    def test_good_configuration_passes(self):
        self.script("hooks/h", 'test "$1" = check && echo checked\n')
        rc, out = self.check(BASE + CF + '[[hooks.run]]\nname = "h"\ncommand = ["hooks/h"]\n')
        self.assertEqual(rc, 0, out)
        self.assertIn("flag: api read 'OK'", out)
        self.assertIn("hook h: check passed", out)
        self.assertIn("checked", out)

    def test_config_errors_fail(self):
        rc, out = self.check("version = 1\n")
        self.assertEqual(rc, 1)
        self.assertIn("FAIL  config: flag: missing table", out)

    def test_readable_config_fails(self):
        rc, out = self.check(BASE, mode=0o644)
        self.assertEqual(rc, 1)
        self.assertIn("readable by others", out)

    def test_writable_config_fails(self):
        rc, out = self.check(BASE, mode=0o622)
        self.assertEqual(rc, 1)
        self.assertIn("writable by group or others", out)

    def test_doh_only_warns(self):
        rc, out = self.check(BASE)
        self.assertEqual(rc, 0, out)
        self.assertIn("WARN  flag: no read token configured", out)

    def test_doh_only_failure_is_an_error(self):
        rc, out = self.check(BASE, http=FakeHttp({DOH: doh_answer("OK", ad=False)}))
        self.assertEqual(rc, 1)
        self.assertIn("enable DNSSEC", out)

    def test_api_failure_is_an_error(self):
        rc, out = self.check(BASE + CF, http=FakeHttp({API: flag.FlagReadError("HTTP 403"), DOH: doh_answer("OK")}))
        self.assertEqual(rc, 1)
        self.assertIn("FAIL  flag: api read failed: HTTP 403", out)

    def test_missing_token_file_warns(self):
        cf = '[flag.cloudflare]\nzone_id = "z"\nrecord_id = "r"\nread_token_file = "missing"\n'
        rc, out = self.check(BASE + cf)
        self.assertEqual(rc, 0, out)
        self.assertIn("WARN  flag: cannot read read_token_file", out)

    def test_failing_hook_check_fails(self):
        self.script("hooks/h", "echo missing dependency >&2\nexit 1\n")
        rc, out = self.check(BASE + '[[hooks.run]]\nname = "h"\ncommand = ["hooks/h"]\n')
        self.assertEqual(rc, 1)
        self.assertIn("FAIL  hook h: check failed (status 1)", out)

    def test_untrusted_hook_fails(self):
        path = self.script("hooks/h", "exit 0\n")
        os.chmod(path, 0o777)
        rc, out = self.check(BASE + '[[hooks.run]]\nname = "h"\ncommand = ["hooks/h"]\n')
        self.assertEqual(rc, 1)
        self.assertIn("writable by group or others", out)

    def test_hook_timeouts_over_budget_warn(self):
        self.script("hooks/h", "exit 0\n")
        rc, out = self.check(BASE + '[hooks]\ntotal_timeout_sec = 5\n'
                                    '[[hooks.run]]\nname = "a"\ncommand = ["hooks/h"]\ntimeout_sec = 4\n'
                                    '[[hooks.run]]\nname = "b"\ncommand = ["hooks/h"]\ntimeout_sec = 4\n')
        self.assertEqual(rc, 0, out)
        self.assertIn("timeouts add up to 8s", out)


if __name__ == "__main__":
    unittest.main()
