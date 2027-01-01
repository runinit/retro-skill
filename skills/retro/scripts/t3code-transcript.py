#!/usr/bin/env -S uv run --script
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH
#
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Render T3 Code thread activity as the Claude-shaped JSONL retro reads.

    uv run t3code-transcript.py --transcript-file activity.jsonl \\
        --match "a phrase the user typed" > session.jsonl
    uv run t3code-transcript.py --db ~/.t3/userdata/statev2.sqlite \\
        --thread <thread id> > session.jsonl
    uv run t3code-transcript.py --db ~/.t3/userdata/statev2.sqlite \\
        --thread <thread id> --native-refs

WHY THIS EXISTS. T3 Code runs several agent providers (Claude Code, Codex,
OpenCode, Antigravity, Pi, Muse) from one UI and keeps every thread in one
store. The providers' native logs stay the richest source where they exist;
this adapter covers what T3 itself recorded, which is the only transcript for
a thread whose provider wrote none that retro can read (Pi and Muse today).

WHAT T3 RECORDS. A thread is a list of runs, and a run is a list of turn items
in ``orchestration_v2_projection_turn_items``: ``user_message`` and
``assistant_message`` carry text, ``command_execution`` carries a shell line
with its output and exit code, ``dynamic_tool`` carries an MCP or native tool
call with its input and output, ``web_search`` and ``file_change`` carry what
their names say, plus ``reasoning`` items that hold model thinking rather than
conversation. Each payload also names the provider's own item (``nativeItemRef``)
and the run it belongs to. ``orchestration_v2_projection_messages`` holds the
same conversation as plain messages; ``--db`` reads the turn items only.

MEASURED AGAINST T3 Code v0.1.16-nightly.20261210.6030 on Linux, reading the
state database of live threads run by Codex and by an ACP registry provider
(subquadratic), and re-checked on v0.1.16-nightly.20261211.6055 with one thread
per provider: Claude Code, Codex, opencode, Antigravity, ACP registry, Pi and
Muse (``docs/t3code-live-test.md``). Coverage differs by provider: Codex items carry a strong
native id, exit codes and full command output; ACP-provider items carry the
tool's JSON input and output. A running item has no result yet and is emitted
without one, and a provider that computes a tool argument inside a script may
record no input at all - neither is a successful call.

NATIVE SESSIONS. ``--native-refs`` prints, as JSON, the provider sessions
T3 bound to the thread (``orchestration_v2_projection_provider_threads``):
each with its driver and the provider's own id (``nativeThreadRef``), which
names the native transcript of that thread - a Claude Code session id, a Codex
rollout id, an opencode ``ses_`` id, an Antigravity brain id, a Pi session
file. A fallback to the native transcript follows these ids, so it reads the
same thread and never another session that happens to hold the phrase.

CHILDREN AND PROVIDER ERRORS. A ``subagent`` item records a child run: its
child thread (``childThreadId``), title, status, driver and whether T3 or the
provider started it (``origin``). An ``error`` item records a failed provider
call, such as a usage limit (``failure``: class, code, message). Neither is a
tool call - most subagents already appear as the ``delegate_task`` call that
started them, and counting the item too would count each delegation twice -
so both become ``system`` events (``subtype`` ``subagent`` or
``provider_error``) that a reader sees and no tool signal counts.
``--children`` lists the child threads as JSON; each is a T3 thread itself,
read with ``--thread <child_thread_id>`` like the main one.

QUOTE REPLIES. A reply that quotes earlier text is stored as a
``t3-citation://`` link whose query holds the quote (``text``) and the words
the user typed (``comment``). The rendered message shows the quote as ``>``
lines followed by the comment; ``--match`` and the human-text check read only
the typed words, so a phrase the assistant wrote and the user quoted is not
taken for the user's. The mechanical pre-pass drops ``>`` lines before A6, so
a quoted correction is not counted as one.

