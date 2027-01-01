#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH

"""Unit tests for scripts/link-local.sh."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from git_env import clean_git_env

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "link-local.sh"
SKILL_DIR = (REPO_ROOT / "skills" / "retro").resolve()
TARGETS = (
    ".claude/skills/retro",
    ".agents/skills/retro",
    ".gemini/config/skills/retro",
    ".config/opencode/skills/retro",
)


class LinkLocalTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)

    def _run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(SCRIPT), *args],
            env={**clean_git_env(), "HOME": str(self.home)},
            capture_output=True,
            text=True,
            check=False,
        )

    def test_default_apply_creates_all_symlinks(self):
        res = self._run()
        self.assertEqual(res.returncode, 0, res.stderr)
        for rel in TARGETS:
            target = self.home / rel
            self.assertTrue(target.is_symlink(), f"{rel} should be a symlink")
            self.assertEqual(target.resolve(), SKILL_DIR)

    def test_check_reports_aligned_missing_drifted_and_copy(self):
        missing = self._run("--check")
        self.assertEqual(missing.returncode, 1)
        self.assertIn("MISS", missing.stdout)

        self.assertEqual(self._run().returncode, 0)
        aligned = self._run("--check")
        self.assertEqual(aligned.returncode, 0, aligned.stderr)
        self.assertEqual(aligned.stdout.count("OK"), len(TARGETS))

        drifted_target = self.home / TARGETS[0]
        drifted_target.unlink()
        drifted_target.symlink_to(self.home / "elsewhere")
        drifted = self._run("--check")
        self.assertEqual(drifted.returncode, 1)
        self.assertIn("DRIFT", drifted.stdout)

        copy_target = self.home / TARGETS[1]
        copy_target.unlink()
        copy_target.mkdir(parents=True)
        copied = self._run("--check")
        self.assertEqual(copied.returncode, 1)
        self.assertIn("COPY", copied.stdout)

    def test_existing_directory_is_skipped_without_force(self):
        target = self.home / TARGETS[0]
        target.mkdir(parents=True)
        sentinel = target / "keep.txt"
        sentinel.write_text("preserve me", encoding="utf-8")

        res = self._run()
        self.assertEqual(res.returncode, 1)
        self.assertIn("SKIP", res.stderr)
        self.assertFalse(target.is_symlink())
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "preserve me")

        for rel in TARGETS[1:]:
            other = self.home / rel
            self.assertTrue(other.is_symlink())
            self.assertEqual(other.resolve(), SKILL_DIR)

    def test_force_replaces_existing_directory(self):
        target = self.home / TARGETS[0]
        target.mkdir(parents=True)
        (target / "old.txt").write_text("stale", encoding="utf-8")

        res = self._run("--force")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(target.is_symlink())
        self.assertEqual(target.resolve(), SKILL_DIR)

    def test_unknown_argument_exits_two(self):
        res = self._run("--bogus")
        self.assertEqual(res.returncode, 2)
        self.assertIn("unknown argument", res.stderr)


if __name__ == "__main__":
    unittest.main()
