# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH
"""Shared stdlib-only helpers for retro's scripts.

Imported via ``sys.path`` (with ``scripts/`` inserted), never run as a command.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

#: Event types that log what the harness sent to the API, not the conversation.
REQUEST_LOG_TYPES = frozenset({"api-request", "api-request-blob"})


def is_request_log(ev: dict[str, Any]) -> bool:
    """True when *ev* is an API request log entry rather than conversation."""
    # `type` can be any JSON value; an unhashable one is simply not a log type.
    kind = ev.get("type")
    return isinstance(kind, str) and kind in REQUEST_LOG_TYPES


# Turns that carry the "user" role but were not typed by a human: harness
# task/system notifications, scheduled-wakeup re-fired prompts, slash-command
# expansions, teammate messages, and compaction-continuation banners.
SYNTHETIC_USER_MARKERS: tuple[str, ...] = (
    "<task-notification>",
    "[SYSTEM NOTIFICATION",
    "<system-reminder>",
    "<command-message>",
    "<teammate-message",
    "<agent-message",
    "This session is being continued from a previous conversation",
)


def is_synthetic_user_text(text: str) -> bool:
    """True when the leading portion of *text* carries a harness-authored marker."""
    head = text.lstrip()[:400]
    return any(marker in head for marker in SYNTHETIC_USER_MARKERS)


def result_text(
    block: dict[str, Any], sep: str = " ", *, strict_text: bool = False
) -> str:
    """Flatten a ``tool_result`` block's ``content`` to text.

    With ``strict_text=True`` (used by ``derive-session-scope.py``), only dict
    parts carrying a string ``text`` field are joined and other content values
    yield ``""``. Otherwise list items fall back to ``str(item)`` and non-list
    values are converted via ``str(...)``.
    """
    if strict_text:
        content = block.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return sep.join(
                part["text"]
                for part in content
                if isinstance(part, dict) and isinstance(part.get("text"), str)
            )
        return ""
    content = block.get("content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return sep.join(
            str(item.get("text", "")) if isinstance(item, dict) else str(item)
            for item in content
        )
    return str(content)


def parse_iso_utc(value: Any) -> datetime | None:
    """Parse an ISO 8601 string into a UTC-aware datetime, or None.

    Naive timestamps are treated as UTC so comparing them against ``Z`` or
    offset-aware timestamps never raises ``TypeError``.
    """
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return stamp if stamp.tzinfo is not None else stamp.replace(tzinfo=UTC)


# Variables that choose the repository ahead of `-C`: set by a git hook or by
# the caller's shell, they would make every probe answer for that repository.
GIT_LOCATION_VARS = frozenset(
    {
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_COMMON_DIR",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
    }
)


def clean_git_env(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Copy *environ* (default ``os.environ``) without git repository overrides."""
    source = os.environ if environ is None else environ
    return {k: v for k, v in source.items() if k not in GIT_LOCATION_VARS}


def git_lines(directory: str | Path, *args: str, timeout: int = 10) -> list[str] | None:
    """The output lines of one ``git -C <directory>`` command, or None."""
    try:
        out = subprocess.run(
            ["git", "-C", str(directory), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,  # a directory outside any repository is an ordinary answer
            env=clean_git_env(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.split("\n") if out.returncode == 0 else None


def bare_project(directory: Path, is_bare: Callable[[Path], bool]) -> Path | None:
    """Nearest directory at or above *directory* holding a bare ``.bare`` repo."""
    for candidate in (directory, *directory.parents):
        bare = candidate / ".bare"
        if bare.is_dir() and is_bare(bare):
            return candidate
    return None


def normalize_flag_values(argv: Sequence[str], flags: Collection[str]) -> list[str]:
    """Rewrite ``--flag -value`` to ``--flag=-value`` before ``argparse`` runs.

    Claude project slugs begin with ``-`` (e.g. ``-home-user-repo``), which
    ``argparse`` treats as an option flag unless joined with ``=``. Long options
    (``--...``), ``-h``, and arguments after ``--`` are left untouched.
    """
    out: list[str] = []
    i = 0
    stop = False
    while i < len(argv):
        tok = argv[i]
        if stop:
            out.append(tok)
            i += 1
            continue
        if tok == "--":
            stop = True
            out.append(tok)
            i += 1
            continue
        if (
            tok in flags
            and i + 1 < len(argv)
            and argv[i + 1].startswith("-")
            and not argv[i + 1].startswith("--")
            and argv[i + 1] != "-h"
        ):
            out.append(f"{tok}={argv[i + 1]}")
            i += 2
            continue
        out.append(tok)
        i += 1
    return out