REFUSALS. Exit 2 when the file holds no T3 activity, when ``--match`` does not
occur in a human message, or when tool calls were seen and none rendered.
No input file is modified; the database is opened read-only.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import sqlite3
import sys
import urllib.parse
from pathlib import Path
from typing import Any

# The tests or siblings may load this script by path without scripts/ on sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from sibling_loader import load_sibling

#: Turn item types measured in the T3 store (v0.1.16-nightly.20261210.6030).
T3_ITEM_TYPES = frozenset(
    {
        "user_message",
        "assistant_message",
        "command_execution",
        "dynamic_tool",
        "web_search",
        "file_change",
    }
)
#: Types read for detection but not rendered as conversation.
T3_SKIP_TYPES = frozenset({"reasoning"})
#: Types that are not conversation but are evidence: rendered as `system` events.
T3_NOTE_TYPES = frozenset({"subagent", "error"})
#: Child statuses that mean the child did not finish its work.
CHILD_UNFINISHED = frozenset({"failed", "interrupted", "cancelled", "canceled"})
#: Statuses that mean the call failed.
ERROR_STATUSES = frozenset({"failed", "error", "cancelled", "canceled"})
#: Tool names that map onto Claude's vocabulary by meaning.
TOOL_NAMES = {
    "task": "Agent",
    "delegate_task": "Agent",
    "invoke_subagent": "Agent",
    "skill": "Skill",
    "shell": "Bash",
    "run_command": "Bash",
    "exec_command": "Bash",
    "read_file": "Read",
    "write_file": "Write",
    "edit_file": "Edit",
    "apply_patch": "Patch",
    "search_web": "WebSearch",
}
SHELL_FLAG = re.compile(
    r"^(?P<shell>\S*(?:bash|sh|zsh|fish|pwsh|powershell))\s+"
    r"(?:-[a-z]*c[a-z]*)\s+(?P<rest>[\s\S]*)$",
    re.IGNORECASE,
)


def is_t3_rows(rows: list[dict[str, Any]]) -> bool:
    """True when rows come from T3's activity store rather than Claude/Codex."""
    has_t3 = False
    for row in rows:
        if not isinstance(row, dict):
            continue
        kind = row.get("type")
        if isinstance(kind, str):
            if kind in ("user", "assistant", "response_item"):
                return False
            if "step_index" in row:
                # Antigravity ACP rows; its own adapter reads them.
                return False
            if kind in T3_ITEM_TYPES or kind in T3_SKIP_TYPES or kind in T3_NOTE_TYPES:
                if isinstance(row.get("runId"), str) or "threadId" in row:
                    has_t3 = True
                continue
        if _is_message_row(row):
            has_t3 = True
    return has_t3


def _is_message_row(row: dict[str, Any]) -> bool:
    """A row of the messages projection: role, text and a thread identity."""
    return (
        row.get("role") in ("user", "assistant")
        and isinstance(row.get("text"), str)
        and "message" not in row
        and ("threadId" in row or "runId" in row or "messageId" in row)
    )


def _enclosed(text: str, start_tag: str, end_tag: str) -> str | None:
    """The text between the first start tag and the next end tag, if both occur.

    Found with ``str.find``, not a regular expression: a lazy group between two
    whitespace runs backtracks quadratically on a long message with no end tag.
    """
    start = text.find(start_tag)
    if start < 0:
        return None
    start += len(start_tag)
    end = text.find(end_tag, start)
    if end < 0:
        return None
    return text[start:end].strip()


#: A reply that quotes an earlier message: ``[label](t3-citation://v1/...?text=
#: <quoted passage>&comment=<what the user wrote>&...)``. Negated classes only,
#: so the match stays linear.
T3_CITATION = re.compile(r"\[[^\]\n]*\]\((t3-citation://[^)\s]*)\)")


