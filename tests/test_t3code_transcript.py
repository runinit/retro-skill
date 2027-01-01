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
from typing import Any

from transcript_helpers import ROOT, SCRIPTS, blocks, detect, load_script, read_jsonl

SCRIPT = SCRIPTS / "t3code-transcript.py"
registry = load_script("host_registry.py")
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

    def test_runtime_info_and_workspace_folders_wrappers_are_stripped(self) -> None:
        raw = (
            "<USER_REQUEST>\n"
            "$retro<runtime_info>In case you're asked: you are running in a generic harness.</runtime_info>\n"
            "Use `t3_feedback` only when the user asks you to send T3 feedback.\n\n"
            "<workspace_folders>\n"
            "This project spans several folders.\n"
            "- Your working directory: /path/to/repo\n"
            "- .subrepo (Git repository): /path/to/repo/.subrepo\n"
            "</workspace_folders>\n"
            "</USER_REQUEST>\n"
            "<ADDITIONAL_METADATA>\n"
            "The current local time is: 2027-01-01T00:00:00-00:00.\n"
            "</ADDITIONAL_METADATA>"
        )
        self.assertEqual(adapter._human_text(raw), "$retro")
        self.assertEqual(adapter._typed_text(raw), "$retro")
        prose = "mentioning <runtime_info> in prose"
        self.assertEqual(adapter._human_text(prose), prose)
        self.assertEqual(adapter._typed_text(prose), prose)
        standalone_feedback = (
            "Use `t3_feedback` only when the user asks you to send T3 feedback."
        )
        self.assertEqual(adapter._human_text(standalone_feedback), standalone_feedback)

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


#: Shaped like the real items measured in docs/t3code-live-test.md (T3
#: v0.1.16-nightly.20261211.6055); titles, ids and prose replaced.
CHILD = {
    "type": "subagent",
    "threadId": "thread-1",
    "runId": "run-1",
    "id": "item-sub-1",
    "ordinal": 50,
    "childThreadId": "thread:delegated-task:slice-1",
    "title": "Slice 1: contracts",
    "status": "running",
    "driver": "opencode",
    "origin": "app_owned",
    "prompt": "Act as the implementation sub-agent for this task.",
}
PROVIDER_ERROR = {
    "type": "error",
    "threadId": "thread-1",
    "runId": "run-1",
    "id": "item-err-1",
    "ordinal": 60,
    "status": "failed",
    "title": "Provider error",
    "failure": {
        "class": "provider_error",
        "code": "provider.free-limit",
        "message": "Free usage limit reached.",
        "retryable": None,
    },
}


#: A reply quoting an earlier message, as T3 stores it (link shape of a real
#: message, v0.1.16-nightly.20261211.6055; ids and text replaced).
CITATION_REPLY: dict[str, Any] = {
    "type": "user_message",
    "threadId": "thread-1",
    "runId": "run-1",
    "id": "item-quote-1",
    "ordinal": 80,
    "createdBy": "user",
    "text": (
        "[Assistant quote](t3-citation://v1/env-1/thread-1/message%3Amsg-1"
        "?text=Gaps+found+along+the+way%2C+not+fixed%0A%0AThe+Codex+section"
        "&start=3447&end=4045&prefix=the+adapters.+&suffix=+Should+I"
        "&comment=plan+and+fix)"
    ),
}


class CitationReplyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rows = [*fixture(), CITATION_REPLY]

    def test_the_reply_reads_as_quote_then_comment(self) -> None:
        events = [json.loads(line) for line in adapter.render(self.rows)]
        (reply,) = [e for e in events if e.get("uuid") == "item-quote-1"]
        self.assertEqual(
            reply["message"]["content"][0]["text"],
            "> Gaps found along the way, not fixed\n>\n> The Codex section"
            "\n\nplan and fix",
        )

    def test_match_reads_the_comment_not_the_quoted_assistant_text(self) -> None:
        self.assertTrue(adapter.render(self.rows, "plan and fix"))
        with self.assertRaisesRegex(ValueError, "no human user message"):
            adapter.render(self.rows, "Gaps found along the way")

    def test_text_around_a_citation_is_kept(self) -> None:
        raw = f"Before. {CITATION_REPLY['text']} After."
        self.assertEqual(adapter._typed_text(raw), "Before. plan and fix After.")

    def test_the_quoted_passage_alone_is_no_user_correction(self) -> None:
        # The quoted passage is assistant text: A6 must not read it as a
        # correction by the user, even when it reads like one.
        quoted: dict[str, Any] = dict(
            CITATION_REPLY,
            text=CITATION_REPLY["text"].replace(
                "Gaps+found+along+the+way%2C+not+fixed", "no%2C+that%27s+wrong"
            ),
        )
        report = detect(
            list(adapter.render([*fixture(), quoted], "")), "--signals", "A6"
        )
        self.assertEqual(report["findings"], [])
        # The same words typed as the comment do count: the guard is the quote
        # prefix, not a detector that never runs on this input.
        typed = dict(
            quoted,
            text=quoted["text"].replace(
                "comment=plan+and+fix", "comment=no%2C+that%27s+wrong"
            ),
        )
        report = detect(
            list(adapter.render([*fixture(), typed], "")), "--signals", "A6"
        )
        self.assertEqual([f["signal"] for f in report["findings"]], ["A6"])


