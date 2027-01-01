# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH

"""Sibling module loads are cached by resolved path."""

from __future__ import annotations

import importlib.util
import json
import re
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "skills/retro/scripts/sibling_loader.py"
FIXTURES = REPO_ROOT / "tests/fixtures"


def load_module():
    spec = importlib.util.spec_from_file_location("sibling_loader", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SiblingLoaderTest(unittest.TestCase):
    def setUp(self):
        self.loader = load_module()

    def test_repeated_calls_return_cached_module_and_execute_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            marker = root / "runs.txt"
            sibling = root / "sample-helper.py"
            sibling.write_text(
                f"from pathlib import Path\n"
                f"with Path({str(marker)!r}).open('a', encoding='utf-8') as f:\n"
                f"    f.write('x\\n')\n"
                f"VALUE = 42\n",
                encoding="utf-8",
            )
            caller = str(root / "caller.py")

            first = self.loader.load_sibling(caller, "sample-helper.py")
            second = self.loader.load_sibling(caller, "sample-helper.py")

            self.assertIs(first, second)
            self.assertEqual(first.VALUE, 42)
            self.assertEqual(marker.read_text(encoding="utf-8"), "x\n")

    def test_different_callers_in_same_directory_share_cached_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sibling = root / "shared-mod.py"
            sibling.write_text("TOKEN = object()\n", encoding="utf-8")

            caller_a = str(root / "alpha.py")
            caller_b = str(root / "beta.py")

            first = self.loader.load_sibling(caller_a, "shared-mod.py")
            second = self.loader.load_sibling(caller_b, "shared-mod.py")

            self.assertIs(first, second)
            self.assertIs(first.TOKEN, second.TOKEN)

    def test_missing_sibling_raises_existing_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            caller = str(root / "caller.py")

            with self.assertRaises(FileNotFoundError):
                self.loader.load_sibling(caller, "does-not-exist.py")

            missing_non_py = (root / "does-not-exist.txt").resolve()
            with self.assertRaisesRegex(
                ImportError, re.escape(f"cannot load {missing_non_py}")
            ):
                self.loader.load_sibling(caller, "does-not-exist.txt")


class NormalizeNativeRowsTest(unittest.TestCase):
    def setUp(self):
        self.loader = load_module()
        self.caller = str(SCRIPT)

    def _load_jsonl(self, path: Path) -> list[dict]:
        return [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def test_returns_none_for_claude_rows(self):
        rows = [{"type": "user", "message": {"role": "user", "content": "hi"}}]
        self.assertIsNone(self.loader.normalize_native_rows(self.caller, rows))

    def test_normalizes_each_native_adapter(self):
        cases = (
            (
                "antigravity",
                FIXTURES
                / "antigravity/brain/0a9e7c1d-4b2f-4e6a-9c3d-5f1e2a7b8c90/.system_generated/logs/transcript.jsonl",
            ),
            ("t3code", FIXTURES / "t3/activity.jsonl"),
            ("codex", FIXTURES / "codex/rollout-0.163.0-exec.jsonl"),
        )
        for expected_runtime, path in cases:
            with self.subTest(adapter=expected_runtime):
                rows = self._load_jsonl(path)
                converted = self.loader.normalize_native_rows(
                    self.caller, rows, source_path=path
                )
                self.assertIsNotNone(converted)
                assert converted is not None
                self.assertTrue(converted)
                runtimes = {
                    ev["retro_metrics"]["provenance"]["runtime"]
                    for ev in converted
                    if isinstance(ev.get("retro_metrics"), dict)
                    and isinstance(ev["retro_metrics"].get("provenance"), dict)
                    and "runtime" in ev["retro_metrics"]["provenance"]
                }
                self.assertIn(expected_runtime, runtimes)

    def test_raises_adapter_refusal_with_adapter_and_detail(self):
        rows = [{"type": "session_meta", "payload": {}}]
        with self.assertRaises(self.loader.AdapterRefusal) as ctx:
            self.loader.normalize_native_rows(self.caller, rows)
        self.assertEqual(ctx.exception.adapter, "codex-transcript.py")
        self.assertEqual(ctx.exception.detail, "no Codex response items found")
        self.assertEqual(
            str(ctx.exception),
            "codex-transcript.py: no Codex response items found",
        )


if __name__ == "__main__":
    unittest.main()
