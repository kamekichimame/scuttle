"""Shared helpers for the unit tests. Importing this puts src/ on sys.path."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import textwrap
import unittest

SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "src"))
if SRC not in sys.path:
    sys.path.insert(0, SRC)
sys.dont_write_bytecode = True


class TempDirTestCase(unittest.TestCase):
    """Gives each test a private directory (mode 0700) that passes the
    ownership and permission checks scuttle applies to hooks and configuration."""

    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="scuttle-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def path(self, name: str) -> str:
        return os.path.join(self.dir, name)

    def write(self, name: str, text: str, mode: int = 0o600) -> str:
        path = self.path(name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(textwrap.dedent(text))
        os.chmod(path, mode)
        return path

    def script(self, name: str, body: str, mode: int = 0o755) -> str:
        return self.write(name, "#!/bin/sh\n" + textwrap.dedent(body), mode)


class Logs:
    """A log function that records lines."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def __call__(self, message: str) -> None:
        self.lines.append(message)

    def text(self) -> str:
        return "\n".join(self.lines)


class FakeHttp:
    """Stands in for flag.http_get_json. `routes` maps a URL prefix to a JSON
    value, or to an exception instance to raise."""

    def __init__(self, routes: dict[str, object]):
        self.routes = routes
        self.calls: list[tuple[str, dict[str, str]]] = []

    def __call__(self, url: str, headers: dict[str, str], timeout: float):
        self.calls.append((url, headers))
        for prefix, answer in self.routes.items():
            if url.startswith(prefix):
                if isinstance(answer, Exception):
                    raise answer
                return answer
        from scuttle.flag import FlagReadError
        raise FlagReadError(f"no route for {url}")


API = "https://api.cloudflare.com/"
DOH = "https://cloudflare-dns.com/"


def api_answer(content: str) -> dict:
    return {"success": True, "result": {"content": f'"{content}"'}}


def doh_answer(content: str, ad: bool = True, status: int = 0) -> dict:
    return {"Status": status, "AD": ad, "Answer": [{"type": 16, "data": f'"{content}"'}]}
