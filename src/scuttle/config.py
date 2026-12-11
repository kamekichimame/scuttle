"""Configuration file: loading and validation (DESIGN.md §8).

`load()` validates the whole file strictly and is used by `agent`, `check`
and `status`. `fire` uses `parse_fire_settings()`, which validates only the
parts firing needs, so that a mistake elsewhere in the file cannot stop the
hooks from running.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from typing import Any

DEFAULT_PATH = "/etc/scuttle/config.toml"
SUPPORTED_VERSION = 1

DEFAULT_POLL_INTERVAL_SEC = 5
DEFAULT_HTTP_TIMEOUT_SEC = 3
DEFAULT_DOH_URL = "https://cloudflare-dns.com/dns-query"
DEFAULT_HOOKS_TOTAL_TIMEOUT_SEC = 10

HOOK_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
RESERVED_ENV_PREFIX = "SCUTTLE_"


class ConfigError(Exception):
    """The configuration is invalid. `errors` lists every problem found."""

    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


@dataclass(frozen=True)
class CloudflareConfig:
    zone_id: str
    record_id: str
    read_token: str | None = field(default=None, repr=False)
    read_token_file: str | None = None

    @property
    def has_token(self) -> bool:
        return self.read_token is not None or self.read_token_file is not None


@dataclass(frozen=True)
class DohConfig:
    url: str = DEFAULT_DOH_URL
    require_dnssec: bool = True


@dataclass(frozen=True)
class FlagConfig:
    record_name: str
    cloudflare: CloudflareConfig | None
    doh: DohConfig

    @property
    def api_enabled(self) -> bool:
        return self.cloudflare is not None and self.cloudflare.has_token


@dataclass(frozen=True)
class HookConfig:
    name: str
    command: tuple[str, ...]
    timeout_sec: int
    env: dict[str, str] = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class HooksConfig:
    total_timeout_sec: int = DEFAULT_HOOKS_TOTAL_TIMEOUT_SEC
    run: tuple[HookConfig, ...] = ()


@dataclass(frozen=True)
class Config:
    path: str
    dry_run: bool
    poll_interval_sec: int
    http_timeout_sec: int
    flag: FlagConfig
    hooks: HooksConfig


def read_toml(path: str) -> dict[str, Any]:
    """Parse the file. Raises OSError or tomllib.TOMLDecodeError."""
    with open(path, "rb") as f:
        return tomllib.load(f)


def load(path: str) -> Config:
    """Read and strictly validate the configuration. Raises ConfigError."""
    try:
        data = read_toml(path)
    except OSError as e:
        raise ConfigError([f"cannot read {path}: {e.strerror or e}"]) from e
    except tomllib.TOMLDecodeError as e:
        raise ConfigError([f"{path} is not valid TOML: {e}"]) from e
    return parse(data, path)


def parse(data: dict[str, Any], path: str) -> Config:
    v = _Validator(base_dir=os.path.dirname(os.path.abspath(path)))
    v.keys(data, "", {"version", "dry_run", "poll_interval_sec", "http_timeout_sec", "flag", "hooks"})

    version = data.get("version")
    if version is None:
        v.error("version: missing (expected 1)")
    elif type(version) is not int or version != SUPPORTED_VERSION:
        v.error(f"version: unsupported value {version!r} (expected {SUPPORTED_VERSION})")

    dry_run = v.boolean(data, "dry_run", "", default=False)
    poll = v.positive_int(data, "poll_interval_sec", "", default=DEFAULT_POLL_INTERVAL_SEC)
    http_timeout = v.positive_int(data, "http_timeout_sec", "", default=DEFAULT_HTTP_TIMEOUT_SEC)
    flag = _parse_flag(v, data.get("flag"))
    hooks = _parse_hooks(v, data.get("hooks"))

    if v.errors:
        raise ConfigError(v.errors)
    assert flag is not None
    return Config(
        path=os.path.abspath(path),
        dry_run=dry_run,
        poll_interval_sec=poll,
        http_timeout_sec=http_timeout,
        flag=flag,
        hooks=hooks,
    )


def parse_fire_settings(data: dict[str, Any], path: str) -> tuple[bool, HooksConfig | None, list[str]]:
    """Return (dry_run, hooks, errors) for `scuttle fire`.

    dry_run is true only for the boolean `true`: any other value, malformed
    ones included, means a real run (DESIGN.md §4.4). hooks is None when the
    hooks section is invalid; errors explains why.
    """
    dry_run = data.get("dry_run") is True
    v = _Validator(base_dir=os.path.dirname(os.path.abspath(path)))
    hooks = _parse_hooks(v, data.get("hooks"))
    if v.errors:
        return dry_run, None, v.errors
    return dry_run, hooks, []


def _parse_flag(v: _Validator, raw: Any) -> FlagConfig | None:
    if raw is None:
        v.error("flag: missing table")
        return None
    if not isinstance(raw, dict):
        v.error("flag: must be a table")
        return None
    v.keys(raw, "flag", {"record_name", "cloudflare", "doh"})
    record_name = v.string(raw, "record_name", "flag", required=True)

    cloudflare = None
    cf_raw = raw.get("cloudflare")
    if cf_raw is not None:
        if not isinstance(cf_raw, dict):
            v.error("flag.cloudflare: must be a table")
        else:
            v.keys(cf_raw, "flag.cloudflare", {"zone_id", "record_id", "read_token", "read_token_file"})
            zone_id = v.string(cf_raw, "zone_id", "flag.cloudflare", required=True)
            record_id = v.string(cf_raw, "record_id", "flag.cloudflare", required=True)
            token = v.string(cf_raw, "read_token", "flag.cloudflare", required=False)
            token_file = v.string(cf_raw, "read_token_file", "flag.cloudflare", required=False)
            if token is not None and token_file is not None:
                v.error("flag.cloudflare: set either read_token or read_token_file, not both")
            if token_file is not None:
                token_file = v.resolve(token_file)
            if zone_id is not None and record_id is not None:
                cloudflare = CloudflareConfig(zone_id, record_id, token, token_file)

    doh = DohConfig()
    doh_raw = raw.get("doh")
    if doh_raw is not None:
        if not isinstance(doh_raw, dict):
            v.error("flag.doh: must be a table")
        else:
            v.keys(doh_raw, "flag.doh", {"url", "require_dnssec"})
            url = v.string(doh_raw, "url", "flag.doh", required=False)
            if url is not None and not url.startswith("https://"):
                v.error("flag.doh.url: must start with https://")
            doh = DohConfig(
                url=url or DEFAULT_DOH_URL,
                require_dnssec=v.boolean(doh_raw, "require_dnssec", "flag.doh", default=True),
            )

    if record_name is None:
        return None
    return FlagConfig(record_name=record_name, cloudflare=cloudflare, doh=doh)


def _parse_hooks(v: _Validator, raw: Any) -> HooksConfig:
    if raw is None:
        return HooksConfig()
    if not isinstance(raw, dict):
        v.error("hooks: must be a table")
        return HooksConfig()
    v.keys(raw, "hooks", {"total_timeout_sec", "run"})
    total = v.positive_int(raw, "total_timeout_sec", "hooks", default=DEFAULT_HOOKS_TOTAL_TIMEOUT_SEC)

    run_raw = raw.get("run", [])
    if not isinstance(run_raw, list):
        v.error("hooks.run: must be an array of tables ([[hooks.run]])")
        return HooksConfig(total_timeout_sec=total)

    hooks: list[HookConfig] = []
    names: set[str] = set()
    for i, item in enumerate(run_raw):
        where = f"hooks.run[{i}]"
        if not isinstance(item, dict):
            v.error(f"{where}: must be a table")
            continue
        v.keys(item, where, {"name", "command", "timeout_sec", "env"})

        name = v.string(item, "name", where, required=True)
        if name is not None:
            where = f"hooks.run[{i}] ({name})"
            if not HOOK_NAME_RE.match(name):
                v.error(f"{where}.name: use only letters, digits, '_', '.' and '-'")
            elif name in names:
                v.error(f"{where}.name: duplicate hook name")
            names.add(name)

        command = item.get("command")
        if command is None:
            v.error(f"{where}.command: missing")
        elif (
            not isinstance(command, list)
            or not command
            or not all(isinstance(a, str) for a in command)
            or not command[0]
        ):
            v.error(f"{where}.command: must be a non-empty array of strings")
            command = None

        timeout = v.positive_int(item, "timeout_sec", where, default=total)

        env: dict[str, str] = {}
        env_raw = item.get("env", {})
        if not isinstance(env_raw, dict):
            v.error(f"{where}.env: must be a table of strings")
        else:
            for key, value in env_raw.items():
                if not ENV_NAME_RE.match(key):
                    v.error(f"{where}.env: invalid variable name {key!r}")
                elif key.startswith(RESERVED_ENV_PREFIX):
                    v.error(f"{where}.env: {key} uses the reserved prefix {RESERVED_ENV_PREFIX}")
                elif not isinstance(value, str):
                    v.error(f"{where}.env.{key}: must be a string")
                else:
                    env[key] = value

        if name is not None and command is not None:
            argv = (v.resolve(command[0]), *command[1:])
            hooks.append(HookConfig(name=name, command=argv, timeout_sec=timeout, env=env))

    return HooksConfig(total_timeout_sec=total, run=tuple(hooks))


class _Validator:
    """Collects every error instead of stopping at the first, so that one run of
    `scuttle check` shows all of them."""

    def __init__(self, base_dir: str):
        self.base_dir = base_dir
        self.errors: list[str] = []

    def error(self, message: str) -> None:
        self.errors.append(message)

    def keys(self, table: dict[str, Any], where: str, allowed: set[str]) -> None:
        for key in table:
            if key not in allowed:
                prefix = f"{where}." if where else ""
                self.error(f"{prefix}{key}: unknown key")

    def _name(self, where: str, key: str) -> str:
        return f"{where}.{key}" if where else key

    def boolean(self, table: dict[str, Any], key: str, where: str, *, default: bool) -> bool:
        if key not in table:
            return default
        value = table[key]
        if type(value) is not bool:
            self.error(f"{self._name(where, key)}: must be true or false")
            return default
        return value

    def positive_int(self, table: dict[str, Any], key: str, where: str, *, default: int) -> int:
        if key not in table:
            return default
        value = table[key]
        if type(value) is not int or value < 1:
            self.error(f"{self._name(where, key)}: must be an integer >= 1")
            return default
        return value

    def string(self, table: dict[str, Any], key: str, where: str, *, required: bool) -> str | None:
        if key not in table:
            if required:
                self.error(f"{self._name(where, key)}: missing")
            return None
        value = table[key]
        if not isinstance(value, str) or not value.strip():
            self.error(f"{self._name(where, key)}: must be a non-empty string")
            return None
        return value

    def resolve(self, path: str) -> str:
        """Resolve a path relative to the configuration file's directory."""
        return os.path.normpath(path if os.path.isabs(path) else os.path.join(self.base_dir, path))
