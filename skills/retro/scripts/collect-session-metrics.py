#!/usr/bin/env -S uv run --script
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH
#
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

"""Report observed time, usage and provenance without inventing missing data.

Supports Codex cumulative token_count snapshots and Claude message.usage.
The Codex shape was measured in 0.166.0-alpha.5.1; tests retain redacted snapshots.
An observed transcript span is neither active work time nor time to acceptance.
No pricing lookup, model call or source modification is performed.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import sys
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# The tests or siblings may load this script by path without scripts/ on sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from sibling_loader import load_sibling

COUNTS = (
    "input_tokens",
    "cached_input_tokens",
    "cache_write_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
    "total_tokens",
)


_TRIMMED_ROW_TYPES = frozenset(
    {
        "user",
        "progress",
        "system",
        "file-history-snapshot",
        "response_item",
        "api-request",
        "api-request-blob",
    }
)


def _trim_row(row: dict[str, Any]) -> dict[str, Any]:
    """Drop bulky unused fields from standard Claude/Codex rows."""
    if "retro_metrics" in row:
        return row
    row_type = row.get("type")
    if row_type == "assistant" and isinstance(row.get("message"), dict):
        message = row["message"]
        trimmed_message = {
            k: message[k] for k in ("id", "model", "usage") if k in message
        }
        return {
            **{k: row[k] for k in ("type", "timestamp") if k in row},
            "message": trimmed_message,
        }
    if row_type in _TRIMMED_ROW_TYPES:
        return {k: row[k] for k in ("type", "timestamp") if k in row}
    if row_type == "event_msg":
        payload = row.get("payload")
        if isinstance(payload, dict) and payload.get("type") == "token_count":
            return row
        return {k: row[k] for k in ("type", "timestamp") if k in row}
    return row


def _read_transcript_stream(path: Path) -> tuple[list[dict[str, Any]], str]:
    """Stream a JSONL transcript, hashing raw bytes and trimming bulky fields."""
    hasher = hashlib.sha256()
    rows: list[dict[str, Any]] = []
    # S8707: explicit caller-selected local transcript, read-only at
    # caller privilege. Transcripts intentionally live outside cwd;
    # no content-derived path is opened. See docs/SECURITY-ASSURANCE.md.
    with path.open("rb") as fh:  # NOSONAR
        for raw_line in fh:
            hasher.update(raw_line)
            line = raw_line.decode("utf-8", errors="replace")
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict):
                raise ValueError(f"no transcript objects: {path}")  # noqa: TRY004
            rows.append(_trim_row(row))
    if not rows:
        raise ValueError(f"no transcript objects: {path}")
    return rows, hasher.hexdigest()


def _time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.astimezone(UTC) if stamp.tzinfo else None
    except ValueError:
        return None


def _count(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _unknown(reason: str) -> dict[str, Any]:
    return {
        "status": "unknown",
        "basis": None,
        "reason": reason,
        "counts": dict.fromkeys(COUNTS),
        "input_includes_cached": None,
    }


def _usage(rows: list[dict[str, Any]]) -> dict[str, Any]:
    snapshots, messages = [], {}
    anonymous_usage = False
    for row in rows:
        payload = row.get("payload", {})
        if (
            row.get("type") == "event_msg"
            and isinstance(payload, dict)
            and payload.get("type") == "token_count"
        ):
            info = payload.get("info")
            total = info.get("total_token_usage") if isinstance(info, dict) else None
            if isinstance(total, dict):
                snapshots.append({key: _count(total.get(key)) for key in COUNTS})
        message = row.get("message", {})
        if row.get("type") == "assistant" and isinstance(message, dict):
            usage = message.get("usage")
            if isinstance(usage, dict):
                identity = message.get("id")
                if isinstance(identity, str) and identity:
                    # Streaming updates share the API message id. Later usage
                    # replaces the earlier snapshot; it is not another request.
                    messages[identity] = usage
                else:
                    anonymous_usage = True
    if snapshots:
        # A truncated session may start above zero: preserve the recorded total,
        # without claiming it is usage of only the visible excerpt. A reset or
        # missing final component must not silently preserve an earlier value.
        previous = {}
        for snapshot in snapshots:
            for key, value in snapshot.items():
                if value is None:
                    continue
                if key in previous and value < previous[key]:
                    return _unknown(
                        "cumulative counter decreased; scope/reset unresolved"
                    )
                previous[key] = value
        if all(value is None for value in snapshots[-1].values()):
            return _unknown("no supported values in the final cumulative snapshot")
        return {
            "status": "actual",
            "basis": "cumulative_snapshot",
            "reason": None,
            "counts": snapshots[-1],
            "input_includes_cached": True,
        }
    if anonymous_usage:
        return _unknown("message usage lacks a stable message id")
    if messages:
        mapping = {
            "input_tokens": "input_tokens",
            "output_tokens": "output_tokens",
            "cached_input_tokens": "cache_read_input_tokens",
            "cache_write_input_tokens": "cache_creation_input_tokens",
        }
        counts: dict[str, int | None] = dict.fromkeys(COUNTS)
        for target, source in mapping.items():
            values = [_count(message.get(source)) for message in messages.values()]
            known = [v for v in values if v is not None]
            counts[target] = sum(known) if len(known) == len(values) else None
        parts = [counts[key] for key in mapping]
        known = [v for v in parts if v is not None]
        counts["total_tokens"] = sum(known) if len(known) == len(parts) else None
        if all(value is None for value in counts.values()):
            return _unknown("no supported values in message usage")
        return {
            "status": "actual",
            "basis": "deduplicated_messages",
            "reason": None,
            "counts": counts,
            "input_includes_cached": False,
        }
    return _unknown("no supported usage records")


def _embedded_summary(value: Any) -> dict[str, Any]:
    """Validate retained adapter data before treating it as normalized metrics."""

    def invalid() -> None:
        raise ValueError("invalid embedded metrics summary")

    if not isinstance(value, dict) or type(value.get("schema_version")) is not int:
        invalid()
    if value["schema_version"] != 1 or any(
        not isinstance(value.get(field), dict)
        for field in ("timing", "usage", "provenance", "coverage")
    ):
        invalid()
    usage, timing = value["usage"], value["timing"]
    counts = usage.get("counts")
    if (
        usage.get("status") not in ("actual", "unknown")
        or "input_includes_cached" not in usage
        or not isinstance(counts, dict)
        or any(key not in counts for key in COUNTS)
        or any(v is not None and _count(v) is None for v in counts.values())
        or (
            usage.get("input_includes_cached") is not None
            and type(usage["input_includes_cached"]) is not bool
        )
    ):
        invalid()
    if usage["status"] == "actual" and all(v is None for v in counts.values()):
        invalid()
    if usage["status"] == "unknown" and any(v is not None for v in counts.values()):
        invalid()
    for field in ("observed_start", "observed_end"):
        if field not in timing or (
            timing[field] is not None and _time(timing[field]) is None
        ):
            invalid()
    start, end = (_time(timing[field]) for field in ("observed_start", "observed_end"))
    if (start is None) != (end is None) or (
        start is not None and end is not None and end < start
    ):
        invalid()
    for field in (
        "observed_span_seconds",
        "active_seconds",
        "human_wait_seconds",
        "time_to_accepted_result_seconds",
    ):
        duration = timing.get(field)
        if duration is not None and (
            type(duration) not in (int, float)
            or not math.isfinite(duration)
            or duration < 0
        ):
            invalid()
    if "session_id" not in value["provenance"] or (
        value["provenance"]["session_id"] is not None
        and not isinstance(value["provenance"]["session_id"], str)
    ):
        invalid()
    return copy.deepcopy(value)


def build_summary(
    stamps: list[datetime],
    usage: dict[str, Any],
    *,
    runtime: str | None,
    records_read: int,
    session_id: str | None = None,
    runtime_version: str | None = None,
    reported_models: Iterable[str] = (),
    tool_environment: str | None = None,
) -> dict[str, Any]:
    """Build the canonical schema-v1 metrics summary from normalized fields."""
    start, end = (min(stamps), max(stamps)) if stamps else (None, None)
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
            "runtime": runtime,
            "runtime_version": runtime_version,
            "session_id": session_id,
            "execution": {
                "reported_models": sorted(reported_models),
                "exact_model_version": None,
            },
            "retro_reviewer": None,
            "eval_executor": None,
            "eval_judge": None,
            "loaded_skills": None,
            "tool_environment": tool_environment,
            "eval_version": None,
        },
        "coverage": {
            "records_read": records_read,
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


def collect(
    rows: list[dict[str, Any]], source_path: Path | None = None
) -> dict[str, Any]:
    """Normalize one transcript; unknown facts stay null, not inferred."""
    rows = [row for row in rows if isinstance(row, dict)]
    # The adapter retains this exact summary on an ordinary message event.
    embedded = [row["retro_metrics"] for row in rows if "retro_metrics" in row]
    if embedded:
        if len(embedded) != 1:
            raise ValueError("multiple embedded metrics summaries; scope unresolved")
        return _embedded_summary(embedded[0])
    antigravity = load_sibling(__file__, "antigravity-transcript.py")
    if antigravity.is_antigravity_rows(rows):
        return antigravity._collect_metrics(rows, source_path)
    t3code = load_sibling(__file__, "t3code-transcript.py")
    if t3code.is_t3_rows(rows):
        return t3code._collect_metrics(rows)
    stamps = [
        stamp for row in rows if (stamp := _time(row.get("timestamp"))) is not None
    ]
    models, runtime, version, session_id = set(), None, None, None
    for row in rows:
        payload = row.get("payload", {})
        message = row.get("message", {})
        if isinstance(payload, dict):
            if row.get("type") == "session_meta":
                runtime, version, session_id = (
                    "codex",
                    payload.get("cli_version"),
                    payload.get("id"),
                )
            if row.get("type") == "turn_context" and isinstance(
                payload.get("model"), str
            ):
                models.add(payload["model"])
        if (
            row.get("type") == "assistant"
            and isinstance(message, dict)
            and isinstance(message.get("model"), str)
        ):
            models.add(message["model"])
    return build_summary(
        stamps,
        _usage(rows),
        runtime=runtime,
        records_read=len(rows),
        session_id=session_id,
        runtime_version=version,
        reported_models=models,
    )


def combine(reports: list[dict[str, Any]], subagent_usage: str) -> dict[str, Any]:
    """Union observed intervals; aggregate usage only with explicit containment."""
    intervals = sorted(
        (start, end)
        for report in reports
        if (start := _time(report["timing"]["observed_start"])) is not None
        and (end := _time(report["timing"]["observed_end"])) is not None
    )
    union, previous_end = 0.0, None
    for start, end in intervals:
        lower = max(start, previous_end) if previous_end else start
        union += max(0.0, (end - lower).total_seconds())
        previous_end = max(previous_end, end) if previous_end else end
    if len(reports) == 1 or subagent_usage == "included":
        usage = reports[0]["usage"]
    elif subagent_usage == "excluded":
        # Different input/cache semantics cannot safely be combined by field.
        semantics = {report["usage"]["input_includes_cached"] for report in reports}
        if len(semantics) != 1 or None in semantics:
            usage = _unknown("mixed or unknown usage semantics")
        else:
            counts = {}
            for key in COUNTS:
                values = [report["usage"]["counts"][key] for report in reports]
                counts[key] = (
                    sum(values) if all(v is not None for v in values) else None
                )
            if all(v is None for v in counts.values()):
                usage = _unknown("no common usage counters across transcripts")
            else:
                usage = {
                    "status": "actual",
                    "basis": "disjoint_transcripts",
                    "reason": None,
                    "counts": counts,
                    "input_includes_cached": semantics.pop(),
                }
    else:
        usage = _unknown("parent/subagent counter containment unknown")
    return {
        "schema_version": 1,
        "reports": reports,
        "subagent_usage": subagent_usage,
        "observed_interval_union_seconds": union if intervals else None,
        "timing_coverage": "all" if len(intervals) == len(reports) else "partial",
        "usage": usage,
        "cost": None,
        "quality": None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transcript-file", type=Path, required=True)
    parser.add_argument("--subagent-transcript", type=Path, action="append", default=[])
    parser.add_argument(
        "--subagent-usage",
        choices=("included", "excluded", "unknown"),
        default="unknown",
        help="Does the parent counter already include the supplied children?",
    )
    parser.add_argument(
        "--output-format",
        choices=("json",),
        default="json",
        help="Output format (JSON only; accepted for CLI parity with other retro scripts).",
    )
    args = parser.parse_args()
    reports = []
    try:
        seen, digests, session_ids = set(), set(), set()
        for path in [args.transcript_file, *args.subagent_transcript]:
            identity = path.resolve()
            if identity in seen:
                raise ValueError(f"transcript supplied twice: {path}")
            seen.add(identity)
            rows, digest = _read_transcript_stream(path)
            if digest in digests:
                raise ValueError(f"copied transcript supplied twice: {path}")
            digests.add(digest)
            report = collect(rows, source_path=path)
            session_id = report["provenance"]["session_id"]
            if isinstance(session_id, str) and session_id:
                if session_id in session_ids:
                    raise ValueError(f"session supplied twice: {path}")
                session_ids.add(session_id)
            report["source"] = {"path": str(path), "sha256": digest}
            reports.append(report)
    except (OSError, ValueError) as error:
        parser.exit(2, f"collect-session-metrics: {error}\n")
    output = reports[0] if len(reports) == 1 else combine(reports, args.subagent_usage)
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