def _citation(link: str) -> tuple[str, str]:
    """The quoted passage and the user's comment of one citation link."""
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(link).query)
    return query.get("text", [""])[0].strip(), query.get("comment", [""])[0].strip()


def _quote_and_comment(match: re.Match[str]) -> str:
    quote, comment = _citation(match.group(1))
    quoted = "\n".join(f"> {line}" if line else ">" for line in quote.splitlines())
    return "\n\n".join(part for part in (quoted, comment) if part)


T3_FEEDBACK_LINE = "Use `t3_feedback` only when the user asks you to send T3 feedback."


def _strip_enclosed(text: str, start_tag: str, end_tag: str) -> tuple[str, bool]:
    """Remove every matched ``start_tag...end_tag`` span linearly.

    An unclosed start tag is left intact so prose mentioning a tag name is not
    truncated.
    """
    parts: list[str] = []
    cursor = 0
    removed = False
    while True:
        start = text.find(start_tag, cursor)
        if start < 0:
            break
        end = text.find(end_tag, start + len(start_tag))
        if end < 0:
            break
        parts.append(text[cursor:start])
        cursor = end + len(end_tag)
        removed = True
    if not removed:
        return text, False
    parts.append(text[cursor:])
    return "".join(parts), True


def _unwrapped(raw: Any) -> str:
    """The message without the wrapper instructions or metadata.

    T3 and Antigravity wrap the message in ``<USER_REQUEST>``, sometimes with a
    nested ``<user_request>``; a message without its end tag is read whole.
    """
    if not isinstance(raw, str):
        return ""
    inner = _enclosed(raw, "<user_request>", "</user_request>")
    if inner is not None:
        return inner
    outer = _enclosed(raw, "<USER_REQUEST>", "</USER_REQUEST>")
    text = outer if outer is not None else raw
    text = text.split("<ADDITIONAL_METADATA>", 1)[0]
    text, stripped_runtime = _strip_enclosed(text, "<runtime_info>", "</runtime_info>")
    text, _ = _strip_enclosed(text, "<workspace_folders>", "</workspace_folders>")
    if stripped_runtime:
        text = "\n".join(line for line in text.splitlines() if line != T3_FEEDBACK_LINE)
    return text.strip()


def _human_text(raw: Any) -> str:
    """The user's message as a reader sees it: a citation link becomes the
    quoted passage (``>`` lines) followed by the user's comment on it."""
    return T3_CITATION.sub(_quote_and_comment, _unwrapped(raw)).strip()


def _typed_text(raw: Any) -> str:
    """Only what the user typed: a citation contributes its comment, never the
    quoted passage, which is the assistant's text. ``--match`` reads this."""
    return T3_CITATION.sub(
        lambda match: _citation(match.group(1))[1], _unwrapped(raw)
    ).strip()


def _command(text: Any) -> str:
    """The command inside a recorded shell line, quotes removed."""
    if isinstance(text, dict):
        for key in ("command", "cmd", "CommandLine", "input"):
            if key in text:
                return _command(text[key])
        return json.dumps(text)
    if not isinstance(text, str):
        return ""
    match = SHELL_FLAG.match(text.strip())
    if not match:
        return text.strip()
    rest = match.group("rest").strip()
    try:
        parts = shlex.split(rest)
    except ValueError:
        return rest
    return " ".join(parts) if parts else rest


def _tool_name(raw: str) -> str:
    """Map a provider tool name onto the name Claude gives the same tool."""
    name = raw.strip()
    lowered = name.lower()
    if lowered in TOOL_NAMES:
        return TOOL_NAMES[lowered]
    tail = re.split(r"[.:]", lowered)[-1]
    return TOOL_NAMES.get(tail, name)


