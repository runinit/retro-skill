<!-- SPDX-License-Identifier: CC-BY-SA-4.0 -->
<!-- SPDX-FileCopyrightText: Lufox Digital GmbH -->

# T3 Code activity live check

Checked on Linux on 2026-12-11 with T3 Code `v0.1.16-nightly.20261211.6055`,
reading the live state database. One recent thread per provider, each started
by a person (a thread a delegating agent started has no human message and is
refused by `--match`, as it should be). The first check, on 2026-12-10 with
`v0.1.16-nightly.20261210.6030`, read one Codex and ACP thread; its totals did
not add up and it ran the Claude-only signals, so it was replaced by this one.

## How

```sh
uv run skills/retro/scripts/t3code-transcript.py \
  --db ~/.t3/userdata/statev2.sqlite --thread <thread id> \
  --match "<a phrase the user typed>" > session.jsonl
uv run skills/retro/scripts/detect-mechanical.py --transcript-file session.jsonl \
  --signals A1,A2,A3,A4,A6,A7,A8,A9,A12,A13,A14,A15,A16,A17,A19,A20 --output-format json
uv run skills/retro/scripts/t3code-transcript.py \
  --db ~/.t3/userdata/statev2.sqlite --thread <thread id> --native-refs
```

`--thread` selects the thread: the database holds every thread, and only that
thread's rows of `orchestration_v2_projection_turn_items` are read. `--match`
then confirms the selection against the thread's human messages only, never an
assistant message or tool output; it cannot select a different thread.

## Result

Each total below is the sum of its parts, counted by the script that ran the
check. "Findings" is the gated set of `friction-catalog.md` § Source-host
coverage; "all signals" adds the Claude-only ones for comparison.

| Thread ran | Turn items | Tool uses paired | Findings (gated) | All signals | Native refs |
|---|---|---|---|---|---|
| Codex, then Muse | 72 | 44 | 23: A1 1, A2 1, A3 15, A4 1, A7 2, A9 1, A12 1, A19 1 | 25 | codex, muse (strong) |
| Antigravity, then an ACP registry provider | 309 | 159 | 48: A1 9, A2 1, A3 21, A4 1, A7 1, A9 9, A12 1, A16 1, A19 4 | 80 | antigravity, acpRegistry (strong) |
| Pi | 80 | 47 | 20: A1 2, A3 13, A4 1, A9 3, A19 1 | 36 | pi (strong) |
| opencode | 268 | 131 | 96: A1 2, A2 1, A3 79, A4 1, A9 11, A13 2 | 100 | opencode (strong) |
| Claude Code | 288 | 130 | 32: A1 8, A2 1, A3 9, A4 1, A9 6, A12 1, A13 2, A16 1, A19 3 | 45 | claudeAgent (strong) |

Every thread reported `coverage.status: supported`. The gap between the two
finding columns is what the Claude-only signals (A5, A11, A18 and the others)
would have added from evidence T3 does not record in Claude's vocabulary; the
gated run leaves them out and names them as skipped.

## Item types

Read as conversation: `user_message`, `assistant_message`,
`command_execution`, `dynamic_tool`, `web_search`, `file_change`. Read as
`system` events, seen by a reader and counted by no tool signal: `subagent`
(a child run, with its child thread, title, status, driver, origin and brief)
and `error` (a failed provider call, with its class, code and message).
Skipped: `reasoning` (model thinking, not what the thread said) and every type
the adapter does not know, among them `file_search`, `checkpoint`, `handoff`,
`system_notice`, `notification`, `thread_created` and `secret_request`.

A `subagent` item is not a tool call: in the database on 2026-12-11, 5,123 of
5,928 were started by T3's `delegate_task` and 805 by the provider itself, and
a thread that delegated through T3 shows one `delegate_task` call per child
(9 and 9, 8 and 8 in the threads checked), so counting the item as a call
would count each delegation twice. A child is a T3 thread of its own:
`--children` lists them, and the 9 children of one checked thread all had
activity to read. One of them had failed; its own thread's `error` item named
the cause (`provider.free-limit`, a usage limit), which the adapter had
dropped before.

A reply that quotes earlier text is a `user_message` holding a
`t3-citation://` link: the quote and the user's own words (`comment`) sit in
its query string. 372 user messages in the database on 2026-12-11 had one,
and a thread whose only message was a quote reply was refused by `--match`
with the words the user had typed. The adapter now renders the quote as `>`
lines followed by the comment, and matches only the comment.

## Per-provider coverage

| Provider | Native id | Input | Output | Exit code | Notes |
|---|---|---|---|---|---|
| Codex | strong | yes | yes | yes | shell lines are reduced to their command; full output |
| ACP registry, Antigravity | strong | JSON | JSON or object | no | a running item has no result and is not counted |
| Claude Code, opencode | strong | yes | yes | when recorded | the native transcript keeps more; read it through `--native-refs` |
| Pi, Muse | strong | what T3 records | what T3 records | when recorded | no native reader yet; the T3 item is the transcript |

### Pi and Muse: is a native reader needed?

Measured 2026-12-11 against the native stores on this machine
(`~/.pi/agent/sessions/`, 1367 session files; `~/.local/share/muse/sessions/`,
`session.jsonl` per session). ADR-011 says a reader is added only when the T3
feed is measured to lose evidence a review needs.

One Pi thread was read both ways (T3 `0bccc65c…`, native
`01a14b95…`): T3 rendered the same 5 user messages and 96 shell calls as the
native file (plus the MCP calls), with tool output intact. The native file has
two block types T3 does not render: `thinking` (71 blocks in that session) and
`image` (3). Neither costs a signal: the detector reads no reasoning or image
block, and no catalog signal consumes them. Muse's wrapper (`retained_frame`
with nested `record_json`) has no native path in the registry, so T3 is its
only source today.

Result: no review-relevant evidence is lost, so no Pi/Muse reader is built now.
Re-measure when a signal starts to need reasoning or images, or when a T3
thread is missing tool calls the native file has.

A provider that computes a tool argument inside a script may record no input
for that call; the call is still counted, and its input stays empty. Running
items are emitted without a result so they never count as successful calls.
