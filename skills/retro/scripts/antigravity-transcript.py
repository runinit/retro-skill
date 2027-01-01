#!/usr/bin/env -S uv run --script
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH
#
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

"""Render an Antigravity ACP transcript.jsonl as the Claude-shaped JSONL retro reads.

    uv run antigravity-transcript.py --transcript-file transcript.jsonl \\
        --match "a phrase the user typed" > session.jsonl

Antigravity ACP sessions write step-indexed records (`USER_INPUT`, `PLANNER_RESPONSE`,
`GENERIC`, `CHECKPOINT`, `SYSTEM_MESSAGE`) under `<brain>/<session-id>/.system_generated/logs/`.
`detect-mechanical.py`, `derive-session-scope.py` (used by `collect-review-findings.py`),
and `collect-session-metrics.py` read the Claude envelope or call `normalize_events`
from this adapter automatically when an Antigravity ACP file is supplied.

Measured on sessions written by Antigravity CLI (`agy`, language server 1.5.25,
November 2026) and checked with `agy` 1.5.29; a redacted excerpt of a real
session is in `tests/fixtures/antigravity/`. In `transcript.jsonl` every tool
argument is a JSON-encoded string and long fields are cut with a
`<truncated N bytes>` marker; `transcript_full.jsonl` holds the same rows
whole, with raw argument values. A result starts with its `Created At` and
`Completed At` lines, often twice, and a shell result reports
`Command exited with code N.`
"""

from __future__ import annotations

import argparse
import functools
import json
import re
import sys
from pathlib import Path
from typing import Any

# The tests or siblings may load this script by path without scripts/ on sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from sibling_loader import load_sibling


@functools.cache
def _opencode():
    return load_sibling(__file__, "opencode-transcript.py")


@functools.cache
def _t3code():
    return load_sibling(__file__, "t3code-transcript.py")


@functools.cache
def _metrics():
    return load_sibling(__file__, "collect-session-metrics.py")


ANTIGRAVITY_ROW_TYPES = frozenset(
    {"USER_INPUT", "PLANNER_RESPONSE", "GENERIC", "CHECKPOINT", "SYSTEM_MESSAGE"}
)
ERROR_STATUSES = frozenset({"ERROR", "INVALID", "CANCELED", "CANCELLED", "FAILED"})
CMD_EXIT_CODE = re.compile(r"^Command exited with code (-?\d+)\.?\s*$", re.MULTILINE)
CREATED_COMPLETED_PREFIX = re.compile(r"\A(?:(?:Created|Completed) At:[^\n]*\n)*")
T3_DELEGATE_TOOL = re.compile(r"^mcp_t3-code(?:_[A-Za-z0-9_-]+)?_delegate_task$")


def is_antigravity_rows(rows: list[dict[str, Any]]) -> bool:
    """True when rows come from an Antigravity ACP transcript rather than Claude/Codex."""
    has_ag = False
    for row in rows:
        if not isinstance(row, dict):
            continue
        kind = row.get("type")
        if not isinstance(kind, str):
            continue
        if kind in ("user", "assistant", "response_item"):
            return False
        if kind in ANTIGRAVITY_ROW_TYPES and isinstance(row.get("step_index"), int):
            has_ag = True
    return has_ag


def _decode_value(value: Any) -> Any:
    """Decode Antigravity's JSON-string-encoded argument values when cleanly parseable."""
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped:
        return value
    try:
        decoded = json.loads(stripped)
        return decoded
    except json.JSONDecodeError:
        return value


