"""Reading the flag and deciding what it means (DESIGN.md §6)."""

from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from . import __version__
from .config import CloudflareConfig, Config

API_BASE = "https://api.cloudflare.com/client/v4"
KILL_PREFIX = "KILL:"
DNS_TYPE_TXT = 16

HttpGet = Callable[[str, dict[str, str], float], Any]


class FlagReadError(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would resend the Authorization header to a redirect target, so
    redirects are refused: a 3xx answer becomes an HTTPError."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def http_get_json(url: str, headers: dict[str, str], timeout: float) -> Any:
    """GET a URL and parse the JSON body. Raises FlagReadError."""
    request = urllib.request.Request(url, headers={"User-Agent": f"scuttle/{__version__}", **headers})
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl.create_default_context()), _NoRedirect()
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            body = response.read()
    except urllib.error.HTTPError as e:
        raise FlagReadError(f"HTTP {e.code}") from None
    except urllib.error.URLError as e:
        raise FlagReadError(f"{e.reason}") from None
    except (OSError, ValueError) as e:  # timeouts, resets, malformed URLs
        raise FlagReadError(str(e) or type(e).__name__) from None
    try:
        return json.loads(body)
    except ValueError:
        raise FlagReadError("response is not JSON") from None


def read_token(cf: CloudflareConfig) -> tuple[str | None, str]:
    """Return (token, reason). token is None when no token is available; reason
    then says why. The file is read on every call so that a rotated token or a
    file created after start-up takes effect without a restart."""
    if cf.read_token is not None:
        return cf.read_token.strip(), ""
    if cf.read_token_file is None:
        return None, "no read token configured"
    try:
        with open(cf.read_token_file, encoding="utf-8") as f:
            token = f.read().strip()
    except OSError as e:
        return None, f"cannot read read_token_file {cf.read_token_file}: {e.strerror or e}"
    if not token:
        return None, f"read_token_file {cf.read_token_file} is empty"
    return token, ""


def read_via_api(cf: CloudflareConfig, token: str, timeout: float, http_get: HttpGet = http_get_json) -> str:
    url = f"{API_BASE}/zones/{urllib.parse.quote(cf.zone_id)}/dns_records/{urllib.parse.quote(cf.record_id)}"
    data = http_get(url, {"Authorization": f"Bearer {token}"}, timeout)
    result = data.get("result") if isinstance(data, dict) else None
    content = result.get("content") if isinstance(result, dict) else None
    if not isinstance(content, str):
        raise FlagReadError("no result.content in API response")
    return content


def doh_url(base: str, record_name: str) -> str:
    query = urllib.parse.urlencode({"name": record_name, "type": "TXT"})
    return f"{base}{'&' if '?' in base else '?'}{query}"


def read_via_doh(cfg: Config, http_get: HttpGet = http_get_json) -> str:
    data = http_get(doh_url(cfg.flag.doh.url, cfg.flag.record_name),
                    {"Accept": "application/dns-json"}, cfg.http_timeout_sec)
    if not isinstance(data, dict):
        raise FlagReadError("DoH response is not a JSON object")
    # Status 0 is NOERROR. NXDOMAIN and the like count as a failed read, which
    # fails open, rather than as OK.
    if data.get("Status") != 0:
        raise FlagReadError(f"DNS status {data.get('Status')}")
    # An answer that is not DNSSEC-validated could be forged.
    if cfg.flag.doh.require_dnssec and data.get("AD") is not True:
        raise FlagReadError("answer not DNSSEC-validated (AD=false)")
    for answer in data.get("Answer") or []:
        if isinstance(answer, dict) and answer.get("type") == DNS_TYPE_TXT and isinstance(answer.get("data"), str):
            return answer["data"]
    raise FlagReadError("no TXT answer")


def normalize(value: str) -> str:
    """Both the API and DoH return TXT data wrapped in double quotes."""
    value = value.strip()
    if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        value = value[1:-1]
    return value


@dataclass
class Reading:
    source: str | None  # "api", "doh" or None when unavailable
    value: str | None
    errors: list[str] = field(default_factory=list)


def read_flag(cfg: Config, http_get: HttpGet = http_get_json) -> Reading:
    """Try the API (when a token is available), then DoH."""
    errors: list[str] = []
    cf = cfg.flag.cloudflare
    if cf is not None and cf.has_token:
        token, reason = read_token(cf)
        if token is None:
            errors.append(f"api: skipped: {reason}")
        else:
            try:
                return Reading("api", normalize(read_via_api(cf, token, cfg.http_timeout_sec, http_get)), errors)
            except FlagReadError as e:
                errors.append(f"api: {e}")
    try:
        return Reading("doh", normalize(read_via_doh(cfg, http_get)), errors)
    except FlagReadError as e:
        errors.append(f"doh: {e}")
    return Reading(None, None, errors)


def parse_kill_time(text: str) -> float | None:
    """Parse an ISO 8601 time to epoch seconds. A time without a UTC offset is
    local time. Returns None when it cannot be parsed."""
    try:
        return datetime.fromisoformat(text.strip()).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def decide(value: str, boot_ts: float) -> tuple[str, str]:
    """Return (decision, note). decision is "ok", "stale" or "fire"."""
    if not value.startswith(KILL_PREFIX):
        return "ok", ""
    kill_ts = parse_kill_time(value[len(KILL_PREFIX):])
    if kill_ts is None:
        # Unknown trigger time: treat as stale (fail-open).
        return "stale", "unparseable KILL time"
    # A KILL older than this boot is a cached value from before a restart, or a
    # flag left set while the host was restarted (DESIGN.md §6.2).
    if kill_ts >= boot_ts:
        return "fire", ""
    return "stale", ""


def boot_time(proc_stat: str = "/proc/stat") -> int:
    """The kernel's fixed boot time (btime). Raises OSError or ValueError."""
    with open(proc_stat) as f:
        for line in f:
            if line.startswith("btime "):
                return int(line.split()[1])
    raise ValueError(f"no btime in {proc_stat}")
