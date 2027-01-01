#!/usr/bin/env -S uv run --script
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH
#
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

"""
find-org-skills.py — discover every skill available to the user, installed or not.

Reads the marketplaces Claude Code has configured (~/.claude/plugins/
known_marketplaces.json) and each one's locally-cloned catalogue
(<installLocation>/.claude-plugin/marketplace.json), then marks which catalogue
entries are actually installed (~/.claude/plugins/installed_plugins.json, with
the plugin cache as fallback).

On Codex, reads `codex plugin list --json` (with a bounded timeout) plus
standalone skills in `<codex-home>/skills`, `~/.agents/skills`, and
repo-local `.agents/skills` under `--project` (or the current working
directory). Uses the CLI's recorded enabled plugin version; a CLI that cannot
be read is reported as standalone-only, and a CLI answer with a warning on
stderr as partial-cli, not a complete catalogue.

On Antigravity, reads local skills from `~/.gemini/config/skills`,
`~/.gemini/config/plugins/*/skills`, `~/.agents/skills`, optional
`$ANTIGRAVITY_APP_DATA_DIR/builtin/skills`, optional `$GEMINI_HOME`
(`antigravity-acp/builtin/skills`, `config/skills`, `config/plugins/*/skills`),
and repo-local `.agents/skills` and `.claude/skills` under `--project` (or the
current working directory).

On T3 Code, keeps no catalogue of its own: reads the union of the skill roots
of the agents it runs (`~/.agents/skills`, `<codex-home>/skills`, `~/.claude/skills`,
`~/.config/opencode/skills`, `~/.gemini/config/skills`,
`~/.gemini/config/plugins/*/skills`, `~/.config/muse/skills`, and optional
`$ANTIGRAVITY_APP_DATA_DIR` / `$GEMINI_HOME` roots), plus repo-local
`.agents/skills` and `.claude/skills` under `--project` (or the current working
directory). Under `--host auto`, `T3CODE_THREAD_ID` takes precedence over
Codex and Antigravity markers so agents launched inside T3 resolve to `t3`.

Two descriptions exist for a skill, written for two readers. The catalogue
`description` is a listing summary for a human browsing plugins. The
`description` in the skill's own SKILL.md frontmatter is the routing text an
agent reads to decide whether to load the skill — and it is the only text that
answers "does a skill claim work X". Measured over one org marketplace they
differ for 37 of 38 skills (retro-skill#83). So for an installed plugin this
script reads every `skills/*/SKILL.md` under its install path and emits one
entry per skill carrying the routing description (`description_source:
"skill"`); a plugin that is not installed has no SKILL.md on disk, so its
entry carries the catalogue text and says so (`description_source:
"catalogue"`). `catalogue_description` is always present.

Offline by design: the catalogue manifests are kept in sync on disk by Claude
Code, so no network or `gh` auth is required. Generic by design: it reads
whatever marketplaces are configured, never a hardcoded org.

Usage:
    uv run find-org-skills.py [--host auto|claude|codex|antigravity|t3] \
        [--claude-home PATH | --codex-home PATH] [--project PATH] \
        [--output-format json|text]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

# This script's own directory is on sys.path when it runs; the tests load it by
# path, so they add scripts/ themselves.
try:
    from host_registry import detect_host
except ImportError:  # pragma: no cover - only when loaded outside its directory
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from host_registry import detect_host


CODEX_CLI_TIMEOUT_SECONDS = 5
_GIT_ENV_STRIP = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_COMMON_DIR",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
)
_USERINFO_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*://)[^/?#]*@")


def _load_json(path: Path) -> Any | None:
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return None


def _version_key(name: str) -> tuple[Any, ...]:
    """Sort key that orders '1.10.0' after '1.9.1' (plain string sort does not).

    Each segment is tagged numeric-or-not before comparison. A tuple mixing
    bare ints and strs raises TypeError the moment one cache directory is not
    a plain version ('latest', 'dev', 'v1.0.0' beside '1.2.3'), and that
    exception would come out of `sorted()` and take the whole scan down.
    """
    return tuple(
        (0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"[.\-+]", name)
    )


def _installed_plugins(claude_home: Path) -> dict[tuple[str, str], Path | None]:
    """Installed plugins as {(marketplace, plugin): install path}.

    Primary source is installed_plugins.json (v2: `plugins` keyed
    `<plugin>@<marketplace>`, each a list of installs with `installPath`) — the
    record Claude Code writes on install, naming the version actually in use.
    Fallback is the plugin cache (cache/<marketplace>/<plugin>/<version>/), which
    can hold several versions of one plugin; the highest is taken then. The cache
    is keyed by plugin name, matching catalogue plugin names. ~/.claude/skills is
    deliberately NOT consulted: it is keyed by individual *skill* name (a
    multi-skill plugin installs skills whose names differ from the plugin), so
    mixing the two namespaces produces both false negatives and false positives.
    """
    installed = _recorded_installs(claude_home)
    for key, path in _cached_installs(claude_home).items():
        # A recorded plugin whose installPath no longer resolves is exactly the
        # case the cache is a fallback for, so the test is "do we already have a
        # path", not "is the key present".
        if not installed.get(key):
            installed[key] = path
    return installed


def _recorded_install_path(installs: Any) -> Path | None:
    """The first installPath in one installed_plugins.json record that exists."""
    if not isinstance(installs, list):
        return None
    for entry in installs:
        if not isinstance(entry, dict) or not entry.get("installPath"):
            continue
        candidate = Path(entry["installPath"])
        if candidate.is_dir():
            return candidate
    return None


def _recorded_installs(claude_home: Path) -> dict[tuple[str, str], Path | None]:
    """{(marketplace, plugin): install path} from installed_plugins.json (v2)."""
    record = _load_json(claude_home / "plugins" / "installed_plugins.json")
    plugins = record.get("plugins") if isinstance(record, dict) else None
    if not isinstance(plugins, dict):
        return {}
    out: dict[tuple[str, str], Path | None] = {}
    for key, installs in plugins.items():
        if "@" not in key:
            continue
        name, mp = key.rsplit("@", 1)
        out[(mp, name)] = _recorded_install_path(installs)
    return out


def _cached_installs(claude_home: Path) -> dict[tuple[str, str], Path | None]:
    """{(marketplace, plugin): highest cached version} from the plugin cache."""
    cache = claude_home / "plugins" / "cache"
    if not cache.is_dir():
        return {}
    out: dict[tuple[str, str], Path | None] = {}
    for mp_dir in cache.iterdir():
        if not mp_dir.is_dir():
            continue
        for plugin in mp_dir.iterdir():
            if not plugin.is_dir():
                continue
            versions = sorted(
                (v for v in plugin.iterdir() if v.is_dir()),
                key=lambda v: _version_key(v.name),
            )
            out[(mp_dir.name, plugin.name)] = versions[-1] if versions else None
    return out


_FRONTMATTER_KEY = re.compile(r"^([A-Za-z0-9_-]+):(.*)$")


def _frontmatter(text: str) -> dict[str, str]:
    """Top-level scalar fields of a SKILL.md frontmatter, without PyYAML.

    Handles plain, single-quoted (with `''`), double-quoted (with backslash
    escapes) and block scalars (`|`, `>`, with `-`/`+` chomping), on the key's
    line or starting on the next indented line, and over several lines.
    Nested mappings (e.g. `metadata:`) and sequences are skipped. Enough for
    `name` and `description`, which the Agent Skills spec defines as scalars.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    fields: dict[str, str] = {}
    i = 1
    while i < len(lines) and lines[i].strip() != "---":
        m = _FRONTMATTER_KEY.match(lines[i])
        if m:
            fields[m.group(1)], i = _value(lines, i + 1, m.group(2).strip())
        else:
            i += 1
    return fields