def _decode_args(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    return {k: _decode_value(v) for k, v in raw.items()}


def _hydrate_truncated_rows(
    rows: list[dict[str, Any]], source_path: Path | None
) -> list[dict[str, Any]]:
    """Replace truncated rows using sibling `transcript_full.jsonl` when present."""
    if source_path is None or source_path.name == "transcript_full.jsonl":
        return rows
    needed = {
        row["step_index"]
        for row in rows
        if isinstance(row, dict)
        and isinstance(row.get("step_index"), int)
        and row.get("truncated_fields")
    }
    if not needed:
        return rows
    full_path = source_path.with_name("transcript_full.jsonl")
    if not full_path.is_file():
        return rows
    full_by_step: dict[int, dict[str, Any]] = {}
    with full_path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and obj.get("step_index") in needed:
                full_by_step[obj["step_index"]] = obj
    if not full_by_step:
        return rows
    return [
        full_by_step.get(row.get("step_index"), row) if isinstance(row, dict) else row
        for row in rows
    ]


def _extract_human_text(raw: Any) -> str:
    """The user's own words; the wrapper format is the one T3 Code writes."""
    return _t3code()._human_text(raw)


def _parse_int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _map_tool_call(tc: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Map an Antigravity ACP tool call into Claude's tool vocabulary."""
    raw_name = str(tc.get("name") or "")
    args = _decode_args(tc.get("args"))

    if raw_name == "run_command":
        cmd = args.get("CommandLine")
        mapped: dict[str, Any] = {"command": str(cmd) if cmd is not None else ""}
        if "toolSummary" in args:
            mapped["description"] = args["toolSummary"]
        return "Bash", mapped

    if raw_name == "read_file":
        mapped = {}
        if "Path" in args:
            mapped["file_path"] = str(args["Path"])
        start = _parse_int(args.get("StartLine"))
        end = _parse_int(args.get("EndLine"))
        if start is not None:
            mapped["offset"] = start
            if end is not None and end >= start:
                mapped["limit"] = end - start + 1
        return "Read", mapped

    if raw_name == "edit_file":
        mapped = {}
        if "Path" in args:
            mapped["file_path"] = str(args["Path"])
        edits = args.get("Edits")
        if isinstance(edits, list) and edits:
            first = edits[0] if isinstance(edits[0], dict) else {}
            if "Target" in first:
                mapped["old_string"] = str(first["Target"])
            if "Replacement" in first:
                mapped["new_string"] = str(first["Replacement"])
            mapped["edits"] = edits
        else:
            if "Target" in args:
                mapped["old_string"] = str(args["Target"])
            if "Replacement" in args:
                mapped["new_string"] = str(args["Replacement"])
        return "Edit", mapped

    if raw_name == "write_file":
        mapped = {}
        if "Path" in args:
            mapped["file_path"] = str(args["Path"])
        if "Content" in args:
            mapped["content"] = str(args["Content"])
        return "Write", mapped

    if raw_name in ("invoke_subagent", "swarm") or T3_DELEGATE_TOOL.fullmatch(raw_name):
        mapped = dict(args)
        prompt = args.get("Prompt") or args.get("task") or args.get("brief")
        if prompt is not None:
            mapped["prompt"] = str(prompt)
        return "Agent", mapped

    if raw_name == "search_web":
        mapped = dict(args)
        if "query" in args:
            mapped["query"] = str(args["query"])
        return "WebSearch", mapped

    return raw_name, args


def _strip_generic_header(text: str) -> str:
    stripped = CREATED_COMPLETED_PREFIX.sub("", text, count=1)
    return stripped.strip()


def _parse_generic_result(
    tool_id: str, tool_name: str, row: dict[str, Any]
) -> dict[str, Any] | None:
    """Convert one GENERIC row into a Claude `tool_result`, or None if still running."""
    status = str(row.get("status") or "").upper()
    if status == "RUNNING":
        return None
    raw_content = row.get("content")
    text = _strip_generic_header(raw_content) if isinstance(raw_content, str) else ""
    is_error = status in ERROR_STATUSES
    if not is_error and tool_name == "Bash":
        match = CMD_EXIT_CODE.search(text)
        if match:
            try:
                is_error = int(match.group(1)) != 0
            except ValueError:
                pass
    return _opencode()._tool_result(tool_id, text, is_error)


def _session_id_from_path(source_path: Path | None) -> str | None:
    if source_path is None:
        return None
    # Typical path: .../brain/<uuid>/.system_generated/logs/transcript.jsonl
    parts = source_path.resolve().parts
    for idx, part in enumerate(parts):
        if part == "brain" and idx + 1 < len(parts):
            return parts[idx + 1]
    return None


def _collect_metrics(
    rows: list[dict[str, Any]], source_path: Path | None
) -> dict[str, Any]:
    metrics = _metrics()
    stamps = [
        stamp
        for row in rows
        if isinstance(row, dict)
        and (stamp := metrics._time(row.get("created_at"))) is not None
    ]
    start, end = (min(stamps), max(stamps)) if stamps else (None, None)
    models: set[str] = set()
    by_step: dict[int, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("type") != "PLANNER_RESPONSE":
            continue
        model = row.get("model")
        if isinstance(model, str) and model:
            models.add(model)
        step = row.get("step_index")
        if isinstance(step, int):
            by_step[step] = row

    counts: dict[str, int | None] = dict.fromkeys(metrics.COUNTS)
    if by_step:
        in_vals = [metrics._count(r.get("input_tokens")) for r in by_step.values()]
        cache_vals = [
            metrics._count(r.get("cache_read_tokens")) for r in by_step.values()
        ]
        out_vals = [metrics._count(r.get("output_tokens")) for r in by_step.values()]
        if all(v is not None for v in in_vals):
            counts["input_tokens"] = sum(v for v in in_vals if v is not None)
        if all(v is not None for v in cache_vals):
            counts["cached_input_tokens"] = sum(v for v in cache_vals if v is not None)
        if all(v is not None for v in out_vals):
            counts["output_tokens"] = sum(v for v in out_vals if v is not None)
        known_parts = [
            value
            for k in ("input_tokens", "cached_input_tokens", "output_tokens")
            if (value := counts[k]) is not None
        ]
        if known_parts and len(known_parts) == 3:
            counts["total_tokens"] = sum(known_parts)
        has_usage = any(v is not None for v in counts.values())
        usage = (
            {
                "status": "actual",
                "basis": "deduplicated_messages",
                "reason": None,
                "counts": counts,
                "input_includes_cached": False,
            }
            if has_usage
            else metrics._unknown("no supported usage values in PLANNER_RESPONSE")
        )
    else:
        usage = metrics._unknown("no PLANNER_RESPONSE records")

    return {
        "schema_version": 1,
        "timing": {
            "observed_start": start.isoformat() if start else None,
            "observed_end": end.isoformat() if end else None,
            "observed_span_seconds": (
                (end - start).total_seconds() if start and end else None
            ),
            "active_seconds": None,
            "human_wait_seconds": None,
            "time_to_accepted_result_seconds": None,
        },
        "usage": usage,
        "cost": None,
        "quality": None,
        "provenance": {
            "runtime": "antigravity",
            "runtime_version": None,
            "session_id": _session_id_from_path(source_path),
            "execution": {
                "reported_models": sorted(models),
                "exact_model_version": None,
            },
            "retro_reviewer": None,
            "eval_executor": None,
            "eval_judge": None,
            "loaded_skills": None,
            "tool_environment": None,
            "eval_version": None,
        },
        "coverage": {
            "records_read": len(rows),
            "complete_session": None,
            "stages": {
                "task": None,
                "retro": None,
                "implementation": None,
                "verification": None,
                "delegation": None,
                "maintenance": None,
                "human_rework": None,
            },
        },
    }


def normalize_events(
    rows: list[dict[str, Any]],
    source_path: Path | None = None,
    token: str | None = None,
) -> list[dict[str, Any]]:
    """Convert Antigravity ACP transcript rows into Claude-shaped event dicts."""
    rows = _hydrate_truncated_rows(rows, source_path)
    events: list[dict[str, Any]] = []
    human_seen: list[str] = []
    calls_seen = 0
    rendered_calls = 0

    idx = 0
    n = len(rows)
    while idx < n:
        row = rows[idx]
        if not isinstance(row, dict):
            idx += 1
            continue
        kind = row.get("type")
        if not isinstance(kind, str):
            kind = None
        step = row.get("step_index")
        timestamp = row.get("created_at")

        if kind == "USER_INPUT":
            text = _extract_human_text(row.get("content"))
            is_meta = not bool(text)
            if not is_meta:
                human_seen.append(_t3code()._typed_text(row.get("content")))
            events.append(
                {
                    "type": "user",
                    "isMeta": is_meta,
                    "timestamp": timestamp,
                    "uuid": f"ag-user-{step}" if step is not None else None,
                    "message": {
                        "role": "user",
                        "content": [{"type": "text", "text": text}] if text else [],
                    },
                }
            )
            idx += 1
            continue

        if kind == "PLANNER_RESPONSE":
            blocks: list[dict[str, Any]] = []
            text_reply = row.get("content")
            if isinstance(text_reply, str) and text_reply.strip():
                blocks.append({"type": "text", "text": text_reply.strip()})

            tool_calls = row.get("tool_calls")
            pending: list[tuple[str, str]] = []
            if isinstance(tool_calls, list):
                for pos, tc in enumerate(tool_calls):
                    if not isinstance(tc, dict):
                        continue
                    calls_seen += 1
                    name, tool_input = _map_tool_call(tc)
                    tool_id = f"ag-call-{step}-{pos}"
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": tool_id,
                            "name": name,
                            "input": tool_input,
                        }
                    )
                    pending.append((tool_id, name))
                    rendered_calls += 1

            if blocks:
                msg: dict[str, Any] = {
                    "id": f"ag-msg-{step}" if step is not None else None,
                    "role": "assistant",
                    "content": blocks,
                }
                model = row.get("model")
                if isinstance(model, str) and model:
                    msg["model"] = model
                events.append(
                    {
                        "type": "assistant",
                        "timestamp": timestamp,
                        "uuid": msg["id"],
                        "message": msg,
                    }
                )

            # Pair sequentially with immediately following GENERIC rows (skipping
            # interleaved SYSTEM_MESSAGE notifications until the next turn row).
            j = idx + 1
            generic_rows: list[dict[str, Any]] = []
            while j < n and isinstance(rows[j], dict):
                next_kind = rows[j].get("type")
                if isinstance(next_kind, str) and next_kind in (
                    "GENERIC",
                    "SYSTEM_MESSAGE",
                ):
                    if next_kind == "GENERIC":
                        generic_rows.append(rows[j])
                    j += 1
                else:
                    break

            for pos, (tool_id, tool_name) in enumerate(pending):
                if pos >= len(generic_rows):
                    break
                gen_row = generic_rows[pos]
                block = _parse_generic_result(tool_id, tool_name, gen_row)
                if block is not None:
                    events.append(
                        {
                            "type": "user",
                            "isMeta": True,
                            "timestamp": gen_row.get("created_at") or timestamp,
                            "uuid": (
                                f"ag-res-{gen_row.get('step_index')}"
                                if gen_row.get("step_index") is not None
                                else None
                            ),
                            "message": {"role": "user", "content": [block]},
                        }
                    )

            idx = j
            continue

        idx += 1

    if not events:
        raise ValueError("no Antigravity ACP conversation events found")
    if calls_seen and not rendered_calls:
        raise ValueError(f"{calls_seen} tool calls, none rendered")
    if token and not any(token in text for text in human_seen):
        raise ValueError(f"no human user message contains {token!r}")

    events[0]["retro_metrics"] = _collect_metrics(rows, source_path)
    return events


def render(
    rows: list[dict[str, Any]],
    token: str | None = None,
    source_path: Path | None = None,
) -> list[str]:
    events = normalize_events(rows, source_path=source_path, token=token)
    return [json.dumps(event, ensure_ascii=False) for event in events]


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="antigravity-transcript",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--transcript-file", required=True, type=Path)
    parser.add_argument("--match", help="literal phrase in a human user message")
    args = parser.parse_args()
    try:
        with args.transcript_file.open(encoding="utf-8", errors="replace") as fh:
            rows = [json.loads(line) for line in fh if line.strip()]
        lines = render(rows, token=args.match, source_path=args.transcript_file)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        parser.exit(2, f"antigravity-transcript: {error}\n")
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:
        reconfigure(encoding="utf-8", errors="backslashreplace")
    for line in lines:
        print(line)


if __name__ == "__main__":
    main()