def _text_of(value: Any) -> str:
    """Flatten a tool output - string, content parts or an object - to text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(part for item in value if (part := _text_of(item)))
    if isinstance(value, dict):
        for key in ("text", "content", "output", "stdout"):
            if key in value:
                return _text_of(value[key])
        if "error" in value:
            return _text_of(value["error"])
        return json.dumps(value, ensure_ascii=False)
    return json.dumps(value, ensure_ascii=False)


def _is_error(item: dict[str, Any], output: Any) -> bool:
    if str(item.get("status") or "").lower() in ERROR_STATUSES:
        return True
    code = item.get("exitCode")
    if isinstance(code, int) and not isinstance(code, bool):
        # A recorded exit code decides; output that merely starts with
        # "Error:" (a grep for it, a log line) is not a failure.
        return code != 0
    text = _text_of(output)
    return text.startswith(("tool call error", "Error:"))


def _call_id(item: dict[str, Any]) -> str:
    native = item.get("nativeItemRef")
    if isinstance(native, dict) and isinstance(native.get("nativeId"), str):
        return native["nativeId"]
    return str(item.get("id") or "")


def _pos_int(value: Any) -> int | None:
    if type(value) is int and value > 0:
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.isdigit():
            parsed = int(stripped)
            return parsed if parsed > 0 else None
    return None


def _tool_input(item: dict[str, Any], name: str) -> dict[str, Any]:
    raw = item.get("input")
    if name == "Bash":
        return {"command": _command(raw)}
    if isinstance(raw, dict):
        if name in ("Read", "Edit", "Write"):
            normalized = dict(raw)
            if not (
                isinstance(normalized.get("file_path"), str) and normalized["file_path"]
            ):
                for key in ("path", "Path"):
                    val = normalized.get(key)
                    if isinstance(val, str) and val:
                        normalized["file_path"] = val
                        break
            if name == "Read" and _pos_int(normalized.get("offset")) is None:
                start = _pos_int(normalized.get("StartLine"))
                if start is not None:
                    normalized["offset"] = start
                    end = _pos_int(normalized.get("EndLine"))
                    if (
                        _pos_int(normalized.get("limit")) is None
                        and end is not None
                        and end >= start
                    ):
                        normalized["limit"] = end - start + 1
            return normalized
        return raw
    if isinstance(raw, str) and raw:
        return {"input": raw}
    return {}


def _file_paths(text: str) -> list[str]:
    return [
        line.strip()
        for line in text.splitlines()
        if line.strip().startswith("/") and " " not in line.strip()
    ]


def _file_change_paths(item: dict[str, Any]) -> list[str]:
    paths: dict[str, None] = {}
    changes = item.get("changes")
    if isinstance(changes, list):
        for entry in changes:
            if not isinstance(entry, dict):
                continue
            for key in ("path", "fileName"):
                val = entry.get(key)
                if isinstance(val, str) and val.strip():
                    paths[val.strip()] = None
                    break
    file_name = item.get("fileName")
    if isinstance(file_name, str) and file_name.strip():
        paths[file_name.strip()] = None
    for path in _file_paths(_text_of(item.get("text"))):
        paths[path] = None
    return list(paths)


def _tool_use(item: dict[str, Any]) -> dict[str, Any] | None:
    """The Claude tool_use block for one T3 tool item, or None if not a call."""
    kind = item.get("type")
    if kind == "command_execution":
        name = "Bash"
    elif kind == "dynamic_tool":
        name = _tool_name(str(item.get("toolName") or "tool"))
    elif kind == "web_search":
        name = "WebSearch"
    elif kind == "file_change":
        name = "Patch"
    else:
        return None
    tool_input = _tool_input(item, name)
    if (
        kind == "web_search"
        and "query" not in tool_input
        and isinstance(item.get("query"), str)
    ):
        tool_input["query"] = item["query"]
    if kind == "file_change":
        tool_input = {"file_paths": _file_change_paths(item)}
    return {
        "type": "tool_use",
        "id": _call_id(item),
        "name": name,
        "input": tool_input,
    }


def _child(item: dict[str, Any]) -> dict[str, Any]:
    """What a ``subagent`` item says about its child run."""
    return {
        "child_thread_id": item.get("childThreadId"),
        "title": item.get("title"),
        "status": item.get("status"),
        "driver": item.get("driver"),
        "origin": item.get("origin"),
        # The brief the child started from (B24 compares it with the child).
        "prompt": item.get("prompt"),
    }


def _note(item: dict[str, Any]) -> dict[str, Any]:
    """A ``subagent`` or ``error`` item as a ``system`` event."""
    event: dict[str, Any] = {
        "type": "system",
        "timestamp": _timestamp(item),
        "uuid": item.get("id"),
        "isMeta": True,
    }
    if item.get("type") == "subagent":
        child = _child(item)
        status = str(child["status"] or "unknown")
        event["subtype"] = "subagent"
        event["level"] = "error" if status.lower() in CHILD_UNFINISHED else "info"
        event["content"] = (
            f"Subagent {status}: {child['title'] or 'untitled'}"
            f" ({child['driver'] or 'unknown driver'},"
            f" child thread {child['child_thread_id'] or 'unknown'})"
        )
        event["retro_child"] = child
        return event
    raw_failure = item.get("failure")
    failure: dict[str, Any] = raw_failure if isinstance(raw_failure, dict) else {}
    event["subtype"] = "provider_error"
    event["level"] = "error"
    event["content"] = (
        f"Provider error {failure.get('code') or failure.get('class') or ''}:"
        f" {failure.get('message') or item.get('title') or 'no message'}"
    ).replace("  ", " ")
    event["retro_failure"] = {
        key: failure.get(key)
        for key in ("class", "code", "message", "retryable", "resetAt")
        if key in failure
    }
    return event


def children(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The child runs a thread's ``subagent`` items name, first seen first."""
    seen: dict[str, dict[str, Any]] = {}
    for item in _ordered([row for row in rows if isinstance(row, dict)]):
        if item.get("type") != "subagent":
            continue
        child = _child(item)
        key = child["child_thread_id"] or item.get("id") or str(len(seen))
        # A later item for the same child carries its newer status.
        seen[key] = {**seen.get(key, {}), **child}
    return list(seen.values())