class ChildAndErrorTest(unittest.TestCase):
    def setUp(self) -> None:
        finished = dict(CHILD, id="item-sub-2", ordinal=70, status="failed")
        self.rows = [*fixture(), CHILD, PROVIDER_ERROR, finished]
        self.events = [json.loads(line) for line in adapter.render(self.rows)]

    def notes(self, subtype: str) -> list[dict]:
        return [e for e in self.events if e.get("subtype") == subtype]

    def test_children_and_errors_are_system_events_not_calls(self) -> None:
        plain = [json.loads(line) for line in adapter.render(fixture())]
        self.assertEqual(
            blocks(adapter.render(self.rows), "tool_use"),
            blocks(adapter.render(fixture()), "tool_use"),
        )
        self.assertEqual(len(self.events), len(plain) + 3)
        (error,) = self.notes("provider_error")
        self.assertEqual(error["type"], "system")
        self.assertIn("provider.free-limit", error["content"])
        self.assertEqual(error["retro_failure"]["message"], "Free usage limit reached.")

    def test_a_child_that_did_not_finish_is_an_error_level_note(self) -> None:
        running, failed = self.notes("subagent")
        self.assertEqual((running["level"], failed["level"]), ("info", "error"))
        self.assertEqual(failed["retro_child"]["prompt"], CHILD["prompt"])
        self.assertIn("thread:delegated-task:slice-1", failed["content"])

    def test_detector_counts_the_same_calls_with_notes(self) -> None:
        self.assertEqual(
            detect(adapter.render(self.rows))["tool_uses"],
            detect(adapter.render(fixture()))["tool_uses"],
        )

    def test_children_lists_each_child_once_with_its_latest_status(self) -> None:
        (child,) = adapter.children(self.rows)
        self.assertEqual(child["child_thread_id"], "thread:delegated-task:slice-1")
        self.assertEqual(child["status"], "failed")

    def test_notes_alone_are_no_conversation(self) -> None:
        with self.assertRaisesRegex(ValueError, "no T3 Code activity"):
            adapter.render([CHILD, PROVIDER_ERROR])

    def test_cli_children_marks_activity_from_the_database(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db = make_db(Path(directory) / "state.sqlite")
            connection = sqlite3.connect(db)
            connection.execute(
                "insert into orchestration_v2_projection_turn_items values (?,?,?)",
                ("thread-1", 50, json.dumps(CHILD)),
            )
            connection.commit()
            connection.close()
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--db",
                    str(db),
                    "--thread",
                    "thread-1",
                    "--children",
                ],
                capture_output=True,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        (child,) = json.loads(result.stdout)
        self.assertEqual(child["title"], "Slice 1: contracts")
        self.assertFalse(child["has_activity"])

    def test_scope_and_collector_name_the_unread_children(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            session = Path(directory) / "session.jsonl"
            session.write_text(
                "\n".join(adapter.render(self.rows)) + "\n", encoding="utf-8"
            )
            scope = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS / "derive-session-scope.py"),
                    "--transcript-file",
                    str(session),
                    "--output-format",
                    "json",
                ],
                capture_output=True,
                check=False,
            )
            collector = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS / "collect-review-findings.py"),
                    "--transcript-file",
                    str(session),
                    "--output-format",
                    "json",
                ],
                capture_output=True,
                check=False,
            )
        self.assertEqual(scope.returncode, 0, scope.stderr)
        self.assertEqual(
            json.loads(scope.stdout)["child_threads_not_read"],
            ["thread:delegated-task:slice-1"],
        )
        report = json.loads(collector.stdout)
        self.assertEqual(
            report["child_threads_not_read"], ["thread:delegated-task:slice-1"]
        )
        self.assertFalse(report["complete"])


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


