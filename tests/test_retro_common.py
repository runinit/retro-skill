# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH

"""Unit tests for skills/retro/scripts/retro_common.py."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "skills" / "retro" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import retro_common as rc


class RequestLogTest(unittest.TestCase):
    def test_matches_api_request_log_types(self) -> None:
        for kind in ("api-request", "api-request-blob"):
            with self.subTest(kind=kind):
                self.assertTrue(rc.is_request_log({"type": kind}))
        self.assertFalse(rc.is_request_log({"type": "user"}))
        self.assertFalse(rc.is_request_log({}))

    def test_handles_unhashable_type(self) -> None:
        for bad in (["api-request"], {"nested": True}, 123, None):
            with self.subTest(bad=bad):
                self.assertFalse(rc.is_request_log({"type": bad}))


class SyntheticUserTextTest(unittest.TestCase):
    def test_detects_markers_in_leading_400_chars(self) -> None:
        self.assertEqual(len(rc.SYNTHETIC_USER_MARKERS), 7)
        for marker in rc.SYNTHETIC_USER_MARKERS:
            with self.subTest(marker=marker):
                self.assertTrue(rc.is_synthetic_user_text(f"   \n{marker} body"))
        self.assertFalse(rc.is_synthetic_user_text("x" * 401 + "<system-reminder>"))
        self.assertFalse(rc.is_synthetic_user_text("normal user message"))


class ResultTextTest(unittest.TestCase):
    def test_string_and_non_string_content(self) -> None:
        self.assertEqual(rc.result_text({"content": "hello"}), "hello")
        self.assertEqual(rc.result_text({}), "")
        self.assertEqual(rc.result_text({"content": 42}), "42")
        self.assertEqual(rc.result_text({"content": 42}, strict_text=True), "")
        self.assertEqual(rc.result_text({"content": None}, strict_text=True), "")

    def test_list_separator_and_strict_mode(self) -> None:
        blocks = [{"text": "one"}, {"text": 2}, {"type": "image"}, "raw"]
        self.assertEqual(rc.result_text({"content": blocks}), "one 2  raw")
        self.assertEqual(rc.result_text({"content": blocks}, sep="\n"), "one\n2\n\nraw")
        self.assertEqual(
            rc.result_text({"content": blocks}, sep="\n", strict_text=True), "one"
        )


class ParseIsoUtcTest(unittest.TestCase):
    def test_normalizes_naive_z_and_offset_timestamps(self) -> None:
        naive = rc.parse_iso_utc("2026-09-01T10:00:00")
        z_utc = rc.parse_iso_utc(" 2026-09-01T10:00:00Z ")
        offset = rc.parse_iso_utc("2026-09-01T12:00:00+02:00")
        self.assertEqual(naive, datetime(2026, 9, 1, 10, 0, tzinfo=UTC))
        self.assertEqual(z_utc, datetime(2026, 9, 1, 10, 0, tzinfo=UTC))
        self.assertEqual(
            offset, datetime(2026, 9, 1, 12, 0, tzinfo=timezone(timedelta(hours=2)))
        )
        assert naive is not None and z_utc is not None and offset is not None
        self.assertEqual(naive, z_utc)
        self.assertEqual(naive, offset)
        self.assertEqual(offset.utcoffset(), timedelta(hours=2))

    def test_rejects_non_strings_and_invalid_values(self) -> None:
        for bad in (None, 123, [], "not-a-timestamp", ""):
            with self.subTest(bad=bad):
                self.assertIsNone(rc.parse_iso_utc(bad))


class GitHelpersTest(unittest.TestCase):
    def test_clean_git_env_strips_location_vars(self) -> None:
        sample = {var: f"/fake/{var}" for var in rc.GIT_LOCATION_VARS}
        sample["KEEP"] = "yes"
        self.assertEqual(rc.clean_git_env(sample), {"KEEP": "yes"})
        with mock.patch.dict(os.environ, sample, clear=True):
            self.assertEqual(rc.clean_git_env(), {"KEEP": "yes"})

    def test_git_lines_on_repo_and_non_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            other = root / "other"
            plain = root / "plain"
            repo.mkdir()
            other.mkdir()
            plain.mkdir()
            env = rc.clean_git_env()
            subprocess.run(["git", "init", "-q", str(repo)], check=True, env=env)
            subprocess.run(["git", "init", "-q", str(other)], check=True, env=env)
            with mock.patch.dict(os.environ, {"GIT_DIR": str(other / ".git")}):
                top = rc.git_lines(repo, "rev-parse", "--show-toplevel")
            self.assertEqual(top, [str(repo.resolve()), ""])
            self.assertIsNone(rc.git_lines(plain, "rev-parse", "--show-toplevel"))

    def test_bare_project_walks_ancestors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = root / "proj"
            (proj / ".bare").mkdir(parents=True)
            nested = proj / "wt" / "sub"
            nested.mkdir(parents=True)
            fake = root / "fake"
            (fake / ".bare").mkdir(parents=True)
            self.assertEqual(
                rc.bare_project(nested, lambda p: p == proj / ".bare"), proj
            )
            self.assertIsNone(rc.bare_project(fake / "sub", lambda _p: False))

    def test_normalize_flag_values_rewrites_single_dash_only_before_double_dash(
        self,
    ) -> None:
        self.assertEqual(
            rc.normalize_flag_values(
                [
                    "--project",
                    "-home-chris-01-Projects-retro-skill",
                    "--output-format",
                    "json",
                ],
                ("--project",),
            ),
            [
                "--project=-home-chris-01-Projects-retro-skill",
                "--output-format",
                "json",
            ],
        )
        # Preserve --help, -h, other flags, and arguments after `--`.
        self.assertEqual(
            rc.normalize_flag_values(["--project", "--help"], ("--project",)),
            ["--project", "--help"],
        )
        self.assertEqual(
            rc.normalize_flag_values(["--project", "-h"], ("--project",)),
            ["--project", "-h"],
        )
        self.assertEqual(
            rc.normalize_flag_values(
                ["--other", "-slug", "--", "--project", "-slug"], ("--project",)
            ),
            ["--other", "-slug", "--", "--project", "-slug"],
        )


if __name__ == "__main__":
    unittest.main()