def _timestamp(item: dict[str, Any]) -> Any:
    for key in ("startedAt", "updatedAt", "completedAt", "createdAt"):
        if item.get(key):
            return item[key]
    return None


def _ordered(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sort by T3's ordinal when every row has one; else keep file order."""
    if rows and all(
        isinstance(r.get("ordinal"), int) and not isinstance(r.get("ordinal"), bool)
        for r in rows
        if isinstance(r, dict)
    ):
        return sorted(rows, key=lambda r: r["ordinal"])
    return rows


def _collect_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    metrics = load_sibling(__file__, "collect-session-metrics.py")
    stamps = [
        stamp
        for row in rows
        if isinstance(row, dict)
        and (stamp := metrics._time(_timestamp(row))) is not None
    ]
    thread_ids = {
        row["threadId"]
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("threadId"), str)
    }
    providers = {
        row["nativeItemRef"]["driver"]
        for row in rows
        if isinstance(row, dict)
        and isinstance(row.get("nativeItemRef"), dict)
        and isinstance(row["nativeItemRef"].get("driver"), str)
    }
    return metrics.build_summary(
        stamps,
        metrics._unknown("T3 activity items carry no token usage"),
        runtime="t3code",
        records_read=len(rows),
        session_id=next(iter(thread_ids)) if len(thread_ids) == 1 else None,
        tool_environment=",".join(sorted(providers)) or None,
    )