def _value(lines: list[str], i: int, raw: str) -> tuple[str, int]:
    """The value of a key whose line held ``raw``, and the index after it."""
    if not raw:
        # The value may start on the next, indented line. An indented
        # `key:` there opens a nested mapping (`metadata:`) and `- ` a
        # sequence (`allowed-tools:`); both are skipped.
        if (
            i >= len(lines)
            or not _is_continuation(lines[i])
            or _NESTED_KEY.match(lines[i])
            or lines[i].lstrip().startswith("- ")
        ):
            return "", i
        raw, i = lines[i].strip(), i + 1
    if raw[:1] in ("|", ">"):
        return _block_scalar(lines, i, raw[0] == ">")
    if raw[:1] in ("'", '"'):
        return _quoted_scalar(lines, i, raw)
    # A plain scalar continues on indented lines, folded with spaces.
    parts = [_plain_scalar(raw)]
    while i < len(lines) and _is_continuation(lines[i]):
        parts.append(_plain_scalar(lines[i].strip()))
        i += 1
    return " ".join(p for p in parts if p), i


_NESTED_KEY = re.compile(r"^\s+[A-Za-z0-9_-]+:(\s|$)")


def _is_continuation(line: str) -> bool:
    """An indented, non-empty line: part of the value of the key above."""
    return line.startswith((" ", "\t")) and bool(line.strip()) and line.strip() != "---"


