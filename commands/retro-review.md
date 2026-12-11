---
# SPDX-License-Identifier: CC-BY-SA-4.0
# SPDX-FileCopyrightText: Lufox Digital GmbH
description: "Review one session read-only and return findings with coverage gaps"
---

# /retro-review — Read-Only Session Review

Reviews the selected session and returns findings. It writes nothing: no
proposals are materialized, no memory is drained, no PR is opened. The full
procedure, including the host-specific transcript choices, is in
`${CLAUDE_PLUGIN_ROOT}/skills/retro/references/review-command.md`.

## Usage

```
/retro-review                     Review the current session
/retro-review <thread id>         Review a named T3 thread
```

## Steps

1. **Select the session** by an explicit id, `T3CODE_THREAD_ID`, or the current
   provider session id. Confirm the transcript by a verbatim phrase the user
   typed, never by mtime.
2. **Choose the transcript source**, first that works. Under T3 Code: T3 Code
   activity, which covers every provider T3 runs, Pi and Muse included, then
   the provider's native transcript. Elsewhere: the host's native transcript
   (Claude JSONL, Codex rollout, opencode session, Antigravity ACP log).
   Record each refusal on the way.
3. **Run the native scripts unchanged**: `detect-mechanical.py` with the
   gated signal set for a non-Claude source (`friction-catalog.md` §
   Source-host coverage) and `collect-review-findings.py` with any PR or issue
   URLs the session is linked to. Then the LLM enrichment, skill discovery and
   classification of `commands/retro.md` Phases 2–7.
4. **Report** the source, the findings with evidence and destination, and the
   coverage gaps. A gap is unknown, never clean.

Stay read-only: propose destinations, do not write them.