def normalize_events(
    rows: list[dict[str, Any]],
    source_path: Path | None = None,
    token: str | None = None,
) -> list[dict[str, Any]]:
    """Convert T3 activity rows into Claude-shaped event dicts."""
    rows = _ordered([row for row in rows if isinstance(row, dict)])
    events: list[dict[str, Any]] = []
    human_seen: list[str] = []
    calls_seen = 0
    rendered_calls = 0

    for item in rows:
        kind = item.get("type")
        if not isinstance(kind, str):
            kind = None

        if _is_message_row(item) or kind in ("user_message", "assistant_message"):
            role = (
                item.get("role")
                if _is_message_row(item)
                else ("user" if kind == "user_message" else "assistant")
            )
            raw = item.get("text")
            text = (
                _human_text(raw)
                if role == "user"
                else (raw if isinstance(raw, str) else _text_of(raw))
            )
            is_meta = role == "user" and (
                item.get("createdBy") not in (None, "user") or not text
            )
            if role == "user" and not is_meta and text:
                human_seen.append(_typed_text(raw))
            message: dict[str, Any] = {
                "role": role,
                "content": [{"type": "text", "text": text}] if text else [],
            }
            if role == "assistant":
                message["id"] = item.get("messageId") or item.get("id")
            events.append(
                {
                    "type": role,
                    "isMeta": is_meta if role == "user" else None,
                    "timestamp": _timestamp(item),
                    "uuid": item.get("id"),
                    "message": message,
                }
            )
            continue

        if kind in T3_SKIP_TYPES:
            continue
        if kind in T3_NOTE_TYPES:
            events.append(_note(item))
            continue

        use = _tool_use(item)
        if use is None:
            continue
        calls_seen += 1
        rendered_calls += 1
        events.append(
            {
                "type": "assistant",
                "timestamp": _timestamp(item),
                "uuid": use["id"],
                "message": {
                    "id": item.get("messageId") or use["id"],
                    "role": "assistant",
                    "content": [use],
                },
            }
        )
        # A running item has no result yet; one is withheld so it is not
        # counted as a successful call.
        status = str(item.get("status") or "").lower()
        if status == "running":
            continue
        output = item.get("output")
        result = load_sibling(__file__, "opencode-transcript.py")._tool_result(
            use["id"], _text_of(output), _is_error(item, output)
        )
        if item.get("parentItemId") is not None:
            result["nested"] = True
        events.append(
            {
                "type": "user",
                "isMeta": True,
                "timestamp": _timestamp(item),
                "uuid": use["id"],
                "message": {"role": "user", "content": [result]},
            }
        )

    if not any(event["type"] in ("user", "assistant") for event in events):
        # Child and error notes alone are no conversation to review.
        raise ValueError("no T3 Code activity found")
    if calls_seen and not rendered_calls:
        raise ValueError(f"{calls_seen} tool calls, none rendered")
    if token and not any(token in text for text in human_seen):
        raise ValueError(f"no human user message contains {token!r}")

    events[0]["retro_metrics"] = _collect_metrics(rows)
    return events


def render(
    rows: list[dict[str, Any]],
    token: str | None = None,
    source_path: Path | None = None,
) -> list[str]:
    events = normalize_events(rows, source_path=source_path, token=token)
    return [json.dumps(event, ensure_ascii=False) for event in events]


def read_rows(
    transcript_file: Path | None, db: Path | None, thread: str | None
) -> list[dict[str, Any]]:
    if db is not None:
        return _rows_from_db(db, thread)
    assert transcript_file is not None
    rows: list[dict[str, Any]] = []
    with transcript_file.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                rows.append(row)
    return rows


def _connect(db: Path) -> sqlite3.Connection:
    """Open T3's database read-only: the server keeps it open, a reader must not write.

    ``as_uri`` percent-encodes the path, so a ``?``, ``#`` or ``%`` in it cannot
    end the file name and add or override URI parameters such as ``mode``.
    """
    if not db.is_file():
        raise ValueError(f"no T3 database at {db}")
    return sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)


