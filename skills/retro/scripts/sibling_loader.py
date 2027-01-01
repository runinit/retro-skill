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
