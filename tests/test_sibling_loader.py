# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH

"""Sibling module loads are cached by resolved path."""

from __future__ import annotations

import importlib.util
import re
import tempfile
import unittest
from pathlib import Path

SCRIPT = (
    Path(__file__).resolve().parent.parent / "skills/retro/scripts/sibling_loader.py"
)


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


if __name__ == "__main__":
    unittest.main()
