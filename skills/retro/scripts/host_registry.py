#!/usr/bin/env -S uv run --script
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH
#
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""The hosts retro runs on and what each one can evidence.

One table instead of the copies that used to live in the docs and in
find-org-skills.py. Scripts in this directory are hyphenated, so they import
this module through sibling_loader (or, with the directory on sys.path, as
`host_registry`).

Signal gating: some Schicht-A signals assume what Claude Code records (its
tool names, `<command-name>` reminders, its memory store). On any other host
the detector runs DEFAULT_SIGNALS and reports the rest as skipped. A clean
result on a skipped signal is not a clean result.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

#: Host ids, in the order the docs list them.
HOSTS = (
    "claude",
    "codex",
    "opencode",
    "antigravity",
    "t3",
    "pi",
    "muse",
)

#: Signals that need Claude Code's own recording and are skipped elsewhere.
CLAUDE_ONLY_SIGNALS = ("A5", "A10", "A11", "A18", "A21", "C6")

#: Every A signal that runs on a non-Claude host. Every A signal is in exactly
#: one of this set and CLAUDE_ONLY_SIGNALS; friction-catalog.md § Source-host
#: coverage states the reason, this tuple is the source.
DEFAULT_SIGNALS = (
    "A1",
    "A2",
    "A3",
    "A4",
    "A6",
    "A7",
    "A8",
    "A9",
    "A12",
    "A13",
    "A14",
    "A15",
    "A16",
    "A17",
    "A19",
    "A20",
)

#: Environment variables a host exports per session, strongest marker first.
#: CODEX_HOME and GEMINI_HOME are deliberately absent: they are persistent user
#: variables and may be exported on a host running another agent.
ENV_MARKERS = {
    "claude": ("CLAUDE_SESSION_ID",),
    "codex": ("CODEX_THREAD_ID",),
    "antigravity": ("ANTIGRAVITY_CONVERSATION_ID", "ANTIGRAVITY_APP_DATA_DIR"),
    "t3": ("T3CODE_THREAD_ID",),
}

#: The native transcript reader of each host, or None when it has none here.
NATIVE_READERS = {
    "claude": None,
    "codex": "codex-transcript.py",
    "opencode": "opencode-transcript.py",
    "antigravity": "antigravity-transcript.py",
    "t3": "t3code-transcript.py",
    "pi": None,
    "muse": None,
}


#: Runtime labels emitted by adapters that differ from canonical host ids.
RUNTIME_ALIASES = {"t3code": "t3"}


def host_from_runtime(runtime: Any) -> str | None:
    """Map a provenance runtime label to a known host id, or None."""
    if not isinstance(runtime, str):
        return None
    normalized = runtime.strip().lower()
    mapped = RUNTIME_ALIASES.get(normalized, normalized)
    return mapped if mapped in HOSTS else None


def signals_for(host: str | None, available: tuple[str, ...]) -> tuple[str, ...]:
    """The signals to run on *host*, out of *available*.

    No host (or the Claude Code host) means every available signal: the
    caller states nothing about the source, so nothing is gated away.
    """
    if host is None or host == "claude":
        return available
    return tuple(signal for signal in available if signal in DEFAULT_SIGNALS)


def skipped_for(host: str | None, available: tuple[str, ...]) -> tuple[str, ...]:
    """The available signals not run on *host*, with the reason."""
    return tuple(
        signal for signal in available if signal not in signals_for(host, available)
    )


def detect_host(
    environ: Mapping[str, str],
    claude_home_given: bool = False,
    codex_home_given: bool = False,
) -> str:
    """The host of this session, as find-org-skills.py resolves it.

    An explicit Claude home wins, then an explicit Codex home, then a T3 Code
    session (before Codex and Antigravity so nested agents inside T3 resolve to
    t3), then Codex, then Antigravity, else Claude Code. CODEX_HOME and
    GEMINI_HOME as plain environment variables are no markers: they are
    persistent user variables and may be exported on a host running another
    agent.
    """
    if claude_home_given:
        return "claude"
    if codex_home_given:
        return "codex"
    for host in ("t3", "codex", "antigravity"):
        if any(environ.get(marker) for marker in ENV_MARKERS.get(host, ())):
            return host
    return "claude"
