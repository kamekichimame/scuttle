import signal
import unittest
from datetime import datetime, timezone

import support
from support import API, DOH, FakeHttp, Logs, api_answer, doh_answer

from scuttle import agent, config, flag

BOOT = int(datetime(2026, 9, 20, tzinfo=timezone.utc).timestamp())
FRESH_KILL = "KILL:2026-09-20T01:00:00Z"
STALE_KILL = "KILL:2026-09-19T23:00:00Z"


class SequenceHttp:
    """Returns the next DoH answer on each poll."""

    def __init__(self, answers):
        self.answers = list(answers)

    def __call__(self, url, headers, timeout):
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


class AgentTest(support.TempDirTestCase):
    def setUp(self):
        super().setUp()
        self.cfg = config.load(self.write("config.toml", 'version = 1\n[flag]\nrecord_name = "f.example.com"\n'))
        self.launched = []
        self.logs = Logs()
        for sig in (signal.SIGTERM, signal.SIGINT):
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))

    def run_agent(self, http, *, dry_run=False, polls=10):
        return agent.run(self.cfg, dry_run=dry_run, log=self.logs, http_get=http, sleep=lambda s: None,
                         launch=lambda path, log: self.launched.append(path), boot_time=lambda: BOOT,
                         max_polls=polls)

    def test_fires_on_fresh_kill(self):
        rc = self.run_agent(SequenceHttp([doh_answer("OK"), doh_answer(FRESH_KILL)]))
        self.assertEqual(rc, 0)
        self.assertEqual(self.launched, [self.cfg.path])

    def test_ignores_stale_kill(self):
        self.run_agent(SequenceHttp([doh_answer(STALE_KILL)] * 3), polls=3)
        self.assertEqual(self.launched, [])
        self.assertIn("decision=stale", self.logs.text())

    def test_dry_run_keeps_watching(self):
        self.run_agent(SequenceHttp([doh_answer(FRESH_KILL)] * 3), dry_run=True, polls=3)
        self.assertEqual(self.launched, [])
        self.assertIn("[dry-run] would fire now", self.logs.text())

    def test_fail_open_when_unreadable(self):
        self.run_agent(SequenceHttp([flag.FlagReadError("timed out")] * 3), polls=3)
        self.assertEqual(self.launched, [])
        self.assertIn("fail-open", self.logs.text())

    def test_logs_only_state_changes(self):
        answers = [doh_answer("OK")] * 3 + [flag.FlagReadError("x")] * 2 + [doh_answer("OK")]
        self.run_agent(SequenceHttp(answers), polls=6)
        state_lines = [line for line in self.logs.lines if line.startswith(("src=", "flag unavailable"))]
        self.assertEqual(len(state_lines), 3)

    def test_token_is_not_logged(self):
        self.cfg = config.load(self.write("config.toml", 'version = 1\n[flag]\nrecord_name = "f.example.com"\n'
                                          '[flag.cloudflare]\nzone_id = "z"\nrecord_id = "r"\n'
                                          'read_token = "very-secret-token"\n'))
        http = FakeHttp({API: flag.FlagReadError("HTTP 401"), DOH: doh_answer("OK")})
        self.run_agent(http, polls=2)
        self.assertNotIn("very-secret-token", self.logs.text())
        self.assertIn("api: HTTP 401", self.logs.text())

    def test_boot_time_failure_exits_1(self):
        rc = agent.run(self.cfg, dry_run=False, log=self.logs, boot_time=lambda: (_ for _ in ()).throw(OSError("x")),
                       max_polls=1)
        self.assertEqual(rc, 1)


class FireCommandTest(unittest.TestCase):
    def test_isolated_mode_and_config(self):
        cmd = agent.fire_command("/etc/scuttle/config.toml")
        self.assertEqual(cmd[1], "-I")
        self.assertTrue(cmd[2].endswith("scuttle/__main__.py"))
        self.assertEqual(cmd[3:], ["fire", "--config", "/etc/scuttle/config.toml"])


if __name__ == "__main__":
    unittest.main()
