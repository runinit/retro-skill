# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH

"""Antigravity ACP conversion: real row shapes, hydration, pairing, exit codes."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from transcript_helpers import ROOT, SCRIPTS, detect_file, load_script, read_jsonl

SCRIPT = SCRIPTS / "antigravity-transcript.py"
SESSION_ID = "0a9e7c1d-4b2f-4e6a-9c3d-5f1e2a7b8c90"
#: Redacted rows of a real Antigravity CLI session (language server 1.5.25):
#: step indexes, row types, statuses, timestamps, model, token counts, tool
#: names, argument keys, result headers, exit-code lines and truncation
#: markers as agy wrote them; the request, commands, paths and output replaced.
LOGS = (
    ROOT
    / "tests"
    / "fixtures"
    / "antigravity"
    / "brain"
    / SESSION_ID
    / ".system_generated"
    / "logs"
)
SHORT = LOGS / "transcript.jsonl"
FULL = LOGS / "transcript_full.jsonl"
#: Only in the request's truncated middle in transcript.jsonl.
HIDDEN_PHRASE = "Ask before deleting anything"

adapter = load_script("antigravity-transcript.py")


def rows(path: Path = SHORT) -> list[dict]:
    return read_jsonl(path)


def blocks(events: list[dict], kind: str) -> list[dict]:
    """Blocks of normalized events (dicts), not of rendered lines."""
    return [
        block
        for event in events
        for block in event["message"]["content"]
        if block["type"] == kind
    ]


def run_adapter(path: Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--transcript-file", str(path), *extra],
        capture_output=True,
        check=False,
        text=True,
    )


class FixtureShapeTest(unittest.TestCase):
    def test_the_short_log_hides_the_phrase_the_full_log_holds(self):
        self.assertNotIn(HIDDEN_PHRASE, SHORT.read_text(encoding="utf-8"))
        self.assertIn(HIDDEN_PHRASE, FULL.read_text(encoding="utf-8"))

    def test_recognised_and_claude_rows_are_not(self):
        self.assertTrue(adapter.is_antigravity_rows(rows()))
        claude = [{"type": "user", "message": {"role": "user", "content": "hi"}}]
        self.assertFalse(adapter.is_antigravity_rows(claude + rows()))


class RenderTest(unittest.TestCase):
    def setUp(self):
        self.events = adapter.normalize_events(rows(), source_path=SHORT)
        self.uses = blocks(self.events, "tool_use")
        self.results = {b["tool_use_id"]: b for b in blocks(self.events, "tool_result")}

    def test_tools_map_to_claude_names(self):
        self.assertEqual(
            [use["name"] for use in self.uses],
            ["Bash", "Read", "Bash", "Bash", "Bash", "Edit", "Edit", "Bash"],
        )

    def test_json_encoded_arguments_are_decoded(self):
        first = self.uses[0]["input"]
        self.assertEqual(
            first["command"], "ls -la /work/sample && ls -la /work/sample/capture"
        )
        self.assertEqual(first["description"], "List workspace and capture files")
        edit = self.uses[5]["input"]
        self.assertEqual(edit["file_path"], "/work/sample/app/src/main.rs")
        self.assertTrue(edit["old_string"].startswith("    fn render"))

    def test_truncated_rows_are_hydrated_from_the_full_log(self):
        parse = next(u for u in self.uses if u["id"] == "ag-call-13-0")
        self.assertNotIn("<truncated", parse["input"]["command"])
        self.assertTrue(parse["input"]["command"].endswith("print(len(data))\n'"))
        text = self.events[0]["message"]["content"][0]["text"]
        self.assertIn(HIDDEN_PHRASE, text)
        self.assertNotIn("ADDITIONAL_METADATA", text)

    def test_every_finished_call_is_paired_and_the_running_one_is_not(self):
        self.assertEqual(len(self.uses), 8)
        self.assertEqual(
            set(self.results), {u["id"] for u in self.uses} - {"ag-call-37-0"}
        )

    def test_result_headers_are_stripped_even_when_repeated(self):
        for result in self.results.values():
            with self.subTest(result=result["tool_use_id"]):
                self.assertNotIn("Created At:", str(result["content"]))
                self.assertNotIn("Completed At:", str(result["content"]))

    def test_system_messages_are_neither_human_nor_results(self):
        human = [e for e in self.events if e["type"] == "user" and not e.get("isMeta")]
        self.assertEqual(len(human), 1)
        self.assertNotIn("SYSTEM_MESSAGE", json.dumps(self.events[1:]))

    def test_metrics_sum_planner_usage(self):
        planners = [r for r in rows(FULL) if r["type"] == "PLANNER_RESPONSE"]
        metrics = self.events[0]["retro_metrics"]
        counts = metrics["usage"]["counts"]
        self.assertEqual(
            counts["input_tokens"], sum(r["input_tokens"] for r in planners)
        )
        self.assertEqual(
            counts["output_tokens"], sum(r["output_tokens"] for r in planners)
        )
        self.assertEqual(metrics["provenance"]["session_id"], SESSION_ID)
        self.assertEqual(
            metrics["provenance"]["execution"]["reported_models"],
            ["gemini-4-neon-high"],
        )


class ExitCodeTest(unittest.TestCase):
    """Hand-built from the real result of step 2: only the exit code changes."""

    def result_for(self, code: int) -> dict:
        source = rows(FULL)
        planner, result = source[1], dict(source[2])
        planner = dict(planner, tool_calls=planner["tool_calls"][:1])
        result["content"] = result["content"].replace(
            "Command exited with code 0.", f"Command exited with code {code}."
        )
        user = source[0]
        events = adapter.normalize_events([user, planner, result])
        return blocks(events, "tool_result")[0]

    def test_zero_is_success(self):
        self.assertFalse(self.result_for(0)["is_error"])

    def test_non_zero_is_an_error(self):
        self.assertTrue(self.result_for(1)["is_error"])
        self.assertTrue(self.result_for(127)["is_error"])


class CommandLineTest(unittest.TestCase):
    def test_match_reads_the_hydrated_request(self):
        result = run_adapter(SHORT, "--match", HIDDEN_PHRASE)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 15)

    def test_match_refuses_without_the_full_log(self):
        with tempfile.TemporaryDirectory() as directory:
            alone = Path(directory) / "transcript.jsonl"
            shutil.copy(SHORT, alone)
            result = run_adapter(alone, "--match", HIDDEN_PHRASE)
        self.assertEqual(result.returncode, 2)
        self.assertIn("no human user message contains", result.stderr)

    def test_match_ignores_system_messages(self):
        result = run_adapter(SHORT, "--match", "work efficiently")
        self.assertEqual(result.returncode, 2)

    def test_detector_and_scope_report_a_refusal(self):
        # Antigravity rows, but only a system notice: nothing to render.
        notice = dict(rows(FULL)[8], step_index=0)
        with tempfile.TemporaryDirectory() as directory:
            session = Path(directory) / "transcript.jsonl"
            session.write_text(json.dumps(notice) + "\n", encoding="utf-8")
            coverage = detect_file(session)["coverage"]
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
        self.assertEqual(coverage["status"], "unsupported")
        self.assertIn("antigravity-transcript.py:", coverage["reason"])
        self.assertEqual(scope.returncode, 2)

    def test_detector_reads_the_log_directly(self):
        report = detect_file(SHORT)
        self.assertEqual(report["coverage"]["status"], "supported")
        self.assertEqual(report["user_messages"], 1)
        # The detector counts paired calls; the running build has no result.
        self.assertEqual(report["tool_uses"], 7)


class AgentToolMappingTest(unittest.TestCase):
    CASES = (
        (
            "hashed_t3_delegate_task",
            "mcp_t3-code_e9655636_delegate_task",
            {"task": "audit the parser"},
            "Agent",
            {"task": "audit the parser", "prompt": "audit the parser"},
        ),
        (
            "unhashed_t3_delegate_task",
            "mcp_t3-code_delegate_task",
            {"task": "run checks"},
            "Agent",
            {"task": "run checks", "prompt": "run checks"},
        ),
        (
            "hashed_t3_task_status_preserved",
            "mcp_t3-code_e9655636_task_status",
            {"task_id": "abc"},
            "mcp_t3-code_e9655636_task_status",
            {"task_id": "abc"},
        ),
        (
            "swarm_add_extracts_brief",
            "swarm",
            {"action": "add", "name": "worker", "brief": "fix the bug"},
            "Agent",
            {
                "action": "add",
                "name": "worker",
                "brief": "fix the bug",
                "prompt": "fix the bug",
            },
        ),
        (
            "swarm_status_has_no_prompt",
            "swarm",
            {"action": "status"},
            "Agent",
            {"action": "status"},
        ),
        (
            "invoke_subagent_extracts_prompt",
            "invoke_subagent",
            {"Role": "Helper", "Prompt": "inspect logs"},
            "Agent",
            {"Role": "Helper", "Prompt": "inspect logs", "prompt": "inspect logs"},
        ),
    )

    def test_map_tool_call(self):
        for label, raw_name, args, expected_name, expected_input in self.CASES:
            with self.subTest(case=label):
                name, mapped = adapter._map_tool_call({"name": raw_name, "args": args})
                self.assertEqual(name, expected_name)
                self.assertEqual(mapped, expected_input)
                if label == "swarm_status_has_no_prompt":
                    self.assertNotIn("prompt", mapped)

    def test_normalize_events_end_to_end(self):
        tool_calls = [
            {"name": raw_name, "args": args} for _, raw_name, args, _, _ in self.CASES
        ]
        transcript = [
            {
                "step_index": 0,
                "type": "USER_INPUT",
                "content": "delegate work",
                "created_at": "2026-12-31T08:00:00Z",
            },
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-31T08:00:01Z",
                "tool_calls": tool_calls,
            },
        ]
        events = adapter.normalize_events(transcript)
        uses = blocks(events, "tool_use")
        self.assertEqual(len(uses), len(self.CASES))
        for use, (label, _, _, expected_name, expected_input) in zip(
            uses, self.CASES, strict=True
        ):
            with self.subTest(case=label):
                self.assertEqual(use["name"], expected_name)
                self.assertEqual(use["input"], expected_input)
                if label == "swarm_status_has_no_prompt":
                    self.assertNotIn("prompt", use["input"])


class SiblingWorkerDiscoveryTest(unittest.TestCase):
    def _write_jsonl(self, path: Path, items: list[dict]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "".join(json.dumps(item) + "\n" for item in items), encoding="utf-8"
        )

    def test_discovers_swarm_and_invoke_subagent_siblings_safely(self):
        scope = load_script("derive-session-scope.py")
        parent_id = "11111111-1111-1111-1111-111111111111"
        swarm_id = "22222222-2222-2222-2222-222222222222"
        sub_id = "33333333-3333-3333-3333-333333333333"
        noise_id = "44444444-4444-4444-4444-444444444444"
        escape_id = "55555555-5555-5555-5555-555555555555"

        with tempfile.TemporaryDirectory() as tmp:
            brain = Path(tmp) / "brain"
            outside = Path(tmp) / "outside.jsonl"
            self._write_jsonl(
                outside,
                [{"step_index": 0, "type": "USER_INPUT", "content": "escape"}],
            )
            parent = brain / parent_id / ".system_generated/logs/transcript.jsonl"
            swarm_log = brain / swarm_id / ".system_generated/logs/transcript.jsonl"
            sub_log = brain / sub_id / ".system_generated/logs/transcript.jsonl"
            noise_log = brain / noise_id / ".system_generated/logs/transcript.jsonl"
            escape_log = brain / escape_id / ".system_generated/logs/transcript.jsonl"
            escape_log.parent.mkdir(parents=True, exist_ok=True)
            escape_log.symlink_to(outside)

            self._write_jsonl(
                swarm_log,
                [
                    {
                        "step_index": 0,
                        "type": "USER_INPUT",
                        "content": "Create PR",
                        "created_at": "2026-12-31T08:00:00Z",
                    },
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-31T08:00:01Z",
                        "tool_calls": [
                            {
                                "name": "run_command",
                                "args": {
                                    "CommandLine": "gh pr create --title test",
                                },
                            }
                        ],
                    },
                    {
                        "step_index": 2,
                        "type": "GENERIC",
                        "status": "DONE",
                        "created_at": "2026-12-31T08:00:02Z",
                        "content": (
                            "Created At: 2026-12-31T08:00:02Z\n"
                            "Command exited with code 0.\n\n"
                            "Command output:\n"
                            "https://github.com/org/repo/pull/42\n"
                        ),
                    },
                ],
            )
            self._write_jsonl(
                sub_log,
                [{"step_index": 0, "type": "USER_INPUT", "content": "sub"}],
            )
            self._write_jsonl(
                noise_log,
                [{"step_index": 0, "type": "USER_INPUT", "content": "noise"}],
            )
            self._write_jsonl(
                parent,
                [
                    {"step_index": 0, "type": "USER_INPUT", "content": "go"},
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [
                            {"name": "swarm", "args": {"action": "add"}},
                            {"name": "invoke_subagent", "args": {"Role": "Helper"}},
                            {"name": "run_command", "args": {"CommandLine": "echo x"}},
                        ],
                    },
                    {
                        "step_index": 2,
                        "type": "GENERIC",
                        "status": "DONE",
                        "content": json.dumps(
                            {"status": "added", "conversation_id": swarm_id}
                        ),
                    },
                    {
                        "step_index": 3,
                        "type": "GENERIC",
                        "status": "DONE",
                        "content": json.dumps({"conversationId": sub_id}),
                    },
                    {
                        "step_index": 4,
                        "type": "GENERIC",
                        "status": "DONE",
                        "content": (
                            f'{{"conversation_id":"{noise_id}"}} '
                            f'{{"conversation_id":"{parent_id}"}} '
                            f'{{"conversation_id":"{escape_id}"}}'
                        ),
                    },
                ],
            )

            found = scope.subagent_transcripts(parent)
            self.assertEqual(found, sorted([swarm_log.resolve(), sub_log.resolve()]))

            scanned = scope.scan_transcripts(
                scope.session_transcripts(parent), gitlab_host=""
            )
            self.assertIn(
                "https://github.com/org/repo/pull/42",
                {a["url"] for a in scanned["artefacts"]},
            )

    def test_discovers_all_subagents_when_non_spawn_tool_precedes_spawns(self):
        scope = load_script("derive-session-scope.py")
        parent_id = "11111111-1111-1111-1111-111111111111"
        noise_id = "22222222-2222-2222-2222-222222222222"
        sub1_id = "33333333-3333-3333-3333-333333333333"
        sub2_id = "44444444-4444-4444-4444-444444444444"
        sub3_id = "55555555-5555-5555-5555-555555555555"

        with tempfile.TemporaryDirectory() as tmp:
            brain = Path(tmp) / "brain"
            parent = brain / parent_id / ".system_generated/logs/transcript.jsonl"
            logs = {}
            for cid in (noise_id, sub1_id, sub2_id, sub3_id):
                p = brain / cid / ".system_generated/logs/transcript.jsonl"
                self._write_jsonl(
                    p, [{"step_index": 0, "type": "USER_INPUT", "content": cid}]
                )
                logs[cid] = p

            self._write_jsonl(
                parent,
                [
                    {"step_index": 0, "type": "USER_INPUT", "content": "plan"},
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [
                            {"name": "update_steps", "args": {}},
                            {"name": "invoke_subagent", "args": {"Role": "One"}},
                            {"name": "invoke_subagent", "args": {"Role": "Two"}},
                            {"name": "invoke_subagent", "args": {"Role": "Three"}},
                        ],
                    },
                    {
                        "step_index": 2,
                        "type": "GENERIC",
                        "status": "DONE",
                        "content": f'OK {{"conversationId": "{noise_id}"}}',
                    },
                    {
                        "step_index": 3,
                        "type": "GENERIC",
                        "status": "DONE",
                        "content": json.dumps({"conversationId": sub1_id}),
                    },
                    {
                        "step_index": 4,
                        "type": "GENERIC",
                        "status": "DONE",
                        "content": json.dumps({"conversationId": sub2_id}),
                    },
                    {
                        "step_index": 5,
                        "type": "GENERIC",
                        "status": "DONE",
                        "content": json.dumps({"conversationId": sub3_id}),
                    },
                ],
            )

            found = scope.subagent_transcripts(parent)
            self.assertEqual(
                found,
                sorted(
                    [
                        logs[sub1_id].resolve(),
                        logs[sub2_id].resolve(),
                        logs[sub3_id].resolve(),
                    ]
                ),
            )

    def test_since_command_retro_matches_dollar_retro_before_runtime_info(self):
        def run_detector(user_content: str) -> subprocess.CompletedProcess[str]:
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "transcript.jsonl"
                self._write_jsonl(
                    path,
                    [
                        {
                            "step_index": 0,
                            "type": "PLANNER_RESPONSE",
                            "tool_calls": [
                                {
                                    "name": "run_command",
                                    "args": {"CommandLine": "false"},
                                }
                            ],
                        },
                        {
                            "step_index": 1,
                            "type": "GENERIC",
                            "status": "DONE",
                            "exit_code": 1,
                            "content": "Command exited with code 1.\npre-retro error",
                        },
                        {
                            "step_index": 2,
                            "type": "USER_INPUT",
                            "content": user_content,
                        },
                        {
                            "step_index": 3,
                            "type": "PLANNER_RESPONSE",
                            "tool_calls": [
                                {
                                    "name": "run_command",
                                    "args": {"CommandLine": "false"},
                                }
                            ],
                        },
                        {
                            "step_index": 4,
                            "type": "GENERIC",
                            "status": "DONE",
                            "exit_code": 1,
                            "content": "Command exited with code 1.\npost-retro error",
                        },
                    ],
                )
                return subprocess.run(
                    [
                        sys.executable,
                        str(SCRIPTS / "detect-mechanical.py"),
                        "--transcript-file",
                        str(path),
                        "--signals",
                        "A1,A2",
                        "--since-command",
                        "retro",
                        "--output-format",
                        "json",
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )

        wrapped = (
            "<USER_REQUEST>\n"
            "$retro<runtime_info>In case you're asked: generic harness.</runtime_info>\n"
            "Use `t3_feedback` only when the user asks you to send T3 feedback.\n\n"
            "<workspace_folders>\n"
            "- Your working directory: /path/to/repo\n"
            "</workspace_folders>\n"
            "</USER_REQUEST>\n"
            "<ADDITIONAL_METADATA>\nlocal time\n</ADDITIONAL_METADATA>"
        )
        ok = run_detector(wrapped)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        report = json.loads(ok.stdout)
        self.assertEqual(report["coverage"]["status"], "supported")
        self.assertEqual(report["findings_total"], 1)
        self.assertIn("post-retro error", report["findings"][0]["snippet"])

        mid_sentence = (
            "<USER_REQUEST>\n"
            "please mention $retro later<runtime_info>generic harness.</runtime_info>\n"
            "</USER_REQUEST>\n"
            "<ADDITIONAL_METADATA>\nlocal time\n</ADDITIONAL_METADATA>"
        )
        rejected = run_detector(mid_sentence)
        self.assertEqual(rejected.returncode, 2)


if __name__ == "__main__":
    unittest.main()
