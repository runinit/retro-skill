<!-- SPDX-License-Identifier: CC-BY-SA-4.0 -->
<!-- SPDX-FileCopyrightText: Lufox Digital GmbH -->

# Review Command — `/retro-review` (read-only)

Reviews one session and returns findings. It writes nothing: no proposals are
materialized, no memory is drained, no PR is opened. Use it when the work is
finished but not yet reviewed, or when a session ran on a host where the other
modes' writes are not set up.

It is the Sweep's Phases 1, 1b, 2 and 4–7 with two host-neutral additions: a
**session-selection** step and a **transcript-source** choice. Everything else
is the existing pipeline, run unchanged.

## Step 1: Select the session

The thread under review is named, in order of preference:

1. an explicit id in the invocation (`/retro-review <thread id>`);
2. the current T3 thread id (`T3CODE_THREAD_ID`), when running under T3 Code;
3. the current provider session id (`CODEX_THREAD_ID`, `CLAUDE_SESSION_ID`).

The selected transcript is confirmed **by content**, never by mtime or path:
a verbatim phrase the user typed must occur in a human message.

**A T3 thread keeps its identity.** Its native transcript is the one T3 bound
to it, never a file found by the phrase alone, which could be another session
that quotes it. List the bindings first:

```bash
uv run "${CLAUDE_SKILL_DIR}/scripts/t3code-transcript.py" \
  --db ~/.t3/userdata/statev2.sqlite --thread "$THREAD" --native-refs
```

Each entry names the `driver` and the provider's own `native_id`. A thread
that ran several providers lists each, in run order: review each part, or name
the parts left out. Then confirm that file by the phrase. If no binding names a
file, or the file fails the check, the native source refuses with that reason;
it never falls back to a sweep.

**Outside T3**, the current provider session id names the file; when the host
exports none, sweep the native session directories newest-first and take the
first file that carries the token (see `workflow.md` § Shared pipeline). An
empty candidate list means the path or host is wrong; an empty match means the
token is.

## Step 2: Choose the transcript source

Try these in order and keep the first that works. Print the choice and why, so
the report is reproducible.

**Under T3 Code** (`T3CODE_THREAD_ID` is set, or the id names a T3 thread), T3's
activity store comes first: it holds the thread whatever provider ran it, with
the same selection and child links for each. The native reader of the thread's
provider follows as the fallback:

| Priority | Source | How |
|---|---|---|
| 1 | T3 Code activity | `t3code-transcript.py --db ~/.t3/userdata/statev2.sqlite --thread <id> --match <token>` |
| 2 | The provider's native transcript | the file its `--native-refs` entry names, read as in the table below |

The `native_id` of each driver names its file:

| `driver` | Native file |
|---|---|
| `claudeAgent` | `~/.claude/projects/*/<native_id>.jsonl` |
| `codex` | `~/.codex/sessions/**/rollout-*-<native_id>.jsonl` |
| `opencode` | the session `<native_id>` (`opencode-transcript.py --session`) |
| `antigravity` | `~/.gemini/antigravity-cli/brain/<native_id>/.system_generated/logs/transcript.jsonl`; a thread T3 ran over ACP may have none |
| `pi` | `<native_id>` is the session file itself; no reader yet |
| `muse`, `acpRegistry` | no native reader; T3 activity is the only source |

**Outside T3 Code**, read the host's own transcript:

| Host | Source | How |
|---|---|---|
| Claude Code | Native Claude Code transcript | the session JSONL under `~/.claude/projects/<slug>/` |
| Codex | Native Codex rollout | `codex-transcript.py --transcript-file <rollout> --match <token>` (explicit content-verified conversion; `detect-mechanical.py` and `collect-review-findings.py` also auto-normalize native rollouts directly) |
| opencode | Native opencode session | `opencode-transcript.py --match <token> --session <id>` |
| Antigravity | Native Antigravity ACP log | `antigravity-transcript.py --transcript-file <transcript.jsonl> --match <token>` |
| Pi, Muse | none yet | not reviewable outside T3 Code; say so instead of guessing |

The T3 item is a projection of what the provider recorded and can omit what T3
does not model (Codex exit codes and full output, ACP JSON tool input). When a
finding depends on such a detail, or the T3 source reports a coverage gap, read
the native transcript as well and name both sources. A source that refuses (no
matching human message, no rendered tool call) falls through to the next one
with its reason recorded.

