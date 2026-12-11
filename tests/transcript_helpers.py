# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH

"""Shared helpers for the transcript adapter tests: load, read, detect."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "retro" / "scripts"
DETECTOR = SCRIPTS / "detect-mechanical.py"


def load_script(filename: str) -> ModuleType:
    """A script of skills/retro/scripts, executed as a module."""
    path = SCRIPTS / filename
    spec = importlib.util.spec_from_file_location(path.stem.replace("-", "_"), path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def blocks(lines: list[str], kind: str) -> list[dict]:
    """The content blocks of one kind in rendered JSONL lines.

    A `system` event (a T3 child or provider-error note) has no message."""
    return [
        block
        for line in lines
        for block in json.loads(line).get("message", {}).get("content", [])
        if block["type"] == kind
    ]


def detect_file(path: Path, *extra: str) -> dict:
    """detect-mechanical.py's JSON report for a transcript file."""
    result = subprocess.run(
        [
            sys.executable,
            str(DETECTOR),
            "--transcript-file",
            str(path),
            "--output-format",
            "json",
            *extra,
        ],
        capture_output=True,
        # Exit 2 is the detector's answer for an unsupported transcript; the
        # report on stdout says why, and the tests assert on it.
        check=False,
    )
    return json.loads(result.stdout)


def detect(lines: list[str], *extra: str) -> dict:
    """detect-mechanical.py's JSON report for rendered JSONL lines."""
    with tempfile.TemporaryDirectory() as directory:
        session = Path(directory) / "session.jsonl"
        session.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return detect_file(session, *extra)
