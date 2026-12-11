# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH

"""T3 Code activity conversion: real item shapes, wrapper stripping, pairing."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from transcript_helpers import ROOT, SCRIPTS, blocks, detect, load_script, read_jsonl

SCRIPT = SCRIPTS / "t3code-transcript.py"
#: Redacted items of real T3 threads (v0.1.16-nightly.20261210.6030): ids,
#: timestamps, statuses and output shapes as T3 wrote them; commands, paths
#: and prose replaced.
FIXTURES = ROOT / "tests" / "fixtures" / "t3"
adapter = load_script("t3code-transcript.py")
#: Only turn items of reasoning: T3 rows, but nothing the adapter can render.
REASONING_ONLY = '{"type": "reasoning", "threadId": "t", "runId": "r", "text": "x"}\n'


def fixture(name: str = "activity.jsonl") -> list[dict]:
    return read_jsonl(FIXTURES / name)


def make_db(path: Path, refs: list[dict] | None = None) -> Path:
    """A state database holding the fixture as thread-1, and its provider refs."""
    connection = sqlite3.connect(path)
    connection.execute(
        "create table orchestration_v2_projection_turn_items"
        " (thread_id text, ordinal integer, payload_json text)"
    )
    connection.execute(
        "create table orchestration_v2_projection_provider_threads"
        " (provider_thread_id text, thread_id text, provider text,"
        " first_run_ordinal integer, last_run_ordinal integer, payload_json text)"
    )
    for row in fixture():
        connection.execute(
            "insert into orchestration_v2_projection_turn_items values (?,?,?)",
            (row.get("threadId", "thread-1"), row.get("ordinal") or 0, json.dumps(row)),
        )
    for number, ref in enumerate(refs or [], start=1):
        connection.execute(
            "insert into orchestration_v2_projection_provider_threads"
            " values (?,?,?,?,?,?)",
            (
                f"provider-thread-{number}",
                "thread-1",
                ref["driver"],
                number,
                number,
                json.dumps({"nativeThreadRef": ref}),
            ),
        )
    connection.commit()
    connection.close()
    return path


class RealActivityTest(unittest.TestCase):
    def test_detection_is_specific_to_t3_rows(self) -> None:
        self.assertTrue(adapter.is_t3_rows(fixture()))
        self.assertFalse(adapter.is_t3_rows([{"type": "user", "message": {}}]))
        self.assertFalse(adapter.is_t3_rows([{"type": "USER_INPUT", "step_index": 1}]))
        self.assertFalse(adapter.is_t3_rows([]))

    def test_human_text_is_unwrapped_and_metadata_dropped(self) -> None:
        events = [json.loads(line) for line in adapter.render(fixture())]
        users = [
            e["message"]["content"][0]["text"]
            for e in events
            if e["type"] == "user" and not e.get("isMeta") and e["message"]["content"]
        ]
        self.assertEqual(
            users,
            [
                "Find the failing test and fix it.",
                "Actually, I meant the other test file.",
            ],
        )

    def test_unclosed_wrapper_is_read_whole_and_fast(self) -> None:
        # A lazy group between whitespace runs backtracked quadratically here.
        raw = "<USER_REQUEST>" + " " * 50_000 + "the request"
        started = time.perf_counter()
        self.assertEqual(adapter._human_text(raw), raw.strip())
        self.assertLess(time.perf_counter() - started, 0.5)
        nested = "<USER_REQUEST>\n wrap <user_request>\n the words \n</user_request>"
        self.assertEqual(adapter._human_text(nested + "</USER_REQUEST>"), "the words")
        self.assertEqual(
            adapter._human_text(
                "<USER_REQUEST> ask </USER_REQUEST><ADDITIONAL_METADATA>x"
            ),
            "ask",
        )

    def test_exit_code_zero_wins_over_error_text(self) -> None:
        item = {"status": "completed", "exitCode": 0}
        self.assertFalse(adapter._is_error(item, "Error: a line grep found"))
        self.assertTrue(adapter._is_error({"status": "completed", "exitCode": 1}, ""))
        self.assertTrue(adapter._is_error({"status": "failed", "exitCode": 0}, ""))
        self.assertTrue(adapter._is_error({"status": "completed"}, "Error: no code"))

    def test_shell_line_is_reduced_to_its_command(self) -> None:
        uses = blocks(adapter.render(fixture()), "tool_use")
        self.assertIn(
            {"command": "npm test -- --runInBand"}, [u["input"] for u in uses]
        )

    def test_exit_code_decides_the_error(self) -> None:
        lines = adapter.render(fixture())
        results = {r["tool_use_id"]: r for r in blocks(lines, "tool_result")}
        self.assertTrue(results["exec-1"]["is_error"])
        self.assertEqual(
            results["exec-1"]["content"].splitlines()[0], "FAIL src/app.test.ts"
        )
        self.assertFalse(results["exec-2"]["is_error"])

    def test_failed_status_is_an_error_with_the_masked_text(self) -> None:
        results = {
            r["tool_use_id"]: r
            for r in blocks(adapter.render(fixture()), "tool_result")
        }
        self.assertTrue(results["call-1"]["is_error"])
        self.assertIn("repository not tracked", results["call-1"]["content"])

    def test_a_running_call_gets_no_result(self) -> None:
        lines = adapter.render(fixture())
        self.assertIn("call-2", {u["id"] for u in blocks(lines, "tool_use")})
        self.assertNotIn(
            "call-2", {r["tool_use_id"] for r in blocks(lines, "tool_result")}
        )

    def test_reasoning_is_not_conversation(self) -> None:
        text = json.dumps([json.loads(line) for line in adapter.render(fixture())])
        self.assertNotIn("The sign operator is the likely cause.", text)

    def test_detector_accepts_the_output(self) -> None:
        report = detect(adapter.render(fixture()))
        self.assertEqual(report["coverage"]["status"], "supported")
        # The running call stays unpaired and is not counted as a call.
        self.assertEqual(report["tool_uses"], 3)
        self.assertIn("A1", [f["signal"] for f in report["findings"]])


class RefusalTest(unittest.TestCase):
    def test_no_activity_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "no T3 Code activity"):
            adapter.render([{"type": "reasoning", "text": "x"}])

    def test_match_ignores_assistant_messages(self) -> None:
        rows = [
            {"type": "user_message", "threadId": "t", "runId": "r", "text": "hi"},
            {
                "type": "assistant_message",
                "threadId": "t",
                "runId": "r",
                "text": "a phrase only the model wrote",
            },
        ]
        with self.assertRaisesRegex(ValueError, "no human user message"):
            adapter.render(rows, "a phrase only the model wrote")
        self.assertTrue(adapter.render(rows, "hi"))

    def test_detector_and_scope_report_the_refusal(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            session = Path(directory) / "activity.jsonl"
            session.write_text(REASONING_ONLY, encoding="utf-8")
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS / "detect-mechanical.py"),
                    "--transcript-file",
                    str(session),
                    "--output-format",
                    "json",
                ],
                capture_output=True,
                check=False,
            )
            coverage = json.loads(result.stdout)["coverage"]
            self.assertEqual(coverage["status"], "unsupported")
            self.assertIn(
                "t3code-transcript.py: no T3 Code activity", coverage["reason"]
            )
            scope = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS / "derive-session-scope.py"),
                    "--transcript-file",
                    str(session),
                ],
                capture_output=True,
                check=False,
            )
        self.assertEqual(scope.returncode, 2)
        self.assertIn(b"refused activity.jsonl", scope.stderr)

    def test_match_ignores_metadata_and_tool_output(self) -> None:
        with self.assertRaisesRegex(ValueError, "no human user message"):
            adapter.render(fixture(), "thread title: redacted")
        with self.assertRaisesRegex(ValueError, "no human user message"):
            adapter.render(fixture(), "expected 3, received 4")


class CommandLineTest(unittest.TestCase):
    def run_cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True,
            check=False,
        )

    def test_cli_reads_a_file(self) -> None:
        result = self.run_cli(
            "--transcript-file",
            str(FIXTURES / "activity.jsonl"),
            "--match",
            "Find the failing test",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.decode("utf-8").splitlines()
        self.assertEqual(detect(lines)["tool_uses"], 3)

    def test_cli_refusal_exits_2_with_the_reason(self) -> None:
        result = self.run_cli(
            "--transcript-file",
            str(FIXTURES / "activity.jsonl"),
            "--match",
            "a phrase nobody typed",
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"no human user message", result.stderr)

    def test_cli_reads_the_database_read_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db = make_db(Path(directory) / "state.sqlite")
            before = db.read_bytes(), db.stat().st_mtime_ns
            result = self.run_cli("--db", str(db), "--thread", "thread-1")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(db.read_bytes(), before[0])
            self.assertEqual(db.stat().st_mtime_ns, before[1])

    def test_uri_characters_in_the_path_stay_part_of_the_name(self) -> None:
        # Unescaped, "?" would end the file name and "#" would cut the URI.
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / "a?mode=rwc#b%20c"
            folder.mkdir()
            db = make_db(folder / "state.sqlite")
            before = sorted(p.name for p in Path(directory).iterdir())
            result = self.run_cli("--db", str(db), "--thread", "thread-1")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(sorted(p.name for p in Path(directory).iterdir()), before)

    def test_a_missing_database_is_refused_not_created(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "absent.sqlite"
            result = self.run_cli("--db", str(db), "--thread", "thread-1")
            self.assertEqual(result.returncode, 2)
            self.assertFalse(db.exists())

    def test_native_refs_name_the_provider_sessions_in_run_order(self) -> None:
        refs = [
            {"driver": "codex", "nativeId": "01a260e7-rollout", "strength": "strong"},
            {"driver": "muse", "nativeId": "01a2612d-muse", "strength": "strong"},
        ]
        with tempfile.TemporaryDirectory() as directory:
            db = make_db(Path(directory) / "state.sqlite", refs)
            result = self.run_cli(
                "--db", str(db), "--thread", "thread-1", "--native-refs"
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        listed = json.loads(result.stdout)
        self.assertEqual(
            [(r["driver"], r["native_id"], r["first_run"]) for r in listed],
            [("codex", "01a260e7-rollout", 1), ("muse", "01a2612d-muse", 2)],
        )

    def test_a_thread_without_refs_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db = make_db(Path(directory) / "state.sqlite")
            result = self.run_cli(
                "--db", str(db), "--thread", "thread-1", "--native-refs"
            )
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"no provider session bound", result.stderr)

    def test_cli_needs_a_source(self) -> None:
        result = self.run_cli()
        self.assertEqual(result.returncode, 2)


if __name__ == "__main__":
    unittest.main()