def _block_scalar(lines: list[str], start: int, fold: bool) -> tuple[str, int]:
    """A `|`/`>` block's text, and the index of the first line after it."""
    block: list[str] = []
    i = start
    while i < len(lines) and (lines[i].startswith((" ", "\t")) or not lines[i].strip()):
        if lines[i].strip() == "---":
            break
        block.append(lines[i].strip())
        i += 1
    joined = " ".join(b for b in block if b) if fold else "\n".join(block)
    return joined.strip(), i


_DOUBLE_QUOTED_ESCAPES = {
    "n": "\n",
    "t": "\t",
    "\\": "\\",
    '"': '"',
    "/": "/",
    " ": " ",
}


def _quoted_scalar(lines: list[str], i: int, raw: str) -> tuple[str, int]:
    """A quoted scalar starting with ``raw``, and the index after its last line.

    The value may continue on the following indented lines; YAML folds each
    line break into one space. Inside `'`, `''` is a literal quote. Inside `"`,
    a backslash escapes the next character (`\\"`, `\\\\`, `\\n`, `\\t`).
    """
    quote, text, out = raw[0], raw[1:], []
    while True:
        part, closed = _quoted_line(text, quote)
        out.append(part)
        if closed:
            return "".join(out), i
        # No closing quote on this line: fold in the next indented line.
        if i >= len(lines) or not _is_continuation(lines[i]):
            return "".join(out).rstrip(), i
        out.append(" ")
        text = lines[i].strip()
        i += 1


def _quoted_line(text: str, quote: str) -> tuple[str, bool]:
    """One line of a quoted scalar, decoded, and whether its closing quote came."""
    out: list[str] = []
    pos = 0
    while pos < len(text):
        ch, nxt = text[pos], text[pos + 1 : pos + 2]
        if ch == quote and not (quote == "'" and nxt == "'"):
            return "".join(out), True
        if (quote == "'" and ch == "'") or (quote == '"' and ch == "\\" and nxt):
            # `''` inside single quotes, a backslash escape inside double quotes.
            out.append(_DOUBLE_QUOTED_ESCAPES.get(nxt, nxt) if quote == '"' else "'")
            pos += 2
            continue
        out.append(ch)
        pos += 1
    return "".join(out), False


def _plain_scalar(raw: str) -> str:
    """A plain scalar, minus a trailing ` # comment`.

    `\\s#` rather than `\\s+#`: the quantified form backtracks super-linearly
    over a run of whitespace (Sonar S8786), and both cut at the same place once
    the result is stripped.
    """
    m = re.search(r"\s#", raw)
    return (raw[: m.start()] if m else raw).strip()


def _skill_files(
    install_path: Path, manifest_dirs: tuple[str, ...] = (".claude-plugin",)
) -> list[Path]:
    """Every SKILL.md a plugin ships, honouring its manifest's `skills` field.

    `.claude-plugin/plugin.json` may point at skill directories explicitly
    (`["./skills/x"]`) or at one directory holding several (`"./.claude/skills/"`);
    without a manifest entry the spec default `skills/*/SKILL.md` applies.
    Codex plugins keep the same manifest in `.codex-plugin/plugin.json`; the
    first manifest directory in `manifest_dirs` that holds one is read.
    """
    manifest = None
    for manifest_dir in manifest_dirs:
        manifest = _load_json(install_path / manifest_dir / "plugin.json")
        if isinstance(manifest, dict):
            break
    declared = manifest.get("skills") if isinstance(manifest, dict) else None
    if isinstance(declared, str):
        declared = [declared]
    if not isinstance(declared, list) or not declared:
        return sorted(install_path.glob("skills/*/SKILL.md"))
    files: list[Path] = []
    root = install_path.resolve()
    for entry in declared:
        if not isinstance(entry, str):
            continue
        target = (install_path / re.sub(r"^\./", "", entry)).resolve()
        # A plugin manifest is third-party data. An absolute entry, or one with
        # `..`, would otherwise make this read a SKILL.md outside the plugin the
        # manifest describes and publish its description as that plugin's.
        if target != root and root not in target.parents:
            continue
        if target.is_file():
            files.append(target)
        elif (target / "SKILL.md").is_file():
            files.append(target / "SKILL.md")
        elif target.is_dir():
            files.extend(sorted(target.glob("*/SKILL.md")))
    return files


