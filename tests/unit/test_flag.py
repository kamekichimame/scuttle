import os
import unittest
from datetime import datetime, timezone

import support
from support import API, DOH, FakeHttp, api_answer, doh_answer

from scuttle import config, flag

BOOT = datetime(2026, 9, 20, 0, 0, 0, tzinfo=timezone.utc).timestamp()


class DecideTest(unittest.TestCase):
    def test_not_kill_is_ok(self):
        for value in ("OK", "", "kill:2026-09-20T00:00:00Z", "KILL", "anything"):
            self.assertEqual(flag.decide(value, BOOT)[0], "ok", value)

    def test_kill_after_boot_fires(self):
        self.assertEqual(flag.decide("KILL:2026-09-20T00:00:01Z", BOOT)[0], "fire")

    def test_kill_at_boot_fires(self):
        self.assertEqual(flag.decide("KILL:2026-09-20T00:00:00Z", BOOT)[0], "fire")

    def test_kill_before_boot_is_stale(self):
        self.assertEqual(flag.decide("KILL:2026-09-19T23:59:59Z", BOOT)[0], "stale")

    def test_unparseable_is_stale(self):
        self.assertEqual(flag.decide("KILL:yesterday", BOOT), ("stale", "unparseable KILL time"))


class ParseKillTimeTest(unittest.TestCase):
    def test_formats(self):
        expected = datetime(2026, 9, 20, 3, 34, 56, tzinfo=timezone.utc).timestamp()
        for text in (
            "2026-09-20T12:34:56+09:00",   # ISO 8601 with an offset, as phone shortcuts produce
            "2026-09-20T03:34:56Z",
            "2026-09-20T03:34:56+00:00",
            "2026-09-20T12:34:56+0900",
            "20260920T123456+0900",
            "2026-09-20 12:34:56+09:00",
            " 2026-09-20T12:34:56.000+09:00 ",
        ):
            self.assertEqual(flag.parse_kill_time(text), expected, text)

    def test_naive_time_is_local(self):
        old = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        try:
            import time
            time.tzset()
            self.assertEqual(flag.parse_kill_time("2026-09-20T03:34:56"),
                             datetime(2026, 9, 20, 3, 34, 56, tzinfo=timezone.utc).timestamp())
        finally:
            if old is None:
                os.environ.pop("TZ")
            else:
                os.environ["TZ"] = old
            time.tzset()

    def test_garbage(self):
        for text in ("", "yesterday", "2026-13-01T00:00:00Z", "2026-09-20T25:00:00Z"):
            self.assertIsNone(flag.parse_kill_time(text), text)


class NormalizeTest(unittest.TestCase):
    def test_strips_one_pair_of_quotes(self):
        self.assertEqual(flag.normalize('"OK"'), "OK")
        self.assertEqual(flag.normalize(' "KILL:x" \n'), "KILL:x")
        self.assertEqual(flag.normalize('""OK""'), '"OK"')
        self.assertEqual(flag.normalize("OK"), "OK")
        self.assertEqual(flag.normalize('"'), '"')


