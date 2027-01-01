# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH

"""Tests for skills/retro/scripts/find-installed-skills.sh.

The script runs for real against a temporary CLAUDE_HOME. Descriptions come
from find-org-skills.py's frontmatter parser, so the shapes below are the
ones the old awk extraction returned wrongly: a block scalar came back as
`>-`, single quotes and `\\"` escapes stayed in the text.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from git_env import clean_git_env

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "skills" / "retro" / "scripts" / "find-installed-skills.sh"

SKILLS = {
    "folded": "description: >-\n  Use when folded\n  across lines",
    "single": "description: 'Use when ''quoted'' twice'",
    "escaped": 'description: "Use when \\"escaped\\" quotes"',
    "plain": "description: Use when plain",
}


OUTER_HOST_VARS = (
    "T3CODE_THREAD_ID",
    "CODEX_THREAD_ID",
    "ANTIGRAVITY_CONVERSATION_ID",
    "ANTIGRAVITY_APP_DATA_DIR",
    "CLAUDE_HOME",
    "CODEX_HOME",
    "GEMINI_HOME",
)


def _write_skill(root: Path, name: str, description: str) -> Path:
    skill = root / name
    skill.mkdir(parents=True, exist_ok=True)
    (skill / "SKILL.md").write_text(
        f'---\nname: {name}\ndescription: "{description}"\n---\n# {name}\n',
        encoding="utf-8",
    )
    return skill


def _clean_host_env() -> dict[str, str]:
    env = clean_git_env()
    for key in OUTER_HOST_VARS:
        env.pop(key, None)
    return env


class FindInstalledSkillsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        for name, line in SKILLS.items():
            skill = self.home / "skills" / name
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text(
                f"---\nname: {name}\n{line}\nmetadata:\n  author: a\n---\n# {name}\n",
                encoding="utf-8",
            )

    def _run(self, path: str | None = None, **extra: str):
        env = {**_clean_host_env(), "CLAUDE_HOME": str(self.home), **extra}
        if path is not None:
            env["PATH"] = path
        return subprocess.run(
            ["bash", str(SCRIPT)], capture_output=True, text=True, check=False, env=env
        )

    def _run_cli(self, *args: str, **extra: str):
        env = {**_clean_host_env(), "HOME": str(self.home), **extra}
        return subprocess.run(
            ["bash", str(SCRIPT), *args],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )

    def test_descriptions_are_parsed_as_yaml_scalars(self):
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        skills = {s["name"]: s for s in json.loads(result.stdout)}
        self.assertEqual(
            {name: s["description"] for name, s in skills.items()},
            {
                "folded": "Use when folded across lines",
                "single": "Use when 'quoted' twice",
                "escaped": 'Use when "escaped" quotes',
                "plain": "Use when plain",
            },
        )
        self.assertEqual(
            sorted(skills["plain"]), ["description", "name", "path", "repo_url"]
        )

    def test_remote_url_is_printed_without_credentials(self):
        skill = self.home / "skills" / "plain"
        token = "x-access-token:" + "ghs_" + "Tk5" * 12
        for command in (
            ["git", "init", "-q", str(skill)],
            [
                "git",
                "-C",
                str(skill),
                "remote",
                "add",
                "origin",
                f"https://{token}@github.com/acme/plain-skill.git",
            ],
        ):
            subprocess.run(
                command, check=True, capture_output=True, env=clean_git_env()
            )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Tk5Tk5", result.stdout)
        skills = {s["name"]: s for s in json.loads(result.stdout)}
        self.assertEqual(
            skills["plain"]["repo_url"], "https://github.com/acme/plain-skill.git"
        )

    def test_an_at_sign_after_the_host_is_not_userinfo(self):
        skill = self.home / "skills" / "plain"
        url = "https://git.example.org?ref=a@b"
        for command in (
            ["git", "init", "-q", str(skill)],
            ["git", "-C", str(skill), "remote", "add", "origin", url],
        ):
            subprocess.run(
                command, check=True, capture_output=True, env=clean_git_env()
            )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        skills = {s["name"]: s for s in json.loads(result.stdout)}
        self.assertEqual(skills["plain"]["repo_url"], url)
        # A git hook's GIT_DIR names another repository.
        hooked = self._run(GIT_DIR=str(self.home))
        skills = {s["name"]: s for s in json.loads(hooked.stdout)}
        self.assertEqual(skills["plain"]["repo_url"], url)

    def test_missing_uv_is_an_error_not_an_empty_list(self):
        """`[]` with exit 0 would read as "no skills installed"."""
        bin_dir = self.home / "bin"
        bin_dir.mkdir()
        for tool in ("bash", "dirname", "git"):
            found = shutil.which(tool)
            if found is None:
                self.fail(tool)
            (bin_dir / tool).symlink_to(found)
        result = self._run(path=str(bin_dir))
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("uv is required", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_repo_url_from_plugin_json_and_composer_json(self):
        plugin_root = self.home / "plugins" / "cache" / "mp" / "plug" / "1.0.0"
        (plugin_root / ".claude-plugin").mkdir(parents=True)
        (plugin_root / ".claude-plugin" / "plugin.json").write_text(
            json.dumps(
                {"repository": "https://user:secret@github.com/acme/plugin.git"}
            ),
            encoding="utf-8",
        )
        _write_skill(plugin_root / "skills", "from-plugin", "Plugin skill")

        composer_root = self.home / "plugins" / "cache" / "mp" / "comp" / "1.0.0"
        composer_root.mkdir(parents=True)
        (composer_root / "composer.json").write_text(
            json.dumps(
                {
                    "support": {"source": "https://github.com/acme/composer-src.git"},
                    "homepage": "https://example.com/ignored",
                }
            ),
            encoding="utf-8",
        )
        _write_skill(composer_root / "skills", "from-composer", "Composer skill")

        homepage_root = self.home / "plugins" / "cache" / "mp" / "home" / "1.0.0"
        homepage_root.mkdir(parents=True)
        (homepage_root / "composer.json").write_text(
            json.dumps({"homepage": "https://example.com/homepage"}),
            encoding="utf-8",
        )
        _write_skill(homepage_root / "skills", "from-homepage", "Homepage skill")

        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("secret", result.stdout)
        skills = {s["name"]: s for s in json.loads(result.stdout)}
        self.assertEqual(
            skills["from-plugin"]["repo_url"], "https://github.com/acme/plugin.git"
        )
        self.assertEqual(
            skills["from-composer"]["repo_url"],
            "https://github.com/acme/composer-src.git",
        )
        self.assertEqual(
            skills["from-homepage"]["repo_url"], "https://example.com/homepage"
        )

    def test_explicit_claude_home_wins_over_outer_host_markers(self):
        result = self._run(
            T3CODE_THREAD_ID="t3-thread",
            ANTIGRAVITY_CONVERSATION_ID="ag-conv",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        names = {s["name"] for s in json.loads(result.stdout)}
        self.assertEqual(names, set(SKILLS))

    def test_codex_host_and_project_agents_skills(self):
        project = self.home / "repo"
        codex_home = self.home / "custom-codex"
        _write_skill(codex_home / "skills", "codex-user", "Codex user skill")
        _write_skill(
            codex_home / "skills" / ".system", "codex-system", "Codex system skill"
        )
        _write_skill(self.home / ".agents" / "skills", "home-agents", "Home agents")
        _write_skill(project / ".agents" / "skills", "proj-agents", "Project agents")

        result = self._run_cli(
            "--host", "codex", "--project", str(project), CODEX_HOME=str(codex_home)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            {s["name"] for s in json.loads(result.stdout)},
            {"codex-user", "codex-system", "home-agents", "proj-agents"},
        )

    def test_antigravity_host_roots_and_symlink_deduplication(self):
        project = self.home / "repo"
        app_data = self.home / "ag-data"
        gemini_home = self.home / "gemini-home"
        _write_skill(self.home / ".gemini" / "config" / "skills", "u-gemini", "UG")
        _write_skill(
            self.home / ".gemini" / "config" / "plugins" / "p1" / "skills",
            "u-plugin",
            "UP",
        )
        _write_skill(self.home / ".agents" / "skills", "u-agents", "UA")
        _write_skill(app_data / "builtin" / "skills", "ag-builtin", "AB")
        _write_skill(
            gemini_home / "antigravity-acp" / "builtin" / "skills", "g-builtin", "GB"
        )
        _write_skill(gemini_home / "config" / "skills", "g-config", "GC")
        _write_skill(
            gemini_home / "config" / "plugins" / "p2" / "skills", "g-plugin", "GP"
        )
        proj_skill = _write_skill(project / ".agents" / "skills", "p-agents", "PA")
        _write_skill(project / ".claude" / "skills", "p-claude", "PC")
        (project / ".claude" / "skills" / "p-agents").symlink_to(proj_skill)

        result = self._run_cli(
            "--host",
            "antigravity",
            "--project",
            str(project),
            ANTIGRAVITY_APP_DATA_DIR=str(app_data),
            GEMINI_HOME=str(gemini_home),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        names = [s["name"] for s in json.loads(result.stdout)]
        self.assertEqual(
            sorted(names),
            [
                "ag-builtin",
                "g-builtin",
                "g-config",
                "g-plugin",
                "p-agents",
                "p-claude",
                "u-agents",
                "u-gemini",
                "u-plugin",
            ],
        )

    def test_t3_host_union_and_symlink_deduplication(self):
        project = self.home / "repo"
        gemini_home = self.home / "gemini-home"
        _write_skill(self.home / ".agents" / "skills", "u-agents", "UA")
        _write_skill(self.home / ".codex" / "skills", "u-codex", "UC")
        _write_skill(self.home / ".codex" / "skills" / ".system", "u-codex-sys", "UCS")
        _write_skill(self.home / ".claude" / "skills", "u-claude", "UCL")
        _write_skill(self.home / ".config" / "opencode" / "skills", "u-oc", "UOC")
        _write_skill(self.home / ".config" / "muse" / "skills", "u-muse", "UM")
        _write_skill(self.home / ".gemini" / "config" / "skills", "u-gem", "UG")
        _write_skill(
            self.home / ".gemini" / "config" / "plugins" / "p1" / "skills",
            "u-gem-plug",
            "UGP",
        )
        _write_skill(
            self.home
            / ".t3"
            / "userdata"
            / "providers"
            / "antigravity"
            / "inst1"
            / "antigravity-acp"
            / "builtin"
            / "skills",
            "t3-ag-builtin",
            "TAB",
        )
        _write_skill(
            self.home
            / ".t3"
            / "userdata"
            / "providers"
            / "antigravity"
            / "inst1"
            / "config"
            / "plugins"
            / "p2"
            / "skills",
            "t3-ag-plug",
            "TAP",
        )
        _write_skill(gemini_home / "config" / "skills", "g-config", "GC")
        proj_skill = _write_skill(project / ".agents" / "skills", "p-agents", "PA")
        (project / ".claude" / "skills").mkdir(parents=True, exist_ok=True)
        (project / ".claude" / "skills" / "p-agents").symlink_to(proj_skill)

        result = self._run_cli(
            "--host", "t3", "--project", str(project), GEMINI_HOME=str(gemini_home)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        names = [s["name"] for s in json.loads(result.stdout)]
        self.assertEqual(
            sorted(names),
            [
                "g-config",
                "p-agents",
                "t3-ag-builtin",
                "t3-ag-plug",
                "u-agents",
                "u-claude",
                "u-codex",
                "u-codex-sys",
                "u-gem",
                "u-gem-plug",
                "u-muse",
                "u-oc",
            ],
        )

    def test_auto_host_precedence(self):
        _write_skill(self.home / ".claude" / "skills", "from-claude", "C")
        _write_skill(self.home / ".codex" / "skills", "from-codex", "X")
        _write_skill(self.home / ".gemini" / "config" / "skills", "from-ag", "A")
        _write_skill(self.home / ".config" / "muse" / "skills", "from-t3", "T")

        cases = [
            ({}, {"from-claude"}),
            ({"ANTIGRAVITY_CONVERSATION_ID": "conv"}, {"from-ag"}),
            ({"ANTIGRAVITY_APP_DATA_DIR": str(self.home / "no-ag")}, {"from-ag"}),
            (
                {"CODEX_THREAD_ID": "c", "ANTIGRAVITY_CONVERSATION_ID": "conv"},
                {"from-codex"},
            ),
            (
                {
                    "T3CODE_THREAD_ID": "t",
                    "CODEX_THREAD_ID": "c",
                    "ANTIGRAVITY_CONVERSATION_ID": "conv",
                },
                {"from-claude", "from-codex", "from-ag", "from-t3"},
            ),
        ]
        for env, expected in cases:
            with self.subTest(env=env):
                result = self._run_cli("--host", "auto", **env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(
                    {s["name"] for s in json.loads(result.stdout)}, expected
                )

    def test_invalid_or_missing_host_exits_2(self):
        for args in (("--host", "bogus"), ("--host",)):
            with self.subTest(args=args):
                result = self._run_cli(*args)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")

    def test_paths_with_spaces_and_omitted_project_does_not_scan_cwd(self):
        project = self.home / "my repo"
        codex_home = self.home / "my codex"
        _write_skill(codex_home / "skills", "spaced-codex", "SC")
        _write_skill(project / ".agents" / "skills", "spaced-proj", "SP")
        _write_skill(project / ".claude" / "skills", "spaced-claude", "SCL")

        with_project = self._run_cli(
            "--host", "t3", "--project", str(project), CODEX_HOME=str(codex_home)
        )
        self.assertEqual(with_project.returncode, 0, with_project.stderr)
        self.assertEqual(
            {s["name"] for s in json.loads(with_project.stdout)},
            {"spaced-codex", "spaced-proj", "spaced-claude"},
        )

        without_project = subprocess.run(
            ["bash", str(SCRIPT), "--host", "t3"],
            cwd=str(project),
            capture_output=True,
            text=True,
            check=False,
            env={
                **_clean_host_env(),
                "HOME": str(self.home),
                "CODEX_HOME": str(codex_home),
            },
        )
        self.assertEqual(without_project.returncode, 0, without_project.stderr)
        self.assertEqual(
            {s["name"] for s in json.loads(without_project.stdout)},
            {"spaced-codex"},
        )


if __name__ == "__main__":
    unittest.main()