def _installed_skills(install_path: Path) -> list[tuple[str, str]]:
    """(skill name, routing description) for every SKILL.md a plugin ships."""
    out: list[tuple[str, str]] = []
    for skill_md in _skill_files(install_path):
        try:
            fm = _frontmatter(skill_md.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        out.append((fm.get("name") or skill_md.parent.name, fm.get("description", "")))
    return out


def _repo_url(source: Any) -> str:
    """Derive a repo URL from a `source` object, or '' if it has none.

    Handles `{repo: "owner/name"}` (GitHub shorthand), an already-resolved
    `repo`/`url` (full URL or SSH spec, returned as-is), and ignores relative
    string sources (monorepo paths) — the caller falls back to the
    marketplace-level source for those.
    """
    if not isinstance(source, dict):
        return ""
    repo = source.get("repo")
    if isinstance(repo, str) and repo:
        first = repo.split("/", 1)[0]
        if "://" in repo or repo.startswith("git@") or ":" in first:
            return repo  # already a full URL / SSH spec
        return f"https://github.com/{repo}"
    url = source.get("url")
    return url if isinstance(url, str) else ""


def collect(claude_home: Path) -> list[dict[str, Any]]:
    known = _load_json(claude_home / "plugins" / "known_marketplaces.json")
    if not isinstance(known, dict):
        return []
    installed = _installed_plugins(claude_home)
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for mp_name, mp in known.items():
        if not isinstance(mp, dict):
            continue
        loc = mp.get("installLocation")
        if not loc:
            continue
        manifest = _load_json(Path(loc) / ".claude-plugin" / "marketplace.json")
        if not isinstance(manifest, dict):
            continue
        # Fallback for monorepo marketplaces whose plugins use relative-path
        # sources: resolve to the marketplace's own repository.
        mp_url = _repo_url(mp.get("source"))
        for plugin in manifest.get("plugins", []):
            if not isinstance(plugin, dict):
                continue
            name = plugin.get("name") or ""
            if not name or (mp_name, name) in seen:
                continue
            seen.add((mp_name, name))
            catalogue = plugin.get("description") or ""
            base = {
                "plugin": name,
                "catalogue_description": catalogue,
                "repo_url": _repo_url(plugin.get("source")) or mp_url,
                "marketplace": mp_name,
                "category": plugin.get("category") or "",
                "installed": (mp_name, name) in installed,
            }
            install_path = installed.get((mp_name, name))
            skills = _installed_skills(install_path) if install_path else []
            if not skills:
                out.append(
                    {
                        "name": name,
                        "skill": "",
                        "description": catalogue,
                        "description_source": "catalogue",
                        **base,
                    }
                )
                continue
            # A multi-skill plugin qualifies every one of its skills, including
            # the one whose name matches the plugin: `foo` and `foo:bar` in one
            # listing reads as two plugins.
            bare = len(skills) == 1
            for skill, description in skills:
                out.append(
                    {
                        "name": name if bare and skill == name else f"{name}:{skill}",
                        "skill": skill,
                        "description": description,
                        "description_source": "skill",
                        **base,
                    }
                )
    out.sort(key=lambda s: (not s["installed"], s["marketplace"], s["name"]))
    return out


def _antigravity_roots(
    user_home: Path, environ: Mapping[str, str]
) -> list[tuple[Path, tuple[str, ...]]]:
    """Antigravity user and env-configured skill roots."""
    roots: list[tuple[Path, tuple[str, ...]]] = [
        (user_home / ".gemini" / "config" / "skills", ("*/SKILL.md",)),
        (user_home / ".gemini" / "config" / "plugins", ("*/skills/*/SKILL.md",)),
    ]
    if environ.get("ANTIGRAVITY_APP_DATA_DIR"):
        roots.append(
            (
                Path(environ["ANTIGRAVITY_APP_DATA_DIR"]) / "builtin" / "skills",
                ("*/SKILL.md",),
            )
        )
    if environ.get("GEMINI_HOME"):
        gemini_home = Path(environ["GEMINI_HOME"])
        roots.extend(
            (
                (
                    gemini_home / "antigravity-acp" / "builtin" / "skills",
                    ("*/SKILL.md",),
                ),
                (gemini_home / "config" / "skills", ("*/SKILL.md",)),
                (gemini_home / "config" / "plugins", ("*/skills/*/SKILL.md",)),
            )
        )
    return roots


def skill_roots_for_host(
    host: str,
    user_home: Path,
    project_root: Path | None = None,
    environ: Mapping[str, str] | None = None,
    codex_home: Path | None = None,
) -> tuple[tuple[Path, tuple[str, ...]], ...]:
    """Canonical `(root, glob_patterns)` table for codex, antigravity, and t3."""
    env = {} if environ is None else environ
    codex_root = codex_home or Path(env.get("CODEX_HOME") or str(user_home / ".codex"))
    if host == "codex":
        roots: list[tuple[Path, tuple[str, ...]]] = [
            (codex_root / "skills", ("*/SKILL.md", ".system/*/SKILL.md")),
            (user_home / ".agents" / "skills", ("*/SKILL.md",)),
        ]
        if project_root is not None:
            roots.append((project_root / ".agents" / "skills", ("*/SKILL.md",)))
        return tuple(dict.fromkeys(roots))
    if host == "antigravity":
        ag_roots = _antigravity_roots(user_home, env)
        roots = [
            *ag_roots[:2],
            (user_home / ".agents" / "skills", ("*/SKILL.md",)),
            *ag_roots[2:],
        ]
    elif host == "t3":
        roots = [
            (user_home / ".agents" / "skills", ("*/SKILL.md",)),
            (codex_root / "skills", ("*/SKILL.md", ".system/*/SKILL.md")),
            (user_home / ".claude" / "skills", ("*/SKILL.md",)),
            (user_home / ".config" / "opencode" / "skills", ("*/SKILL.md",)),
            (user_home / ".config" / "muse" / "skills", ("*/SKILL.md",)),
            (
                user_home / ".t3" / "userdata" / "providers" / "antigravity",
                (
                    "*/antigravity-acp/builtin/skills/*/SKILL.md",
                    "*/config/plugins/*/skills/*/SKILL.md",
                ),
            ),
            *_antigravity_roots(user_home, env),
        ]
    else:
        raise ValueError(f"unsupported host: {host!r}")
    if project_root is not None:
        roots.extend(
            (
                (project_root / ".agents" / "skills", ("*/SKILL.md",)),
                (project_root / ".claude" / "skills", ("*/SKILL.md",)),
            )
        )
    return tuple(dict.fromkeys(roots))


def installed_search_dirs(
    host: str,
    user_home: Path,
    project_root: Path | None = None,
    environ: Mapping[str, str] | None = None,
    claude_home: Path | None = None,
    codex_home: Path | None = None,
) -> list[Path]:
    """Existing directories to scan for installed `<dir>/*/SKILL.md` skills."""
    env = {} if environ is None else environ
    candidates: list[Path] = []
    if host == "claude":
        claude_root = claude_home or Path(
            env.get("CLAUDE_HOME") or str(user_home / ".claude")
        )
        if project_root is not None:
            candidates.append(project_root / ".claude" / "skills")
        candidates.append(claude_root / "skills")
        candidates.extend(sorted(claude_root.glob("plugins/cache/*/*/*/skills")))
        candidates.extend(sorted(claude_root.glob("plugins/cache/*/*/skills")))
    else:
        for root, patterns in skill_roots_for_host(
            host,
            user_home,
            project_root=project_root,
            environ=env,
            codex_home=codex_home,
        ):
            for pattern in patterns:
                if pattern == "*/SKILL.md":
                    candidates.append(root)
                elif pattern.endswith("/*/SKILL.md"):
                    candidates.extend(
                        sorted(root.glob(pattern.removesuffix("/*/SKILL.md")))
                    )
    return list(dict.fromkeys(p for p in candidates if p.is_dir()))


def _clean_git_env(environ: Mapping[str, str]) -> dict[str, str]:
    """Copy environ without git hook variables that outrank `git -C`."""
    return {k: v for k, v in environ.items() if k not in _GIT_ENV_STRIP}


def _strip_userinfo(url: str) -> str:
    """Remove any embedded userinfo (e.g. token) from a URL's authority."""
    return _USERINFO_RE.sub(r"\1", url)


def _find_plugin_root(skill_root: Path) -> Path | None:
    """Walk up from skill_root looking for .claude-plugin/, composer.json, or .git."""
    current = skill_root
    while current.parent != current:
        if (
            (current / ".claude-plugin").is_dir()
            or (current / "composer.json").is_file()
            or (current / ".git").exists()
        ):
            return current
        current = current.parent
    return None


def _git_remote_origin(root: Path, git_env: dict[str, str]) -> str:
    """Return remote.origin.url if root holds a git repo/worktree, else ''."""
    if not (root / ".git").exists():
        return ""
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "config", "--get", "remote.origin.url"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=CODEX_CLI_TIMEOUT_SECONDS,
            env=git_env,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def _extract_repo_url(
    skill_dir: Path, plugin_root: Path, environ: Mapping[str, str]
) -> str:
    """Find a skill's source repo URL from plugin metadata or git remote."""
    resolved_root = skill_dir.resolve()
    real_plugin_root = _find_plugin_root(resolved_root) or plugin_root

    plugin_json = _load_json(real_plugin_root / ".claude-plugin" / "plugin.json")
    if isinstance(plugin_json, dict):
        repo = plugin_json.get("repository")
        if isinstance(repo, str) and repo:
            return _strip_userinfo(repo.strip())

    composer_json = _load_json(real_plugin_root / "composer.json")
    if isinstance(composer_json, dict):
        support = composer_json.get("support")
        source = support.get("source") if isinstance(support, dict) else None
        url = (
            source
            if isinstance(source, str) and source
            else composer_json.get("homepage")
        )
        if isinstance(url, str) and url:
            return _strip_userinfo(url.strip())

    git_env = _clean_git_env(environ)
    for root in (resolved_root, real_plugin_root):
        url = _git_remote_origin(root, git_env)
        if url:
            return _strip_userinfo(url)
    return ""


def collect_installed_details(
    host: str,
    user_home: Path,
    project_root: Path | None = None,
    environ: Mapping[str, str] | None = None,
    claude_home: Path | None = None,
    codex_home: Path | None = None,
) -> list[dict[str, str]]:
    """Collect installed skills as {name, path, description, repo_url} dicts."""
    env = {} if environ is None else environ
    if host == "auto":
        host = detect_host(
            env,
            claude_home_given=claude_home is not None or bool(env.get("CLAUDE_HOME")),
            codex_home_given=codex_home is not None,
        )
    dedupe = host != "claude"
    seen: set[str] = set()
    rows: list[dict[str, str]] = []
    for base in installed_search_dirs(
        host,
        user_home,
        project_root=project_root,
        environ=env,
        claude_home=claude_home,
        codex_home=codex_home,
    ):
        try:
            entries = sorted(base.iterdir())
        except OSError:
            continue
        is_plugin_cache = "/plugins/cache/" in base.as_posix()
        for skill_dir in entries:
            if skill_dir.name.startswith(".") or not skill_dir.is_dir():
                continue
            skill_md = skill_dir / "SKILL.md"
            if not skill_md.is_file():
                continue
            if dedupe:
                real = os.path.realpath(skill_md)
                if real in seen:
                    continue
            try:
                text = skill_md.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if dedupe:
                seen.add(real)
            plugin_root = base.parent if is_plugin_cache else skill_dir
            rows.append(
                {
                    "name": skill_dir.name,
                    "path": str(skill_dir),
                    "description": _frontmatter(text).get("description", ""),
                    "repo_url": _extract_repo_url(skill_dir, plugin_root, env),
                }
            )
    return rows


def collect_codex(
    codex_home: Path,
    plugins: dict[str, Any],
    user_home: Path,
    coverage: str = "native-cli-and-local-skills",
    project_root: Path | None = None,
) -> list[dict[str, Any]]:
    """Native CLI catalogue plus standalone skills; never guess cache versions."""
    roots = skill_roots_for_host(
        "codex", user_home, project_root=project_root, codex_home=codex_home
    )
    return _collect_codex(
        codex_home,
        plugins,
        user_home,
        coverage,
        "codex",
        roots,
    )


def collect_antigravity(
    user_home: Path,
    project_root: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Every local skill visible to Antigravity, deduplicated by real path."""
    roots = skill_roots_for_host(
        "antigravity", user_home, project_root=project_root, environ=environ
    )
    return _collect_codex(
        user_home / ".codex", {}, user_home, "local-skills", "antigravity", roots
    )


def collect_t3(
    user_home: Path,
    project_root: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Every skill the agents T3 Code runs can see, from their own roots.

    T3 Code drives several providers and keeps no skill catalogue of its own,
    so the union of the providers' skill directories (and repo-local skills
    under ``project_root`` when given) is the honest answer; a provider T3 has
    not configured simply contributes nothing.
    """
    roots = skill_roots_for_host(
        "t3", user_home, project_root=project_root, environ=environ
    )
    return _collect_codex(
        user_home / ".codex", {}, user_home, "local-skills", "t3", roots
    )


def _text(value: Any) -> str:
    # CLI output is third-party data: a JSON null or a number in a text
    # field must not reach the sort below, where it would raise TypeError.
    return value if isinstance(value, str) else ""


def _plugin_skill_entries(
    codex_home: Path,
    plugins: dict[str, Any],
    marketplace: str,
    coverage: str,
) -> tuple[list[tuple[Path, dict[str, Any], bool]], list[dict[str, Any]]]:
    """Resolve installed and available Codex plugin skills and catalogue fallbacks."""
    skill_files: list[tuple[Path, dict[str, Any], bool]] = []
    catalogue_entries: list[dict[str, Any]] = []
    for group in ("installed", "available"):
        for entry in plugins.get(group, []):
            if not isinstance(entry, dict) or (
                group == "installed" and not entry.get("enabled", True)
            ):
                continue
            entry = {**entry, "installed": group == "installed"}
            source = entry.get("source")
            if not isinstance(source, dict):
                source = {}
            base = None
            if source.get("source") == "local" and isinstance(source.get("path"), str):
                base = Path(source["path"])
            elif group == "installed":
                parts = [entry.get(k) for k in ("marketplaceName", "name", "version")]
                if all(
                    isinstance(p, str)
                    and p not in ("", ".", "..")
                    and "/" not in p
                    and "\\" not in p
                    for p in parts
                ):
                    base = codex_home / "plugins" / "cache" / Path(*parts)  # ty: ignore[invalid-argument-type]  # all() above checked each part is a str
            files = (
                _skill_files(base, (".codex-plugin", ".claude-plugin")) if base else []
            )
            for path in files:
                skill_files.append((path, entry, len(files) == 1))
            if not files:
                catalogue_entries.append(
                    {
                        "name": _text(entry.get("name")),
                        "plugin": _text(entry.get("name")),
                        "skill": "",
                        "description": _text(entry.get("description")),
                        "description_source": "catalogue",
                        "catalogue_description": _text(entry.get("description")),
                        "repo_url": _repo_url(source),
                        "marketplace": _text(entry.get("marketplaceName"))
                        or marketplace,
                        "category": _text(entry.get("category")),
                        "installed": entry["installed"],
                        "coverage": coverage,
                    }
                )
    return skill_files, catalogue_entries


def _collect_codex(
    codex_home: Path,
    plugins: dict[str, Any],
    user_home: Path,
    coverage: str,
    marketplace: str,
    skill_roots: tuple[tuple[Path, tuple[str, ...]], ...],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[Path] = set()

    def add(
        path: Path, plugin: dict[str, Any] | None = None, bare: bool = True
    ) -> None:
        resolved = path.resolve()
        if resolved in seen:
            return
        try:
            fm = _frontmatter(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return
        seen.add(resolved)
        skill = _text(fm.get("name")) or path.parent.name
        plugin = plugin or {}
        name = _text(plugin.get("name"))
        out.append(
            {
                # As in `collect`: a multi-skill plugin qualifies every skill,
                # including the one named like the plugin.
                "name": f"{name}:{skill}"
                if name and not (bare and name == skill)
                else skill,
                "plugin": name,
                "skill": skill,
                "description": _text(fm.get("description")),
                "description_source": "skill",
                "catalogue_description": _text(plugin.get("description")),
                "repo_url": _repo_url(plugin.get("source")),
                "marketplace": _text(plugin.get("marketplaceName")) or marketplace,
                "category": _text(plugin.get("category")),
                "installed": plugin.get("installed", True),
                "path": str(path),
                "coverage": coverage,
            }
        )

    # Plugins first: a plugin skill that also sits in a standalone root keeps
    # its plugin label, and the standalone pass skips it by resolved path.
    plugin_files, catalogue_entries = _plugin_skill_entries(
        codex_home, plugins, marketplace, coverage
    )
    for path, entry, bare in plugin_files:
        add(path, entry, bare=bare)
    out.extend(catalogue_entries)
    # One level deep, as the Claude reader reads `skills/*/SKILL.md`: a skill
    # may ship a SKILL.md template in its own assets, which is not a skill.
    for root, patterns in skill_roots:
        for pattern in patterns:
            for path in sorted(root.glob(pattern)):
                add(path)
    return sorted(out, key=lambda s: (not s["installed"], s["marketplace"], s["name"]))


def codex_catalogue(
    codex_home: Path, user_home: Path, project_root: Path | None = None
) -> list[dict[str, Any]]:
    try:
        result = subprocess.run(
            ["codex", "plugin", "list", "--json"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=True,
            timeout=CODEX_CLI_TIMEOUT_SECONDS,
            env={**os.environ, "CODEX_HOME": str(codex_home)},
        )
        plugins = json.loads(result.stdout)
        if not isinstance(plugins, dict):
            raise TypeError("catalogue must be an object")
        if any(
            not isinstance(plugins.get(key, []), list)
            for key in ("installed", "available")
        ):
            raise TypeError("catalogue groups must be arrays")
    except (OSError, subprocess.SubprocessError, ValueError, TypeError) as exc:
        detail = getattr(exc, "stderr", None) or ""
        # TimeoutExpired carries bytes even with text=True.
        if isinstance(detail, bytes):
            detail = detail.decode("utf-8", errors="replace")
        detail = detail.strip()
        print(
            f"Codex plugin catalogue unavailable ({type(exc).__name__}); standalone skills only."
            + (f" CLI said: {detail}" if detail else ""),
            file=sys.stderr,
        )
        return collect_codex(
            codex_home, {}, user_home, "standalone-only", project_root=project_root
        )
    # The CLI exits 0 with an empty remote list when a marketplace cannot be
    # read (a 401, for example) and says so only on stderr; that answer is
    # partial, so it is forwarded and labelled as such.
    warning = (result.stderr or "").strip()
    if warning:
        print(f"Codex plugin catalogue incomplete: {warning}", file=sys.stderr)
        return collect_codex(
            codex_home, plugins, user_home, "partial-cli", project_root=project_root
        )
    return collect_codex(codex_home, plugins, user_home, project_root=project_root)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--host",
        choices=("auto", "claude", "codex", "antigravity", "t3"),
        default="auto",
    )
    parser.add_argument("--claude-home", type=Path)
    parser.add_argument("--codex-home", type=Path)
    parser.add_argument("--project", type=Path, default=None)
    parser.add_argument("--installed-details", action="store_true")
    parser.add_argument("--output-format", choices=["json", "text"], default="json")
    args = parser.parse_args()

    if args.installed_details:
        skills = collect_installed_details(
            args.host,
            Path.home(),
            project_root=args.project,
            environ=os.environ,
            claude_home=args.claude_home,
            codex_home=args.codex_home,
        )
        print(json.dumps(skills, indent=2, ensure_ascii=False))
        return 0

    host = args.host
    if host == "auto":
        # The markers and their precedence live in host_registry.py.
        host = detect_host(
            os.environ,
            claude_home_given=args.claude_home is not None,
            codex_home_given=args.codex_home is not None,
        )
    project_root = args.project or Path.cwd()
    if host == "antigravity":
        skills = collect_antigravity(Path.home(), project_root, environ=os.environ)
    elif host == "t3":
        skills = collect_t3(Path.home(), project_root, environ=os.environ)
    elif host == "codex":
        skills = codex_catalogue(
            args.codex_home
            or Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))),
            Path.home(),
            project_root=project_root,
        )
    else:
        skills = collect(args.claude_home or Path.home() / ".claude")

    if args.output_format == "text":
        if not skills:
            print("no configured marketplaces found")
        for s in skills:
            flag = "installed" if s["installed"] else "AVAILABLE (not installed)"
            source = (
                "routing text"
                if s["description_source"] == "skill"
                else "catalogue text"
            )
            print(
                f"[{flag} · {source}] {s['name']} ({s['marketplace']}) — "
                f"{s['description'][:80]}"
            )
        return 0

    print(json.dumps(skills, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
