# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH

"""Usage is evidence, with missing values and overlapping work kept explicit."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "skills/retro/scripts/collect-session-metrics.py"


def load():
    spec = importlib.util.spec_from_file_location("collect_session_metrics", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MetricsTest(unittest.TestCase):
    def setUp(self):
        self.metrics = load()

    def test_real_codex_snapshots_are_not_added_to_their_deltas(self):
        rows = [
            json.loads(line)
            for line in (ROOT / "tests/fixtures/codex/usage-0.166.0-alpha.5.1.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        report = self.metrics.collect(rows)
        self.assertEqual(report["usage"]["counts"]["total_tokens"], 65466)
        self.assertEqual(report["usage"]["counts"]["cached_input_tokens"], 42880)
        self.assertEqual(report["usage"]["basis"], "cumulative_snapshot")
        self.assertIsNone(report["cost"])

    def test_missing_is_not_zero_and_a_counter_reset_is_unknown(self):
        report = self.metrics.collect([{"type": "user", "message": {"content": "x"}}])
        self.assertIsNone(report["usage"]["counts"]["total_tokens"])
        self.assertIsNone(report["timing"]["observed_span_seconds"])
        rows = [
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {"total_token_usage": {"total_tokens": total}},
                },
            }
            for total in (100, 50)
        ]
        self.assertIsNone(self.metrics.collect(rows)["usage"]["counts"]["total_tokens"])

    def test_copied_transcript_cannot_be_counted_as_an_independent_child(self):
        with tempfile.TemporaryDirectory() as directory:
            parent, child = (
                Path(directory) / "parent.jsonl",
                Path(directory) / "child.jsonl",
            )
            content = (
                ROOT / "tests/fixtures/codex/usage-0.166.0-alpha.5.1.jsonl"
            ).read_bytes()
            parent.write_bytes(content)
            child.write_bytes(content)
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--transcript-file",
                    str(parent),
                    "--subagent-transcript",
                    str(child),
                    "--subagent-usage",
                    "excluded",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn("copied transcript supplied twice", result.stderr)

    def test_counter_reset_across_missing_component_is_unknown(self):
        rows = [
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {"total_token_usage": value},
                },
            }
            for value in ({"total_tokens": 100}, {}, {"total_tokens": 50})
        ]
        report = self.metrics.collect(rows)
        self.assertEqual(report["usage"]["status"], "unknown")
        self.assertIsNone(report["usage"]["counts"]["total_tokens"])

    def test_embedded_summary_preserves_valid_data_and_rejects_invalid_counters(self):
        report = self.metrics.collect([{"type": "user"}])
        self.assertEqual(self.metrics.collect([{"retro_metrics": report}]), report)
        report["usage"]["counts"]["total_tokens"] = -1
        with self.assertRaises(ValueError):
            self.metrics.collect([{"retro_metrics": report}])

    def test_malformed_embedded_summary_is_a_controlled_cli_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "invalid.jsonl"
            path.write_text('{"type":"user","retro_metrics":{}}\n', encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "--transcript-file", str(path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn("invalid embedded metrics", result.stderr)
            self.assertNotIn("Traceback", result.stderr)

    def test_missing_embedded_cache_semantics_cannot_crash_aggregation(self):
        report = self.metrics.collect([{"type": "user"}])
        del report["usage"]["input_includes_cached"]
        with tempfile.TemporaryDirectory() as directory:
            parent, child = (
                Path(directory) / "parent.jsonl",
                Path(directory) / "child.jsonl",
            )
            parent.write_text(
                json.dumps({"retro_metrics": report}) + "\n", encoding="utf-8"
            )
            child.write_text('{"type":"user"}\n', encoding="utf-8")
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--transcript-file",
                    str(parent),
                    "--subagent-transcript",
                    str(child),
                    "--subagent-usage",
                    "excluded",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn("invalid embedded metrics", result.stderr)
            self.assertNotIn("Traceback", result.stderr)

    def test_all_unknown_claude_usage_is_not_actual(self):
        report = self.metrics.collect(
            [{"type": "assistant", "message": {"id": "message-1", "usage": {}}}]
        )
        self.assertEqual(report["usage"]["status"], "unknown")

    def test_claude_message_updates_do_not_duplicate_usage(self):
        rows = [
            {
                "type": "assistant",
                "message": {
                    "id": "message-1",
                    "model": "sonnet",
                    "usage": {
                        "input_tokens": 10,
                        "output_tokens": count,
                        "cache_read_input_tokens": 2,
                        "cache_creation_input_tokens": 0,
                    },
                },
            }
            for count in (3, 5)
        ]
        report = self.metrics.collect(rows)
        self.assertEqual(report["usage"]["counts"]["output_tokens"], 5)
        self.assertEqual(report["usage"]["counts"]["total_tokens"], 17)
        self.assertEqual(
            report["provenance"]["execution"]["reported_models"], ["sonnet"]
        )
        self.assertIsNone(report["provenance"]["execution"]["exact_model_version"])

    def test_parallel_time_uses_union_and_unknown_overlap_does_not_sum_tokens(self):
        reports = [
            self.metrics.collect(
                [
                    {"timestamp": start, "type": "user"},
                    {"timestamp": end, "type": "user"},
                    {
                        "type": "event_msg",
                        "payload": {
                            "type": "token_count",
                            "info": {"total_token_usage": {"total_tokens": count}},
                        },
                    },
                ]
            )
            for start, end, count in [
                ("2026-11-03T08:00:00Z", "2026-11-03T08:00:10Z", 100),
                ("2026-11-03T08:00:05Z", "2026-11-03T08:00:15Z", 50),
            ]
        ]
        report = self.metrics.combine(reports, "unknown")
        self.assertEqual(report["observed_interval_union_seconds"], 15)
        self.assertIsNone(report["usage"]["counts"]["total_tokens"])
        self.assertEqual(
            self.metrics.combine(reports, "included")["usage"]["counts"][
                "total_tokens"
            ],
            100,
        )
        self.assertEqual(
            self.metrics.combine(reports, "excluded")["usage"]["counts"][
                "total_tokens"
            ],
            150,
        )

    def test_accepts_output_format_json_flag(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "session.jsonl"
            path.write_text(
                '{"type":"user","message":{"content":"hi"}}\n', encoding="utf-8"
            )
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--transcript-file",
                    str(path),
                    "--output-format",
                    "json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        parsed = json.loads(result.stdout)
        self.assertEqual(parsed["schema_version"], 1)

    def test_native_t3_rows_and_multi_provider_combine(self):
        t3_rows = [
            {
                "type": "user_message",
                "threadId": "thread-mp-1",
                "runId": "run-1",
                "startedAt": "2026-12-11T10:00:00Z",
                "text": "Run both providers",
                "nativeItemRef": {"driver": "claudeAgent", "nativeId": "c-1"},
            },
            {
                "type": "assistant_message",
                "threadId": "thread-mp-1",
                "runId": "run-2",
                "completedAt": "2026-12-11T10:00:20Z",
                "text": "Done",
                "nativeItemRef": {"driver": "codex", "nativeId": "x-1"},
            },
        ]
        t3_report = self.metrics.collect(t3_rows)
        self.assertEqual(t3_report["provenance"]["runtime"], "t3code")
        self.assertEqual(t3_report["provenance"]["session_id"], "thread-mp-1")
        self.assertEqual(
            t3_report["provenance"]["tool_environment"], "claudeAgent,codex"
        )
        self.assertEqual(t3_report["timing"]["observed_span_seconds"], 20.0)
        self.assertEqual(t3_report["usage"]["status"], "unknown")

        codex_report = self.metrics.collect(
            [
                {
                    "timestamp": "2026-12-11T10:00:10Z",
                    "type": "session_meta",
                    "payload": {"id": "codex-1", "cli_version": "0.166.0"},
                },
                {
                    "timestamp": "2026-12-11T10:00:30Z",
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "info": {"total_token_usage": {"total_tokens": 100}},
                    },
                },
            ]
        )
        combined = self.metrics.combine([t3_report, codex_report], "excluded")
        self.assertEqual(combined["observed_interval_union_seconds"], 30.0)
        self.assertEqual(combined["timing_coverage"], "all")
        self.assertEqual(combined["usage"]["status"], "unknown")
        self.assertEqual(
            [r["provenance"]["runtime"] for r in combined["reports"]],
            ["t3code", "codex"],
        )

    def test_build_summary_schema_and_validation(self):
        usage = self.metrics._unknown("none")
        empty = self.metrics.build_summary([], usage, runtime=None, records_read=0)
        self.assertEqual(
            empty,
            {
                "schema_version": 1,
                "timing": {
                    "observed_start": None,
                    "observed_end": None,
                    "observed_span_seconds": None,
                    "active_seconds": None,
                    "human_wait_seconds": None,
                    "time_to_accepted_result_seconds": None,
                },
                "usage": usage,
                "cost": None,
                "quality": None,
                "provenance": {
                    "runtime": None,
                    "runtime_version": None,
                    "session_id": None,
                    "execution": {
                        "reported_models": [],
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
                    "records_read": 0,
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
            },
        )
        self.assertEqual(self.metrics._embedded_summary(empty), empty)

        t1 = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
        t2 = datetime(2026, 12, 11, 10, 1, 15, tzinfo=UTC)
        populated = self.metrics.build_summary(
            [t2, t1],
            usage,
            runtime="t3code",
            records_read=4,
            session_id="sess-1",
            runtime_version="1.2.3",
            reported_models=(m for m in ("model-b", "model-a")),
            tool_environment="codex,pi",
        )
        self.assertEqual(populated["timing"]["observed_start"], t1.isoformat())
        self.assertEqual(populated["timing"]["observed_end"], t2.isoformat())
        self.assertEqual(populated["timing"]["observed_span_seconds"], 75.0)
        self.assertEqual(populated["provenance"]["runtime"], "t3code")
        self.assertEqual(populated["provenance"]["runtime_version"], "1.2.3")
        self.assertEqual(populated["provenance"]["session_id"], "sess-1")
        self.assertEqual(
            populated["provenance"]["execution"]["reported_models"],
            ["model-a", "model-b"],
        )
        self.assertEqual(populated["provenance"]["tool_environment"], "codex,pi")
        self.assertEqual(populated["coverage"]["records_read"], 4)
        self.assertEqual(self.metrics._embedded_summary(populated), populated)


if __name__ == "__main__":
    unittest.main()