## Step 3: Run the native scripts unchanged

```bash
# The host's signal set: see friction-catalog.md § Source-host coverage.
uv run ${CLAUDE_SKILL_DIR}/scripts/detect-mechanical.py \
  --transcript-file "$TF" --host "$HOST" --output-format json

# Review threads and tracker feedback on the session's PRs/MRs and issues.
uv run ${CLAUDE_SKILL_DIR}/scripts/collect-review-findings.py \
  --transcript-file "$TF" [--ref <PR or issue URL> ...] [--feedback-file <json>] \
  --output-format json
```

`HOST` is the source's host id (`claude`, `codex`, `opencode`, `antigravity`,
`t3`, `pi`, `muse`; `host_registry.py`). For a non-Claude source it runs

```
A1,A2,A3,A4,A6,A7,A8,A9,A12,A13,A14,A15,A16,A17,A19,A20
```

and names the skipped signals in the report; a Claude Code transcript runs the
full set. When `--host` is omitted, `detect-mechanical.py` auto-infers it from
auto-detected non-Claude native transcripts or embedded
`retro_metrics.provenance.runtime`; explicit `--host "$HOST"` and `--signals`
still override for a targeted review. On a
repeat review in one session, add `--scan-since <time of the
previous review>` to both scripts.

**Child threads (T3).** A T3 thread's subagents run in threads of their own,
not in its transcript; the transcript shows each as a `subagent` system event,
and both scripts list them in `child_threads_not_read`. In multi-provider
threads, spawning agents from different providers keeps each provider's native
log separate while T3 records uniform turn items and child threads; even when
reading a native Antigravity, Claude, or Codex parent transcript directly,
`delegate_task` child threads surface in `child_threads_not_read`, and a
combined multi-runtime transcript infers `host: "t3"` to gate Claude-only
signals. List them with
`--children`, then convert and pre-pass each child that `has_activity`, exactly
as the main thread (Step 2, then this step), and repeat for its own children:

```bash
uv run "${CLAUDE_SKILL_DIR}/scripts/t3code-transcript.py" \
  --db ~/.t3/userdata/statev2.sqlite --thread "$THREAD" --children
```

A child's `prompt` is the brief it started from, which B24 (brief gap) compares
with what the child did. A child whose status is `failed`, `interrupted` or
`cancelled` did not finish its work: say so, with the cause its own thread
records (a `provider_error` event names a usage limit or a provider failure).
A `provider_error` event in any thread is evidence for the LLM phases; no tool
signal counts it.

Then continue with the LLM phases: read the pre-pass JSON before scanning the
transcript yourself (Phase 2 of `commands/retro.md`), discover skills
(`find-org-skills.py`, which auto-detects the host via `host_registry.py`: `t3`
under `T3CODE_THREAD_ID`, `codex`, `antigravity`, or `claude`), and
classify each finding with `classification-heuristic.md` into the seven
destinations (Phase 5).

## Step 4: Report

Return a short report and nothing else:

- **Source:** thread id and the transcript source chosen in Step 2 (and every
  source tried before it, with its refusal reason).
- **Findings:** the pre-pass findings and the LLM findings, each with its
  signal or class, its evidence (turn number or quoted line) and its proposed
  destination with one line of Why.
- **Coverage:** the signals that ran and those skipped for lack of host
  evidence (Step 3), tool calls the adapter could not render, child
  transcripts and T3 child threads not read (with the reason: no activity in
  T3, refused, left out), and `UNRESOLVED`/`NOT READ` forge lines. A gap is
  reported as unknown, never as clean.

## Host invocation

| Host | Invocation |
|---|---|
| Claude Code | `/retro:retro-review` |
| Codex | `$retro` and ask for a read-only review |
| Pi | `/skill:retro` and ask for a read-only review |
| Antigravity CLI, OpenCode, Muse CLI | ask it to use the `retro` skill for a read-only review |

Claude Code loads the plugin command `commands/retro-review.md`. The other
hosts have no plugin commands; they load the `retro` skill, whose mode list
points the review here. None of them needs a T3 UI to run, but under T3 the
thread id and child links come from the session for free.
