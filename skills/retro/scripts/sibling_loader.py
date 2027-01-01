# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH
"""Load a sibling script by path.

The scripts in this directory have hyphenated names, so `import` cannot reach
them; a script that reuses another one loads it from its file instead.
"""

from __future__ import annotations

import functools
import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any


@functools.cache
def _load_path(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(path.stem.replace("-", "_"), path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_sibling(caller: str, filename: str) -> ModuleType:
    """The script *filename* next to *caller* (pass `__file__`), executed as a module."""
    path = (Path(caller).resolve().parent / filename).resolve()
    return _load_path(path)


class AdapterRefusal(ValueError):
    """Raised when a native transcript adapter recognises rows and refuses them."""

    def __init__(self, adapter: str, detail: str) -> None:
        self.adapter = adapter
        self.detail = detail
        super().__init__(f"{adapter}: {detail}")


NATIVE_ADAPTERS: tuple[tuple[str, str], ...] = (
    ("antigravity-transcript.py", "is_antigravity_rows"),
    ("t3code-transcript.py", "is_t3_rows"),
    ("codex-transcript.py", "is_codex_rows"),
)


def normalize_native_rows(
    caller: str,
    rows: list[dict[str, Any]],
    source_path: Path | None = None,
) -> list[dict[str, Any]] | None:
    """Normalize rows via the first matching native adapter, or return None."""
    for name, predicate in NATIVE_ADAPTERS:
        adapter = load_sibling(caller, name)
        if not getattr(adapter, predicate)(rows):
            continue
        try:
            return adapter.normalize_events(rows, source_path=source_path)
        except ValueError as error:
            raise AdapterRefusal(name, str(error)) from error
    return None
