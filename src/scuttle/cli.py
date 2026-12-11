"""Command-line interface (DESIGN.md §9)."""

from __future__ import annotations

import argparse
import sys

from . import __version__
from .config import DEFAULT_PATH


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="scuttle", description="Distributed kill switch driven by a DNS TXT record.")
    parser.add_argument("--version", action="version", version=f"scuttle {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name: str, help_text: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text, description=help_text)
        p.add_argument("--config", default=DEFAULT_PATH, metavar="PATH",
                       help=f"configuration file (default: {DEFAULT_PATH})")
        return p

    p = add("agent", "Watch the flag and fire when it says KILL.")
    p.add_argument("--dry-run", action="store_true", help="log instead of firing, and keep watching")

    p = add("fire", "Run the hooks, then power off.")
    p.add_argument("--dry-run", action="store_true",
                   help="call hooks with 'check' instead of 'fire', and do not power off")
    p.add_argument("--no-poweroff", action="store_true", help="run the hooks for real, but do not power off")

    add("check", "Verify the configuration and the host. Changes nothing.")
    add("status", "Read the flag once and print the decision. Never fires.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.command == "fire":
        # Kept free of the other modules so that firing depends on as little as possible.
        from . import fire
        return fire.run(args.config, dry_run=args.dry_run, no_poweroff=args.no_poweroff)

    from . import config
    from .log import log

    if args.command == "check":
        from . import check
        return check.run(args.config)

    try:
        cfg = config.load(args.config)
    except config.ConfigError as e:
        for message in e.errors:
            log(f"config: {message}")
        return 1

    if args.command == "agent":
        from . import agent
        return agent.run(cfg, dry_run=args.dry_run or cfg.dry_run)

    if args.command == "status":
        return _status(cfg)

    return 2


def _status(cfg) -> int:  # noqa: ANN001
    from . import flag

    boot_ts = flag.boot_time()
    reading = flag.read_flag(cfg)
    for error in reading.errors:
        print(f"note: {error}", file=sys.stderr)
    if reading.source is None:
        print(f"boot_ts={boot_ts} source=none decision=unavailable")
        return 0
    decision, note = flag.decide(reading.value or "", boot_ts)
    print(f"boot_ts={boot_ts} source={reading.source} value={reading.value} decision={decision}"
          + (f" ({note})" if note else ""))
    return 0
