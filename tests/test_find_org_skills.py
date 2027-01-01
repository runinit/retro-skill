#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH

"""Unit tests for skills/retro/scripts/find-org-skills.py (org+installed skill discovery)."""

from __future__ import annotations

import importlib.util
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from git_env import clean_git_env

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load():
    path = REPO_ROOT / "skills" / "retro" / "scripts" / "find-org-skills.py"
    spec = importlib.util.spec_from_file_location("find_org_skills", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fos = _load()


def _make_home() -> Path:
    """Build a synthetic ~/.claude with two marketplaces and one installed plugin."""
    home = Path(tempfile.mkdtemp())
    plugins = home / "plugins"
    alpha_skill = plugins / "cache" / "gh-mp" / "alpha" / "1.0.0" / "skills" / "alpha"
    alpha_skill.mkdir(parents=True)
    (alpha_skill / "SKILL.md").write_text(
        '---\nname: alpha\ndescription: "Use when routing alpha work"\n---\n# Alpha\n',
        encoding="utf-8",
    )
    # marketplace A (github source) — alpha installed, beta not
    mp_a = plugins / "marketplaces" / "gh-mp" / ".claude-plugin"
    mp_a.mkdir(parents=True)
    (mp_a / "marketplace.json").write_text(
        json.dumps(
            {
                "name": "gh-mp",
                "plugins": [
                    {
                        "name": "alpha",
                        "description": "Alpha skill",
                        "source": {"source": "github", "repo": "org/alpha-skill"},
                        "category": "x",
                    },
                    {
                        "name": "beta",
                        "description": "Beta skill (ä ö ü)",
                        "source": {"source": "github", "repo": "org/beta-skill"},
                        "category": "y",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    # marketplace B (git url source) — gamma not installed
    mp_b = plugins / "marketplaces" / "git-mp" / ".claude-plugin"
    mp_b.mkdir(parents=True)
    (mp_b / "marketplace.json").write_text(
        json.dumps(
            {
                "name": "git-mp",
                "plugins": [
                    {
                        "name": "gamma",
                        "description": "Gamma skill",
                        "source": {
                            "source": "git",
                            "url": "git@example.com:org/gamma.git",
                        },
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    (plugins / "known_marketplaces.json").write_text(
        json.dumps(
            {
                "gh-mp": {
                    "source": {"source": "github", "repo": "org/gh-mp"},
                    "installLocation": str(plugins / "marketplaces" / "gh-mp"),
                },
                "git-mp": {
                    "source": {
                        "source": "git",
                        "url": "git@example.com:org/git-mp.git",
                    },
                    "installLocation": str(plugins / "marketplaces" / "git-mp"),
                },
            }
        ),
        encoding="utf-8",
    )
    return home


class FindOrgSkillsTest(unittest.TestCase):
    def setUp(self):
        self.home = _make_home()
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)

    def test_collect_all_marketplaces(self):
        skills = fos.collect(self.home)
        names = {s["name"] for s in skills}
        self.assertEqual(names, {"alpha", "beta", "gamma"})
        self.assertEqual(len({s["marketplace"] for s in skills}), 2)

    def test_installed_flag(self):
        by = {s["name"]: s for s in fos.collect(self.home)}
        self.assertTrue(by["alpha"]["installed"])  # present in cache
        self.assertFalse(by["beta"]["installed"])  # catalogue only
        self.assertFalse(by["gamma"]["installed"])

    def test_repo_url_github_and_git(self):
        by = {s["name"]: s for s in fos.collect(self.home)}
        self.assertEqual(by["alpha"]["repo_url"], "https://github.com/org/alpha-skill")
        self.assertEqual(by["gamma"]["repo_url"], "git@example.com:org/gamma.git")

    def test_available_not_installed_detectable(self):
        # the load-bearing capability: skills that exist org-wide but aren't here
        skills = fos.collect(self.home)
        available = [s["name"] for s in skills if not s["installed"]]
        self.assertIn("beta", available)
        self.assertIn("gamma", available)

    def test_missing_known_marketplaces_graceful(self):
        empty = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, empty, ignore_errors=True)
        self.assertEqual(fos.collect(empty), [])

    def test_missing_manifest_skipped(self):
        # a configured marketplace whose manifest is absent is skipped, not fatal
        shutil.rmtree(self.home / "plugins" / "marketplaces" / "git-mp")
        names = {s["name"] for s in fos.collect(self.home)}
        self.assertEqual(names, {"alpha", "beta"})

    def test_text_output_marks_availability_and_umlauts(self):
        out = _run_main(self.home, "text")
        self.assertIn("AVAILABLE (not installed)", out)
        self.assertIn("ä ö ü", out)  # verbatim description, no mojibake


def _cached_plugin(
    home: Path, mp: str, plugin: str, version: str, skills: dict[str, str]
):
    """Write <cache>/<mp>/<plugin>/<version>/skills/<skill>/SKILL.md per entry."""
    root = home / "plugins" / "cache" / mp / plugin / version
    for skill, description in skills.items():
        d = root / "skills" / skill
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            f"---\nname: {skill}\ndescription: {description}\n---\n# {skill}\n",
            encoding="utf-8",
        )
    return root


class RoutingDescriptionTest(unittest.TestCase):
    """#83: the description that routes is SKILL.md's, not the catalogue's."""

    def setUp(self):
        self.home = _make_home()
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)

    def test_installed_plugin_carries_skill_md_description(self):
        by = {s["name"]: s for s in fos.collect(self.home)}
        self.assertEqual(by["alpha"]["description"], "Use when routing alpha work")
        self.assertEqual(by["alpha"]["description_source"], "skill")
        self.assertEqual(by["alpha"]["catalogue_description"], "Alpha skill")
        self.assertEqual(by["alpha"]["skill"], "alpha")

    def test_uninstalled_plugin_is_labelled_catalogue(self):
        by = {s["name"]: s for s in fos.collect(self.home)}
        self.assertEqual(by["beta"]["description"], "Beta skill (ä ö ü)")
        self.assertEqual(by["beta"]["description_source"], "catalogue")
        self.assertEqual(by["beta"]["catalogue_description"], "Beta skill (ä ö ü)")
        self.assertEqual(by["beta"]["skill"], "")

    def test_multi_skill_plugin_emits_one_entry_per_skill(self):
        home = _minimal_home(
            [{"name": "multi", "description": "d", "source": {"repo": "o/multi"}}]
        )
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        _cached_plugin(
            home, "mp", "multi", "2.0.0", {"one": "Use when one", "two": "Use when two"}
        )
        by = {s["name"]: s for s in fos.collect(home)}
        self.assertEqual(set(by), {"multi:one", "multi:two"})
        self.assertEqual(by["multi:two"]["description"], "Use when two")
        self.assertEqual(by["multi:two"]["plugin"], "multi")
        self.assertEqual(by["multi:two"]["skill"], "two")
        self.assertTrue(by["multi:two"]["installed"])

    def test_installed_plugins_json_selects_the_installed_version(self):
        # The cache keeps old versions next to the current one; the record
        # Claude Code writes names the one in use, and the highest is not it.
        home = _minimal_home(
            [{"name": "x", "description": "d", "source": {"repo": "o/x"}}]
        )
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        _cached_plugin(home, "mp", "x", "1.9.0", {"x": "Use when 1.9"})
        _cached_plugin(home, "mp", "x", "1.10.0", {"x": "Use when 1.10"})
        installed = home / "plugins" / "cache" / "mp" / "x" / "1.9.0"
        (home / "plugins" / "installed_plugins.json").write_text(
            json.dumps(
                {"version": 2, "plugins": {"x@mp": [{"installPath": str(installed)}]}}
            ),
            encoding="utf-8",
        )
        self.assertEqual(fos.collect(home)[0]["description"], "Use when 1.9")

    def test_cache_fallback_picks_highest_version_numerically(self):
        home = _minimal_home(
            [{"name": "x", "description": "d", "source": {"repo": "o/x"}}]
        )
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        _cached_plugin(home, "mp", "x", "1.9.0", {"x": "Use when 1.9"})
        _cached_plugin(home, "mp", "x", "1.10.0", {"x": "Use when 1.10"})
        self.assertEqual(fos.collect(home)[0]["description"], "Use when 1.10")

    def test_cache_fallback_survives_a_non_version_directory(self):
        # Cache directories are not guaranteed to be plain versions. Comparing
        # a tagged key keeps `sorted()` from raising TypeError on ('latest',)
        # against (1, 0, 0) and taking the whole scan down with it.
        home = _minimal_home(
            [{"name": "x", "description": "d", "source": {"repo": "o/x"}}]
        )
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        _cached_plugin(home, "mp", "x", "1.0.0", {"x": "Use when 1.0"})
        _cached_plugin(home, "mp", "x", "latest", {"x": "Use when latest"})
        entry = fos.collect(home)[0]
        self.assertEqual(entry["description_source"], "skill")

    def test_cache_fallback_runs_when_the_recorded_path_is_gone(self):
        # installed_plugins.json outlives the directory it names (a pruned
        # version, a moved cache). That is the case the cache is a fallback
        # for, so a recorded plugin with no resolvable path must still reach it.
        home = _minimal_home(
            [{"name": "x", "description": "d", "source": {"repo": "o/x"}}]
        )
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        _cached_plugin(home, "mp", "x", "1.0.0", {"x": "Use when cached"})
        (home / "plugins" / "installed_plugins.json").write_text(
            json.dumps(
                {
                    "version": 2,
                    "plugins": {"x@mp": [{"installPath": str(home / "gone")}]},
                }
            ),
            encoding="utf-8",
        )
        entry = fos.collect(home)[0]
        self.assertEqual(entry["description"], "Use when cached")
        self.assertEqual(entry["description_source"], "skill")

    def test_multi_skill_plugin_qualifies_even_the_eponymous_skill(self):
        # `foo` and `foo:bar` side by side read as two plugins.
        home = _minimal_home(
            [{"name": "foo", "description": "d", "source": {"repo": "o/foo"}}]
        )
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        _cached_plugin(
            home, "mp", "foo", "1.0.0", {"foo": "Use when foo", "bar": "Use when bar"}
        )
        self.assertEqual({s["name"] for s in fos.collect(home)}, {"foo:foo", "foo:bar"})

    def test_manifest_skill_path_outside_the_install_root_is_ignored(self):
        # A plugin manifest is third-party data; `..` must not reach a SKILL.md
        # belonging to another plugin and publish it as this one's.
        home = _minimal_home(
            [{"name": "p", "description": "d", "source": {"repo": "o/p"}}]
        )
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        root = home / "plugins" / "cache" / "mp" / "p" / "1.0.0"
        outside = home / "outside" / "secret"
        outside.mkdir(parents=True)
        (outside / "SKILL.md").write_text(
            "---\nname: secret\ndescription: Use when leaked\n---\n", encoding="utf-8"
        )
        (root / ".claude-plugin").mkdir(parents=True)
        (root / ".claude-plugin" / "plugin.json").write_text(
            json.dumps(
                {"name": "p", "skills": ["../../../../../outside/secret", str(outside)]}
            ),
            encoding="utf-8",
        )
        entry = fos.collect(home)[0]
        self.assertEqual(entry["description_source"], "catalogue")
        self.assertNotIn("leaked", entry["description"])

    def test_installed_plugin_without_skills_falls_back_to_catalogue(self):
        # LSP / command-only plugins ship no skills/*/SKILL.md.
        home = _minimal_home(
            [
                {
                    "name": "lsp",
                    "description": "Language server",
                    "source": {"repo": "o/l"},
                }
            ]
        )
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        (home / "plugins" / "cache" / "mp" / "lsp" / "1.0.0").mkdir(parents=True)
        entry = fos.collect(home)[0]
        self.assertTrue(entry["installed"])
        self.assertEqual(entry["description_source"], "catalogue")
        self.assertEqual(entry["description"], "Language server")

    def test_manifest_skills_field_overrides_default_layout(self):
        # plugin.json may name the skill dirs (list) or one dir holding several
        # (string) -- ui-ux-pro-max ships `"skills": "./.claude/skills/"`.
        home = _minimal_home(
            [{"name": "p", "description": "d", "source": {"repo": "o/p"}}]
        )
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        root = home / "plugins" / "cache" / "mp" / "p" / "1.0.0"
        for skill in ("one", "two"):
            d = root / ".claude" / "skills" / skill
            d.mkdir(parents=True)
            (d / "SKILL.md").write_text(
                f"---\nname: {skill}\ndescription: Use when {skill}\n---\n",
                encoding="utf-8",
            )
        (root / ".claude-plugin").mkdir()
        (root / ".claude-plugin" / "plugin.json").write_text(
            json.dumps({"name": "p", "skills": "./.claude/skills/"}), encoding="utf-8"
        )
        self.assertEqual({s["name"] for s in fos.collect(home)}, {"p:one", "p:two"})
        (root / ".claude-plugin" / "plugin.json").write_text(
            json.dumps({"name": "p", "skills": ["./.claude/skills/two"]}),
            encoding="utf-8",
        )
        self.assertEqual({s["name"] for s in fos.collect(home)}, {"p:two"})

    def test_text_output_names_the_source(self):
        out = _run_main(self.home, "text")
        self.assertIn("[installed · routing text] alpha", out)
        self.assertIn("[AVAILABLE (not installed) · catalogue text] beta", out)


class FrontmatterTest(unittest.TestCase):
    def test_scalar_styles(self):
        cases = {
            'description: "Use when \\"quoted\\" x"': 'Use when "quoted" x',
            "description: 'Use when single'": "Use when single",
            "description: Use when plain  # comment": "Use when plain",
            "description: >-\n  Use when folded\n  across lines": "Use when folded across lines",
            "description: |\n  Use when literal\n  second": "Use when literal\nsecond",
        }
        for raw, want in cases.items():
            text = f"---\nname: t\n{raw}\nmetadata:\n  author: a\n---\n# T\n"
            self.assertEqual(fos._frontmatter(text)["description"], want, raw)
            self.assertEqual(fos._frontmatter(text)["name"], "t", raw)

    def test_real_quoting_shapes(self):
        """The two shapes that cut real routing descriptions short: a `''`
        escape inside single quotes (netresearch-maintenance) and a
        double-quoted value that starts on the next line and spans several
        (math-olympiad)."""
        cases = {
            "description: 'on NRS-* tickets with ''IT Maintenance'' in the"
            " summary, and on network questions'": (
                "on NRS-* tickets with 'IT Maintenance' in the summary,"
                " and on network questions"
            ),
            'description:\n  "Solve competition math problems (IMO, AIME) with'
            "\n  adversarial verification. Activates when asked to"
            "\n  'solve this IMO problem'.\"": (
                "Solve competition math problems (IMO, AIME) with adversarial"
                " verification. Activates when asked to 'solve this IMO problem'."
            ),
            "description: 'first line\n  second line'": "first line second line",
            'description: "tab\\there, slash \\\\ end"': "tab\there, slash \\ end",
            "description: plain first\n  plain second": "plain first plain second",
        }
        for raw, want in cases.items():
            text = f"---\nname: t\n{raw}\nmetadata:\n  author: a\n---\n# T\n"
            with self.subTest(raw=raw):
                fields = fos._frontmatter(text)
                self.assertEqual(fields["description"], want)
                self.assertEqual(fields["name"], "t")
                self.assertEqual(fields["metadata"], "")

    def test_nested_values_after_an_empty_key_are_skipped(self):
        text = (
            "---\nname: t\nallowed-tools:\n  - Read\n  - Bash(ls *)\n"
            "metadata:\n  author: a\ndescription: d\n---\n"
        )
        fields = fos._frontmatter(text)
        self.assertEqual(fields["allowed-tools"], "")
        self.assertEqual(fields["metadata"], "")
        self.assertEqual(fields["description"], "d")

    def test_no_frontmatter(self):
        self.assertEqual(fos._frontmatter("# just a title\n"), {})


def _minimal_home(plugins, mp_source=None, skills=()):
    home = Path(tempfile.mkdtemp())
    plug = home / "plugins"
    mp = plug / "marketplaces" / "mp" / ".claude-plugin"
    mp.mkdir(parents=True)
    (mp / "marketplace.json").write_text(
        json.dumps({"name": "mp", "plugins": plugins}), encoding="utf-8"
    )
    known = {"mp": {"installLocation": str(plug / "marketplaces" / "mp")}}
    if mp_source is not None:
        known["mp"]["source"] = mp_source
    (plug / "known_marketplaces.json").write_text(json.dumps(known), encoding="utf-8")
    for s in skills:
        (home / "skills" / s).mkdir(parents=True)
    return home


class FixesTest(unittest.TestCase):
    def test_skills_dir_does_not_falsely_mark_installed(self):
        # A standalone ~/.claude/skills dir whose name collides with a catalogue
        # plugin must NOT mark it installed — only the plugin cache counts.
        home = _minimal_home(
            [
                {
                    "name": "context7",
                    "description": "d",
                    "source": {"source": "github", "repo": "o/context7-skill"},
                }
            ],
            skills=("context7",),
        )
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        self.assertFalse(fos.collect(home)[0]["installed"])

    def test_null_description_does_not_crash_text(self):
        home = _minimal_home(
            [
                {
                    "name": "x",
                    "description": None,
                    "source": {"source": "github", "repo": "o/x"},
                }
            ]
        )
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        self.assertEqual(fos.collect(home)[0]["description"], "")
        self.assertIn("x", _run_main(home, "text"))  # must not raise

    def test_monorepo_string_source_falls_back_to_marketplace(self):
        home = _minimal_home(
            [{"name": "x", "description": "d", "source": "./plugins/x"}],
            mp_source={"source": "github", "repo": "o/monorepo"},
        )
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        self.assertEqual(
            fos.collect(home)[0]["repo_url"], "https://github.com/o/monorepo"
        )

    def test_full_url_repo_not_double_prefixed(self):
        home = _minimal_home(
            [
                {
                    "name": "x",
                    "description": "d",
                    "source": {"repo": "https://github.com/o/x"},
                }
            ]
        )
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        self.assertEqual(fos.collect(home)[0]["repo_url"], "https://github.com/o/x")


def _run_main(home: Path, fmt: str) -> str:
    import sys

    argv = sys.argv
    sys.argv = [
        "find-org-skills.py",
        "--claude-home",
        str(home),
        "--output-format",
        fmt,
    ]
    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            fos.main()
    finally:
        sys.argv = argv
    return buf.getvalue()


class HostDetection(unittest.TestCase):
    """--host auto reads the markers of host_registry.py, in its precedence."""

    def detect(self, environ, **hints):
        return fos.detect_host(dict(environ), **hints)

    def test_no_marker_is_claude(self):
        self.assertEqual(self.detect({}), "claude")

    def test_each_marker_selects_its_host(self):
        self.assertEqual(self.detect({"CODEX_THREAD_ID": "t"}), "codex")
        self.assertEqual(self.detect({"T3CODE_THREAD_ID": "t"}), "t3")

    def test_antigravity_markers_select_antigravity(self):
        self.assertEqual(
            self.detect({"ANTIGRAVITY_CONVERSATION_ID": "c"}), "antigravity"
        )
        self.assertEqual(
            self.detect({"ANTIGRAVITY_APP_DATA_DIR": "/tmp/ag"}), "antigravity"
        )

    def test_a_codex_home_alone_is_no_marker(self):
        # CODEX_HOME is a persistent user variable, not a per-session one.
        self.assertEqual(self.detect({"CODEX_HOME": "/x"}), "claude")

    def test_gemini_home_alone_is_no_marker(self):
        self.assertEqual(self.detect({"GEMINI_HOME": "/x"}), "claude")

    def test_explicit_home_wins_over_t3(self):
        self.assertEqual(
            self.detect(
                {
                    "T3CODE_THREAD_ID": "t",
                    "CODEX_THREAD_ID": "c",
                    "ANTIGRAVITY_CONVERSATION_ID": "a",
                },
                claude_home_given=True,
            ),
            "claude",
        )
        self.assertEqual(
            self.detect(
                {"T3CODE_THREAD_ID": "t", "ANTIGRAVITY_CONVERSATION_ID": "a"},
                codex_home_given=True,
            ),
            "codex",
        )

    def test_t3_wins_over_codex_and_antigravity(self):
        self.assertEqual(
            self.detect(
                {
                    "T3CODE_THREAD_ID": "t",
                    "CODEX_THREAD_ID": "c",
                    "ANTIGRAVITY_CONVERSATION_ID": "a",
                }
            ),
            "t3",
        )
        self.assertEqual(
            self.detect(
                {"T3CODE_THREAD_ID": "t", "ANTIGRAVITY_APP_DATA_DIR": "/tmp/ag"}
            ),
            "t3",
        )


class CollectAntigravity(unittest.TestCase):
    def _write_skill(self, path: Path, name: str, desc: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f'---\nname: {name}\ndescription: "{desc}"\n---\n# {name}\n',
            encoding="utf-8",
        )

    def test_reads_all_roots_env_vars_and_deduplicates_symlinks(self):
        home = Path(tempfile.mkdtemp())
        project = Path(tempfile.mkdtemp())
        app_data = Path(tempfile.mkdtemp())
        gemini_home = Path(tempfile.mkdtemp())
        for d in (home, project, app_data, gemini_home):
            self.addCleanup(shutil.rmtree, d, ignore_errors=True)

        self._write_skill(
            home / ".gemini" / "config" / "skills" / "user-gemini" / "SKILL.md",
            "user-gemini",
            "User Gemini skill",
        )
        self._write_skill(
            home
            / ".gemini"
            / "config"
            / "plugins"
            / "ponytail"
            / "skills"
            / "ponytail"
            / "SKILL.md",
            "ponytail",
            "User plugin skill",
        )
        self._write_skill(
            home / ".agents" / "skills" / "shared-agent" / "SKILL.md",
            "shared-agent",
            "Shared agent skill",
        )
        self._write_skill(
            app_data / "builtin" / "skills" / "ag-builtin" / "SKILL.md",
            "ag-builtin",
            "App data builtin skill",
        )
        self._write_skill(
            gemini_home
            / "antigravity-acp"
            / "builtin"
            / "skills"
            / "gemini-builtin"
            / "SKILL.md",
            "gemini-builtin",
            "Gemini home builtin skill",
        )
        self._write_skill(
            gemini_home / "config" / "skills" / "gemini-config" / "SKILL.md",
            "gemini-config",
            "Gemini home config skill",
        )
        self._write_skill(
            gemini_home
            / "config"
            / "plugins"
            / "ext"
            / "skills"
            / "gemini-plugin"
            / "SKILL.md",
            "gemini-plugin",
            "Gemini home plugin skill",
        )
        self._write_skill(
            project / ".agents" / "skills" / "proj-agents" / "SKILL.md",
            "proj-agents",
            "Project agents skill",
        )
        self._write_skill(
            project / ".claude" / "skills" / "proj-claude" / "SKILL.md",
            "proj-claude",
            "Project claude skill",
        )
        # Duplicate via symlink in project/.claude/skills -> project/.agents/skills
        (project / ".claude" / "skills" / "proj-agents").symlink_to(
            project / ".agents" / "skills" / "proj-agents"
        )

        skills = fos.collect_antigravity(
            home,
            project,
            environ={
                "ANTIGRAVITY_APP_DATA_DIR": str(app_data),
                "GEMINI_HOME": str(gemini_home),
            },
        )
        names = [s["name"] for s in skills]
        self.assertEqual(
            names,
            [
                "ag-builtin",
                "gemini-builtin",
                "gemini-config",
                "gemini-plugin",
                "ponytail",
                "proj-agents",
                "proj-claude",
                "shared-agent",
                "user-gemini",
            ],
        )
        self.assertTrue(all(s["marketplace"] == "antigravity" for s in skills))

    def test_cli_explicit_and_auto_host_with_project(self):
        home = Path(tempfile.mkdtemp())
        project = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        self.addCleanup(shutil.rmtree, project, ignore_errors=True)

        self._write_skill(
            home / ".gemini" / "config" / "skills" / "user-ag" / "SKILL.md",
            "user-ag",
            "User AG",
        )
        self._write_skill(
            project / ".agents" / "skills" / "repo-ag" / "SKILL.md",
            "repo-ag",
            "Repo AG",
        )
        script = REPO_ROOT / "skills" / "retro" / "scripts" / "find-org-skills.py"
        base_env = {
            k: v
            for k, v in clean_git_env().items()
            if k
            not in (
                "T3CODE_THREAD_ID",
                "CODEX_THREAD_ID",
                "ANTIGRAVITY_CONVERSATION_ID",
                "ANTIGRAVITY_APP_DATA_DIR",
                "GEMINI_HOME",
                "CLAUDE_HOME",
                "CODEX_HOME",
            )
        }
        base_env["HOME"] = str(home)

        explicit = subprocess.run(
            [
                sys.executable,
                str(script),
                "--host",
                "antigravity",
                "--project",
                str(project),
            ],
            capture_output=True,
            text=True,
            check=True,
            env=base_env,
        )
        self.assertEqual(
            [s["name"] for s in json.loads(explicit.stdout)],
            ["repo-ag", "user-ag"],
        )

        auto = subprocess.run(
            [sys.executable, str(script), "--project", str(project)],
            capture_output=True,
            text=True,
            check=True,
            env={**base_env, "ANTIGRAVITY_CONVERSATION_ID": "conv-1"},
        )
        self.assertEqual(
            [s["name"] for s in json.loads(auto.stdout)],
            ["repo-ag", "user-ag"],
        )


class CollectT3(unittest.TestCase):
    def _write_skill(self, path: Path, name: str, desc: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f'---\nname: {name}\ndescription: "{desc}"\n---\n# {name}\n',
            encoding="utf-8",
        )

    def test_reads_plugin_muse_and_project_roots_and_deduplicates_symlinks(self):
        home = Path(tempfile.mkdtemp())
        project = Path(tempfile.mkdtemp())
        gemini_home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        self.addCleanup(shutil.rmtree, project, ignore_errors=True)
        self.addCleanup(shutil.rmtree, gemini_home, ignore_errors=True)

        self._write_skill(
            home
            / ".gemini"
            / "config"
            / "plugins"
            / "ponytail"
            / "skills"
            / "ponytail"
            / "SKILL.md",
            "ponytail",
            "Antigravity plugin skill",
        )
        self._write_skill(
            gemini_home / "config" / "skills" / "gemini-home-skill" / "SKILL.md",
            "gemini-home-skill",
            "Gemini home config skill",
        )
        self._write_skill(
            home / ".config" / "muse" / "skills" / "muse-only" / "SKILL.md",
            "muse-only",
            "Muse user skill",
        )
        self._write_skill(
            project / ".agents" / "skills" / "proj-skill" / "SKILL.md",
            "proj-skill",
            "Project skill",
        )
        claude_proj = project / ".claude" / "skills"
        claude_proj.mkdir(parents=True)
        (claude_proj / "proj-skill").symlink_to(
            project / ".agents" / "skills" / "proj-skill"
        )

        skills = fos.collect_t3(
            home, project, environ={"GEMINI_HOME": str(gemini_home)}
        )
        names = [s["name"] for s in skills]
        self.assertEqual(
            names, ["gemini-home-skill", "muse-only", "ponytail", "proj-skill"]
        )


class InstalledSearchDirsTest(unittest.TestCase):
    def test_claude_search_dirs_respect_project_root_and_cache_layouts(self):
        home = Path(tempfile.mkdtemp())
        project = Path(tempfile.mkdtemp())
        claude_home = Path(tempfile.mkdtemp())
        for d in (home, project, claude_home):
            self.addCleanup(shutil.rmtree, d, ignore_errors=True)

        user_skills = claude_home / "skills"
        versioned = claude_home / "plugins" / "cache" / "mp" / "p" / "1.0.0" / "skills"
        unversioned = claude_home / "plugins" / "cache" / "mp" / "p" / "skills"
        proj_skills = project / ".claude" / "skills"
        for d in (user_skills, versioned, unversioned, proj_skills):
            d.mkdir(parents=True)

        self.assertEqual(
            fos.installed_search_dirs(
                "claude",
                home,
                project_root=None,
                environ={"CLAUDE_HOME": str(claude_home)},
            ),
            [user_skills, versioned, unversioned],
        )
        self.assertEqual(
            fos.installed_search_dirs(
                "claude", home, project_root=project, claude_home=claude_home
            ),
            [proj_skills, user_skills, versioned, unversioned],
        )

    def test_non_claude_search_dirs_match_skill_roots_for_host(self):
        home = Path(tempfile.mkdtemp())
        project = Path(tempfile.mkdtemp())
        codex_home = Path(tempfile.mkdtemp())
        app_data = Path(tempfile.mkdtemp())
        gemini_home = Path(tempfile.mkdtemp())
        for d in (home, project, codex_home, app_data, gemini_home):
            self.addCleanup(shutil.rmtree, d, ignore_errors=True)

        existing = (
            home / ".agents" / "skills",
            codex_home / "skills",
            codex_home / "skills" / ".system",
            home / ".claude" / "skills",
            home / ".config" / "opencode" / "skills",
            home / ".config" / "muse" / "skills",
            home / ".gemini" / "config" / "skills",
            home / ".gemini" / "config" / "plugins" / "p1" / "skills",
            home
            / ".t3"
            / "userdata"
            / "providers"
            / "antigravity"
            / "inst1"
            / "antigravity-acp"
            / "builtin"
            / "skills",
            home
            / ".t3"
            / "userdata"
            / "providers"
            / "antigravity"
            / "inst1"
            / "config"
            / "plugins"
            / "p2"
            / "skills",
            app_data / "builtin" / "skills",
            gemini_home / "antigravity-acp" / "builtin" / "skills",
            gemini_home / "config" / "skills",
            gemini_home / "config" / "plugins" / "p3" / "skills",
            project / ".agents" / "skills",
            project / ".claude" / "skills",
        )
        for d in existing:
            d.mkdir(parents=True, exist_ok=True)
        # Default ~/.codex must not leak into t3 when CODEX_HOME overrides it.
        (home / ".codex" / "skills").mkdir(parents=True)

        env = {
            "CODEX_HOME": str(codex_home),
            "ANTIGRAVITY_APP_DATA_DIR": str(app_data),
            "GEMINI_HOME": str(gemini_home),
        }
        for host in ("codex", "antigravity", "t3"):
            for proj in (None, project):
                with self.subTest(host=host, project_root=proj):
                    expected: list[Path] = []
                    for root, patterns in fos.skill_roots_for_host(
                        host, home, project_root=proj, environ=env
                    ):
                        for pattern in patterns:
                            if pattern == "*/SKILL.md":
                                if root.is_dir():
                                    expected.append(root)
                            elif pattern.endswith("/*/SKILL.md"):
                                prefix = pattern.removesuffix("/*/SKILL.md")
                                expected.extend(
                                    p for p in sorted(root.glob(prefix)) if p.is_dir()
                                )
                    self.assertEqual(
                        fos.installed_search_dirs(
                            host, home, project_root=proj, environ=env
                        ),
                        list(dict.fromkeys(expected)),
                    )
        self.assertNotIn(
            home / ".codex" / "skills",
            fos.installed_search_dirs("t3", home, project_root=None, environ=env),
        )
        self.assertIn(
            codex_home / "skills",
            fos.installed_search_dirs("t3", home, project_root=None, environ=env),
        )
        self.assertNotIn(
            project / ".agents" / "skills",
            fos.installed_search_dirs("t3", home, project_root=None, environ=env),
        )


if __name__ == "__main__":
    unittest.main()