def native_refs(db: Path, thread: str) -> list[dict[str, Any]]:
    """The provider sessions T3 bound to a thread, with the provider's own ids."""
    connection = _connect(db)
    try:
        query = (
            "select provider_thread_id, provider, first_run_ordinal,"
            " last_run_ordinal, payload_json"
            " from orchestration_v2_projection_provider_threads"
            " where thread_id = ? order by first_run_ordinal"
        )
        refs = []
        for provider_thread, provider, first, last, payload in connection.execute(
            query, (thread,)
        ):
            try:
                ref = json.loads(payload).get("nativeThreadRef") or {}
            except (json.JSONDecodeError, AttributeError):
                ref = {}
            refs.append(
                {
                    "provider_thread_id": provider_thread,
                    "driver": ref.get("driver") or provider,
                    "native_id": ref.get("nativeId"),
                    "strength": ref.get("strength"),
                    "first_run": first,
                    "last_run": last,
                }
            )
    finally:
        connection.close()
    if not refs:
        raise ValueError(f"no provider session bound to thread {thread!r}")
    return refs


def thread_children(db: Path, thread: str) -> list[dict[str, Any]]:
    """A thread's child runs, each marked by whether T3 holds its activity."""
    listed = children(_rows_from_db(db, thread))
    connection = _connect(db)
    try:
        for child in listed:
            child_id = child["child_thread_id"]
            child["has_activity"] = bool(
                child_id
                and connection.execute(
                    "select 1 from orchestration_v2_projection_turn_items"
                    " where thread_id = ? limit 1",
                    (child_id,),
                ).fetchone()
            )
    finally:
        connection.close()
    return listed


def _rows_from_db(db: Path, thread: str | None) -> list[dict[str, Any]]:
    """Turn items of one thread, read-only, from T3's state database."""
    if not thread:
        raise ValueError("--db needs --thread")
    connection = _connect(db)
    try:
        rows: list[dict[str, Any]] = []
        query = (
            "select payload_json from orchestration_v2_projection_turn_items"
            " where thread_id = ? order by ordinal"
        )
        for (payload,) in connection.execute(query, (thread,)):
            try:
                row = json.loads(payload)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                rows.append(row)
        if not rows:
            raise ValueError(f"no turn items for thread {thread!r}")
        return rows
    finally:
        connection.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="t3code-transcript",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--transcript-file", type=Path)
    parser.add_argument("--db", type=Path, help="T3 statev2.sqlite")
    parser.add_argument("--thread", help="T3 thread id, with --db")
    parser.add_argument("--match", help="literal phrase in a human user message")
    parser.add_argument(
        "--native-refs",
        action="store_true",
        help="print the thread's provider sessions and native ids, with --db",
    )
    parser.add_argument(
        "--children",
        action="store_true",
        help="print the child threads the thread's subagent items name",
    )
    args = parser.parse_args()
    if args.transcript_file is None and args.db is None:
        parser.error("give --transcript-file or --db")
    if args.native_refs:
        if args.db is None or not args.thread:
            parser.error("--native-refs needs --db and --thread")
        try:
            refs = native_refs(args.db, args.thread)
        except (OSError, ValueError, sqlite3.Error) as error:
            parser.exit(2, f"t3code-transcript: {error}\n")
        print(json.dumps(refs, indent=2))
        return
    if args.children:
        try:
            if args.db is not None:
                if not args.thread:
                    parser.error("--children with --db needs --thread")
                listed = thread_children(args.db, args.thread)
            else:
                listed = children(read_rows(args.transcript_file, None, None))
        except (OSError, ValueError, sqlite3.Error) as error:
            parser.exit(2, f"t3code-transcript: {error}\n")
        print(json.dumps(listed, indent=2, ensure_ascii=False))
        return
    try:
        rows = read_rows(args.transcript_file, args.db, args.thread)
        lines = render(rows, token=args.match, source_path=args.transcript_file)
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(2, f"t3code-transcript: {error}\n")
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:
        reconfigure(encoding="utf-8", errors="backslashreplace")
    for line in lines:
        print(line)


if __name__ == "__main__":
    main()
