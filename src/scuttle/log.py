"""Logging to standard error.

Under systemd, standard error goes to the journal, which adds the timestamp and
unit name, so neither is added here.
"""

import sys


def log(message: str) -> None:
    """Write one log line. Never raises: logging must not stop a fire in progress."""
    try:
        sys.stderr.write(f"scuttle: {message}\n")
        sys.stderr.flush()
    except Exception:  # noqa: BLE001 - a broken stderr must not abort power-off
        pass