class HostGatingTest(unittest.TestCase):
    """--host selects the signal set the registry defines."""

    def setUp(self) -> None:
        self.lines = list(adapter.render(fixture(), ""))

    def test_a_non_claude_host_names_the_skipped_signals(self) -> None:
        report = detect(self.lines, "--host", "t3")
        self.assertEqual(report["host"], "t3")
        self.assertEqual(report["signals_skipped"], list(registry.CLAUDE_ONLY_SIGNALS))
        self.assertEqual(report["signals_run"], sorted(registry.DEFAULT_SIGNALS))

    def test_the_claude_host_runs_everything(self) -> None:
        report = detect(self.lines, "--host", "claude")
        self.assertEqual(report["host"], "claude")
        self.assertNotIn("signals_skipped", report)
        self.assertIn("A5", report["signals_run"])

    def test_signals_override_the_host(self) -> None:
        report = detect(self.lines, "--host", "t3", "--signals", "A1")
        self.assertEqual(report["signals_run"], ["A1"])
        self.assertNotIn("signals_skipped", report)

    def test_no_host_keeps_every_signal(self) -> None:
        t3_report = detect(self.lines)
        self.assertEqual(t3_report["host"], "t3")
        self.assertEqual(
            t3_report["signals_skipped"], list(registry.CLAUDE_ONLY_SIGNALS)
        )

        claude_lines = [
            json.dumps(
                {
                    "type": "user",
                    "message": {
                        "role": "user",
                        "content": [{"type": "text", "text": "hi"}],
                    },
                }
            )
        ]
        claude_report = detect(claude_lines)
        self.assertNotIn("host", claude_report)
        self.assertNotIn("signals_skipped", claude_report)

        override_report = detect(self.lines, "--host", "claude")
        self.assertEqual(override_report["host"], "claude")
        self.assertNotIn("signals_skipped", override_report)
        self.assertIn("A5", override_report["signals_run"])


class FileChangeAndReadPathTest(unittest.TestCase):
    """T3 file_change/fileName and dynamic_tool Read Path/StartLine/EndLine."""

    @staticmethod
    def _row(ordinal: int, **extra) -> dict:
        return {
            "id": f"item-{ordinal}",
            "threadId": "t-paths",
            "runId": "r-1",
            "ordinal": ordinal,
            "status": "completed",
            "startedAt": f"2027-01-01T06:00:{ordinal:02d}Z",
            **extra,
        }

    def test_file_change_extracts_filename_changes_and_text_deduplicated(self) -> None:
        rows = [
            self._row(
                1,
                type="file_change",
                fileName="/repo/a.rs",
            ),
            self._row(
                2,
                type="file_change",
                fileName="/repo/b.rs",
                changes=[
                    {"operation": "update", "path": "/repo/b.rs"},
                    {"operation": "update", "fileName": "/repo/c.rs"},
                ],
                text="/repo/c.rs\n/repo/d.rs\nnot a path\n",
            ),
            self._row(
                3,
                type="file_change",
                text="/repo/legacy.rs\n",
            ),
        ]
        events = adapter.normalize_events(rows)
        patches = [
            block["input"]["file_paths"]
            for ev in events
            for block in ev.get("message", {}).get("content", [])
            if isinstance(block, dict)
            and block.get("type") == "tool_use"
            and block.get("name") == "Patch"
        ]
        self.assertEqual(
            patches,
            [
                ["/repo/a.rs"],
                ["/repo/b.rs", "/repo/c.rs", "/repo/d.rs"],
                ["/repo/legacy.rs"],
            ],
        )

    def test_distinct_file_changes_do_not_trigger_a2_and_clear_a12(self) -> None:
        rows = [
            self._row(
                1,
                type="dynamic_tool",
                toolName="Read",
                input={
                    "Path": "/repo/a.rs",
                    "path": "/repo/a.rs",
                    "StartLine": 1,
                    "EndLine": 200,
                },
                output="line 1\n",
            ),
            self._row(2, type="file_change", fileName="/repo/a.rs"),
            self._row(3, type="file_change", fileName="/repo/b.rs"),
            self._row(4, type="file_change", fileName="/repo/c.rs"),
            self._row(
                5,
                type="dynamic_tool",
                toolName="Read",
                input={
                    "Path": "/repo/a.rs",
                    "path": "/repo/a.rs",
                    "StartLine": 1,
                    "EndLine": 200,
                },
                output="line 1 updated\n",
            ),
        ]
        lines = adapter.render(rows)
        events = [json.loads(line) for line in lines]
        reads = [
            block["input"]
            for ev in events
            for block in ev.get("message", {}).get("content", [])
            if isinstance(block, dict)
            and block.get("type") == "tool_use"
            and block.get("name") == "Read"
        ]
        self.assertEqual(reads[0]["file_path"], "/repo/a.rs")
        self.assertEqual(reads[0]["offset"], 1)
        self.assertEqual(reads[0]["limit"], 200)
        report = detect(lines, "--host", "t3", "--signals", "A2,A12")
        self.assertEqual(report["findings"], [])


if __name__ == "__main__":
    unittest.main()
