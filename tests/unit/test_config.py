import unittest

import support

from scuttle import config

MINIMAL = """
version = 1
[flag]
record_name = "k7x2q9.example.com"
"""


class LoadTest(support.TempDirTestCase):
    def load(self, text: str) -> config.Config:
        return config.load(self.write("config.toml", text))

    def errors(self, text: str) -> list[str]:
        with self.assertRaises(config.ConfigError) as cm:
            self.load(text)
        return cm.exception.errors

    def test_minimal_uses_defaults(self):
        cfg = self.load(MINIMAL)
        self.assertFalse(cfg.dry_run)
        self.assertEqual(cfg.poll_interval_sec, 5)
        self.assertEqual(cfg.http_timeout_sec, 3)
        self.assertIsNone(cfg.flag.cloudflare)
        self.assertFalse(cfg.flag.api_enabled)
        self.assertEqual(cfg.flag.doh.url, config.DEFAULT_DOH_URL)
        self.assertTrue(cfg.flag.doh.require_dnssec)
        self.assertEqual(cfg.hooks.total_timeout_sec, 10)
        self.assertEqual(cfg.hooks.run, ())

    def test_full(self):
        cfg = self.load(MINIMAL.replace("version = 1", "version = 1\ndry_run = true\npoll_interval_sec = 7") + """
[flag.cloudflare]
zone_id = "zone"
record_id = "record"
read_token_file = "secrets/token"

[flag.doh]
url = "https://dns.example/dns-query"
require_dnssec = false

[hooks]
total_timeout_sec = 12

[[hooks.run]]
name = "first"
command = ["hooks/first", "--flag"]
timeout_sec = 4
env = { A = "1" }

[[hooks.run]]
name = "second"
command = ["/usr/local/bin/second"]
""")
        self.assertTrue(cfg.dry_run)
        self.assertEqual(cfg.poll_interval_sec, 7)
        self.assertTrue(cfg.flag.api_enabled)
        self.assertEqual(cfg.flag.cloudflare.read_token_file, self.path("secrets/token"))
        self.assertEqual(cfg.flag.doh.url, "https://dns.example/dns-query")
        self.assertFalse(cfg.flag.doh.require_dnssec)
        first, second = cfg.hooks.run
        self.assertEqual(first.command, (self.path("hooks/first"), "--flag"))
        self.assertEqual(first.timeout_sec, 4)
        self.assertEqual(first.env, {"A": "1"})
        self.assertEqual(second.command, ("/usr/local/bin/second",))
        self.assertEqual(second.timeout_sec, 12)  # defaults to the total budget

    def test_inline_token(self):
        cfg = self.load(MINIMAL + '[flag.cloudflare]\nzone_id = "z"\nrecord_id = "r"\nread_token = "secret"\n')
        self.assertEqual(cfg.flag.cloudflare.read_token, "secret")
        self.assertNotIn("secret", repr(cfg))

    def test_cloudflare_without_token_is_doh_only(self):
        cfg = self.load(MINIMAL + '[flag.cloudflare]\nzone_id = "z"\nrecord_id = "r"\n')
        self.assertIsNotNone(cfg.flag.cloudflare)
        self.assertFalse(cfg.flag.api_enabled)

    def test_both_tokens_rejected(self):
        errors = self.errors(MINIMAL + '[flag.cloudflare]\nzone_id = "z"\nrecord_id = "r"\n'
                                       'read_token = "a"\nread_token_file = "/b"\n')
        self.assertTrue(any("not both" in e for e in errors), errors)

    def test_version_required_and_checked(self):
        self.assertTrue(any("version: missing" in e for e in self.errors(MINIMAL.replace("version = 1", ""))))
        self.assertTrue(any("unsupported" in e for e in self.errors(MINIMAL.replace("version = 1", "version = 2"))))
        self.assertTrue(any("unsupported" in e for e in self.errors(MINIMAL.replace("version = 1", 'version = "1"'))))

    def test_unknown_keys_rejected_everywhere(self):
        errors = self.errors(MINIMAL.replace("version = 1", "version = 1\ndryrun = true") + """
[flag.doh]
requre_dnssec = false
[[hooks.run]]
name = "h"
command = ["/x"]
timeout = 3
""")
        self.assertIn("dryrun: unknown key", errors)
        self.assertIn("flag.doh.requre_dnssec: unknown key", errors)
        self.assertTrue(any("timeout: unknown key" in e for e in errors), errors)

    def test_types_are_strict(self):
        errors = self.errors("""
version = 1
dry_run = "yes"
poll_interval_sec = 0
http_timeout_sec = true
[flag]
record_name = ""
""")
        self.assertIn("dry_run: must be true or false", errors)
        self.assertIn("poll_interval_sec: must be an integer >= 1", errors)
        self.assertIn("http_timeout_sec: must be an integer >= 1", errors)
        self.assertIn("flag.record_name: must be a non-empty string", errors)

    def test_flag_table_required(self):
        self.assertIn("flag: missing table", self.errors("version = 1\n"))

    def test_doh_url_must_be_https(self):
        errors = self.errors(MINIMAL + '[flag.doh]\nurl = "http://dns.example/dns-query"\n')
        self.assertIn("flag.doh.url: must start with https://", errors)

    def test_hook_validation(self):
        errors = self.errors(MINIMAL + """
[[hooks.run]]
name = "a b"
command = ["/x"]
[[hooks.run]]
name = "dup"
command = []
[[hooks.run]]
name = "dup"
command = ["/x"]
env = { SCUTTLE_X = "1", "BAD-NAME" = "1", N = 1 }
""")
        text = "\n".join(errors)
        self.assertIn("use only letters", text)
        self.assertIn("must be a non-empty array of strings", text)
        self.assertIn("duplicate hook name", text)
        self.assertIn("reserved prefix", text)
        self.assertIn("invalid variable name 'BAD-NAME'", text)
        self.assertIn("env.N: must be a string", text)

    def test_invalid_toml(self):
        errors = self.errors("version = \n")
        self.assertIn("not valid TOML", errors[0])

    def test_missing_file(self):
        with self.assertRaises(config.ConfigError) as cm:
            config.load(self.path("missing.toml"))
        self.assertIn("cannot read", cm.exception.errors[0])


class ExampleConfigTest(unittest.TestCase):
    def test_example_is_valid(self):
        import os
        path = os.path.join(support.SRC, "..", "examples", "config.toml")
        cfg = config.load(path)
        self.assertTrue(cfg.dry_run, "the example must start in dry-run mode")


class FireSettingsTest(support.TempDirTestCase):
    def settings(self, text: str):
        path = self.write("config.toml", text)
        return config.parse_fire_settings(config.read_toml(path), path)

    def test_errors_outside_hooks_do_not_matter(self):
        dry_run, hooks, errors = self.settings("""
version = 99
poll_interval_sec = -1
[[hooks.run]]
name = "h"
command = ["hooks/h"]
""")
        self.assertFalse(dry_run)
        self.assertEqual(errors, [])
        self.assertEqual(hooks.run[0].command, (self.path("hooks/h"),))

    def test_invalid_hooks_disable_hooks(self):
        dry_run, hooks, errors = self.settings('[[hooks.run]]\nname = "h"\n')
        self.assertIsNone(hooks)
        self.assertTrue(errors)

    def test_dry_run_only_for_boolean_true(self):
        self.assertTrue(self.settings("dry_run = true\n")[0])
        for value in ('"true"', "1", '"1"', "false"):
            self.assertFalse(self.settings(f"dry_run = {value}\n")[0], value)


if __name__ == "__main__":
    unittest.main()
