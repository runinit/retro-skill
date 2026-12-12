# ADR-012: One host registry gates signals per host

**Status:** Proposed
**Date:** 2026-12-11
**Touches:** `skills/retro/scripts/host_registry.py`, `skills/retro/scripts/detect-mechanical.py`, `skills/retro/scripts/find-org-skills.py`

## Context

Schicht A has signals that assume what Claude Code records: A5 (Claude tool
names), A10 (`<command-name>` reminder expansions), A11 (the Read/Bash split and
`bypassPermissions`), A18 (Bash-only permission prefixes), A21 (Claude's memory
store) and C6 (reads `~/.claude/CLAUDE.md`, counts Claude hook denials). On
another host they cannot fire correctly, and a clean result on one of them
would read as a clean bill of health.

The non-Claude set existed only as prose, restated in `friction-catalog.md`,
`workflow.md` and `review-command.md`, while `detect-mechanical.py --signals`
defaulted to *all* signals. Any invocation that forgot to pass the set silently
ran the Claude-only signals. Host detection was likewise inline in
`find-org-skills.py` (`CODEX_THREAD_ID`, `T3CODE_THREAD_ID`) with no test.

## Decision

`skills/retro/scripts/host_registry.py` is the single table of hosts. It holds
the host ids, `CLAUDE_ONLY_SIGNALS`, `DEFAULT_SIGNALS`, per-host environment
markers and native reader names, plus `signals_for()`, `skipped_for()` and
`detect_host()`.

`detect-mechanical.py` gains `--host <id>`: it runs the host's signal set and
names the skipped signals in its report. `--signals` still wins, and no `--host`
keeps every signal, so existing callers are unchanged. The docs keep the
rationale and point at the registry; `tests/test_signal_copies.py` checks that
the catalog's documented block is the registry's tuple, that every A signal is
gated or runs everywhere, and that the docs name the registry.

## Ruled out

- Keeping the list in prose only: three copies already drifted, and the script
  could not see them.
- Making `--host` required: the detector is also run on converted transcripts
  by tests and by callers that only want `--signals`; a required flag would
  break them for no gain.
- A YAML/JSON data file: the scripts already import sibling Python modules
  through `sibling_loader` (`mask-secrets.py`), so a module needs no new
  parser or dependency.

## Consequences

- A new host or a changed signal set is one edit, and the test fails if the
  catalog copy is not updated with it.
- The report now carries `host`, `signals_run`, and `signals_skipped` with its
  reason when a host is named, so a reader can tell a clean result from a
  skipped one.
- `find-org-skills.py` resolves its host through `detect_host()` with the same
  precedence as before; `tests/test_find_org_skills.py` covers it.