class ReadFlagTest(support.TempDirTestCase):
    def cfg(self, cloudflare: str = "", doh: str = "") -> config.Config:
        text = 'version = 1\n[flag]\nrecord_name = "flag.example.com"\n'
        if cloudflare:
            text += '[flag.cloudflare]\nzone_id = "zone"\nrecord_id = "rec"\n' + cloudflare
        if doh:
            text += "[flag.doh]\n" + doh
        return config.load(self.write("config.toml", text))

    def test_api_first(self):
        http = FakeHttp({API: api_answer("OK"), DOH: doh_answer("KILL:x")})
        reading = flag.read_flag(self.cfg('read_token = " secret "\n'), http)
        self.assertEqual((reading.source, reading.value), ("api", "OK"))
        url, headers = http.calls[0]
        self.assertEqual(url, "https://api.cloudflare.com/client/v4/zones/zone/dns_records/rec")
        self.assertEqual(headers["Authorization"], "Bearer secret")
        self.assertEqual(len(http.calls), 1)

    def test_api_failure_falls_back_to_doh(self):
        http = FakeHttp({API: flag.FlagReadError("HTTP 403"), DOH: doh_answer("OK")})
        reading = flag.read_flag(self.cfg('read_token = "secret"\n'), http)
        self.assertEqual((reading.source, reading.value), ("doh", "OK"))
        self.assertEqual(reading.errors, ["api: HTTP 403"])
        url, headers = http.calls[1]
        self.assertEqual(url, "https://cloudflare-dns.com/dns-query?name=flag.example.com&type=TXT")
        self.assertEqual(headers, {"Accept": "application/dns-json"})

    def test_no_token_is_doh_only(self):
        http = FakeHttp({API: api_answer("KILL:x"), DOH: doh_answer("OK")})
        reading = flag.read_flag(self.cfg(), http)
        self.assertEqual((reading.source, reading.value, reading.errors), ("doh", "OK", []))
        self.assertTrue(all(not url.startswith(API) for url, _ in http.calls))

    def test_token_file_is_read_on_every_poll(self):
        token_file = self.path("token")
        cfg = self.cfg(f'read_token_file = "{token_file}"\n')
        http = FakeHttp({API: api_answer("OK"), DOH: doh_answer("OK")})

        reading = flag.read_flag(cfg, http)  # file not created yet: DoH only
        self.assertEqual(reading.source, "doh")
        self.assertIn("cannot read read_token_file", reading.errors[0])

        self.write("token", "first\n")
        self.assertEqual(flag.read_flag(cfg, http).source, "api")
        self.write("token", "second\n")
        flag.read_flag(cfg, http)
        api_headers = [h for url, h in http.calls if url.startswith(API)]
        self.assertEqual([h["Authorization"] for h in api_headers], ["Bearer first", "Bearer second"])

    def test_empty_token_file(self):
        self.write("token", "\n")
        reading = flag.read_flag(self.cfg(f'read_token_file = "{self.path("token")}"\n'),
                                 FakeHttp({DOH: doh_answer("OK")}))
        self.assertEqual(reading.source, "doh")
        self.assertIn("is empty", reading.errors[0])

    def test_doh_requires_dnssec_by_default(self):
        reading = flag.read_flag(self.cfg(), FakeHttp({DOH: doh_answer("KILL:x", ad=False)}))
        self.assertIsNone(reading.source)
        self.assertIn("AD=false", reading.errors[0])

    def test_doh_without_dnssec_requirement(self):
        reading = flag.read_flag(self.cfg(doh="require_dnssec = false\n"),
                                 FakeHttp({DOH: doh_answer("OK", ad=False)}))
        self.assertEqual(reading.source, "doh")

    def test_doh_error_status_is_a_failed_read(self):
        reading = flag.read_flag(self.cfg(), FakeHttp({DOH: doh_answer("OK", status=3)}))
        self.assertIsNone(reading.source)
        self.assertIn("DNS status 3", reading.errors[0])

    def test_doh_without_txt_answer(self):
        reading = flag.read_flag(self.cfg(), FakeHttp({DOH: {"Status": 0, "AD": True, "Answer": [
            {"type": 5, "data": "cname.example."}]}}))
        self.assertIn("no TXT answer", reading.errors[0])

    def test_custom_doh_url(self):
        http = FakeHttp({"https://dns.example/": doh_answer("OK")})
        flag.read_flag(self.cfg(doh='url = "https://dns.example/resolve?ct=json"\n'), http)
        self.assertEqual(http.calls[0][0], "https://dns.example/resolve?ct=json&name=flag.example.com&type=TXT")

    def test_both_paths_fail(self):
        http = FakeHttp({API: flag.FlagReadError("timed out"), DOH: flag.FlagReadError("timed out")})
        reading = flag.read_flag(self.cfg('read_token = "t"\n'), http)
        self.assertEqual((reading.source, reading.value), (None, None))
        self.assertEqual(reading.errors, ["api: timed out", "doh: timed out"])

    def test_api_response_without_content(self):
        http = FakeHttp({API: {"success": False, "result": None}, DOH: doh_answer("OK")})
        reading = flag.read_flag(self.cfg('read_token = "t"\n'), http)
        self.assertEqual(reading.source, "doh")
        self.assertIn("no result.content", reading.errors[0])


class BootTimeTest(support.TempDirTestCase):
    def test_reads_btime(self):
        path = self.write("stat", "cpu 1 2 3\nbtime 1758300000\nprocesses 5\n")
        self.assertEqual(flag.boot_time(path), 1758300000)

    def test_missing_btime(self):
        with self.assertRaises(ValueError):
            flag.boot_time(self.write("stat", "cpu 1 2 3\n"))


if __name__ == "__main__":
    unittest.main()
