"""Ownership and permission checks for files that decide what runs as root
(DESIGN.md §4.5 "Trust" and §8.2)."""

from __future__ import annotations

import os
import stat


def trusted_uids() -> set[int]:
    """root, and the user running scuttle. A non-root scuttle cannot power the
    host off, so trusting its own user only matters for testing."""
    return {0, os.geteuid()}


def trusted_gids() -> set[int]:
    return {0, os.getegid()}


def _with_ancestors(path: str) -> list[str]:
    path = os.path.abspath(path)
    chain = [path]
    while True:
        parent = os.path.dirname(path)
        if parent == path:
            return chain
        chain.append(parent)
        path = parent


def write_problems(path: str) -> list[str]:
    """Reasons why someone other than a trusted user could replace or modify
    `path`. Checks the file and every directory above it, for both the path as
    given and the path with symbolic links resolved. Empty when it is safe."""
    uids = trusted_uids()
    problems: list[str] = []
    seen: set[str] = set()
    for p in _with_ancestors(path) + _with_ancestors(os.path.realpath(path)):
        if p in seen:
            continue
        seen.add(p)
        try:
            st = os.stat(p)
        except OSError as e:
            problems.append(f"{p}: {e.strerror or e}")
            continue
        if st.st_uid not in uids:
            problems.append(f"{p} is owned by uid {st.st_uid}, not root")
        if st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            # A world-writable directory with the sticky bit (such as /tmp) is
            # acceptable: others cannot rename or remove entries they do not own.
            if stat.S_ISDIR(st.st_mode) and st.st_mode & stat.S_ISVTX:
                continue
            problems.append(f"{p} is writable by group or others")
    return problems


def read_problems(path: str) -> list[str]:
    """Reasons why users other than the trusted ones could read `path`."""
    try:
        st = os.stat(path)
    except OSError as e:
        return [f"{path}: {e.strerror or e}"]
    problems = []
    if st.st_mode & stat.S_IROTH:
        problems.append(f"{path} is readable by others")
    if st.st_mode & stat.S_IRGRP and st.st_gid not in trusted_gids():
        problems.append(f"{path} is readable by group {st.st_gid}")
    return problems


def executable_problems(path: str) -> list[str]:
    try:
        st = os.stat(path)
    except OSError as e:
        return [f"{path}: {e.strerror or e}"]
    if not stat.S_ISREG(st.st_mode):
        return [f"{path} is not a regular file"]
    if not os.access(path, os.X_OK):
        return [f"{path} is not executable"]
    return []
