#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH
#
# find-installed-skills.sh — discover installed skills across supported hosts
#
# Scans known skill locations for Claude Code, Codex, Antigravity, or T3 Code
# and emits a JSON array of {name, path, description, repo_url} objects. Used
# by retro-skill for Schicht-B classification when destination is skill-update
# or new-skill.
#
# Usage:
#     bash find-installed-skills.sh
#     bash find-installed-skills.sh [--host auto|claude|codex|antigravity|t3] [--project /path/to/project]

set -euo pipefail

# A git hook exports these; they outrank `git -C`.
unset GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR GIT_INDEX_FILE GIT_OBJECT_DIRECTORY

# Hard dependencies: jq JSON-escapes every value (`jq -Rs .`), uv runs the
# Python 3.11+ that reads the frontmatter. A missing tool exits 2 rather than
# printing `[]`, which would read as "no skills installed".
for tool in jq uv; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "find-installed-skills.sh: $tool is required" >&2
    exit 2
  fi
done
SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

HOST="auto"
PROJECT_DIR=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --host)
      if [ "$#" -lt 2 ] || [ -z "${2:-}" ]; then
        echo "find-installed-skills.sh: --host requires auto|claude|codex|antigravity|t3" >&2
        exit 2
      fi
      HOST="$2"
      shift 2
      ;;
    --project)
      if [ "$#" -lt 2 ] || [ -z "${2:-}" ]; then
        echo "find-installed-skills.sh: --project requires a path" >&2
        exit 2
      fi
      PROJECT_DIR="$2"
      shift 2
      ;;
    --help|-h)
      echo "Usage: $0 [--host auto|claude|codex|antigravity|t3] [--project <path>] [<path>]"
      exit 0
      ;;
    *)
      PROJECT_DIR="$1"
      shift
      ;;
  esac
done

case "$HOST" in
  auto|claude|codex|antigravity|t3) ;;
  *)
    echo "find-installed-skills.sh: invalid --host value: $HOST" >&2
    exit 2
    ;;
esac

if [ -n "$PROJECT_DIR" ] && [ ! -d "$PROJECT_DIR" ]; then
  echo "find-installed-skills.sh: project path does not exist: $PROJECT_DIR" >&2
  PROJECT_DIR=""
fi

# Resolve HOST and SEARCH_PATHS via host_registry.py and find-org-skills.py
# so markers, precedence, and per-host skill roots live in one place.
# shellcheck disable=SC2016  # $-free Python source, single quotes intended
RESOLVE_HOST_AND_DIRS='
import importlib.util, os, sys
from pathlib import Path

def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

hr = _load("host_registry", sys.argv[1])
fos = _load("find_org_skills", sys.argv[2])
host = sys.argv[3]
project_dir = sys.argv[4]
if host == "auto":
    host = hr.detect_host(
        os.environ, claude_home_given=bool(os.environ.get("CLAUDE_HOME"))
    )
project_root = Path(project_dir) if project_dir else None
dirs = fos.installed_search_dirs(host, Path.home(), project_root, os.environ)
out = sys.stdout.buffer
out.write(host.encode("utf-8") + b"\0")
for d in dirs:
    out.write(os.fsencode(d) + b"\0")
'

DISCOVERY_OUT=$(mktemp)
trap 'rm -f "$DISCOVERY_OUT"' EXIT
uv run --no-project --python '>=3.11' python -c "$RESOLVE_HOST_AND_DIRS" \
  "$SCRIPT_DIR/host_registry.py" "$SCRIPT_DIR/find-org-skills.py" "$HOST" "$PROJECT_DIR" \
  >"$DISCOVERY_OUT"

SEARCH_PATHS=()
{
  IFS= read -r -d '' HOST || {
    echo "find-installed-skills.sh: failed to resolve host and search dirs" >&2
    exit 2
  }
  while IFS= read -r -d '' d; do
    SEARCH_PATHS+=("$d")
  done
} <"$DISCOVERY_OUT"

if [ ${#SEARCH_PATHS[@]} -eq 0 ]; then
  echo "[]"
  exit 0
fi

find_plugin_root() {
  # Walk up from skill_root looking for .claude-plugin/, composer.json, or .git
  local dir="$1"
  while [ -n "$dir" ] && [ "$dir" != "/" ]; do
    if [ -d "$dir/.claude-plugin" ] || [ -f "$dir/composer.json" ] || [ -e "$dir/.git" ]; then
      echo "$dir"
      return
    fi
    dir=$(dirname "$dir")
  done
}

extract_repo_url() {
  local skill_root="$1"
  local plugin_root="$2"
  local resolved_root
  resolved_root=$(readlink -f "$skill_root" 2>/dev/null || echo "$skill_root")
  # Find real plugin root by walking up from resolved location
  local real_plugin_root
  real_plugin_root=$(find_plugin_root "$resolved_root")
  [ -z "$real_plugin_root" ] && real_plugin_root="$plugin_root"

  # 1. plugin.json
  if [ -f "$real_plugin_root/.claude-plugin/plugin.json" ]; then
    local url
    url=$(jq -r '.repository // empty' "$real_plugin_root/.claude-plugin/plugin.json" 2>/dev/null || true)
    [ -n "$url" ] && [ "$url" != "null" ] && echo "$url" && return
  fi
  # 2. composer.json
  if [ -f "$real_plugin_root/composer.json" ]; then
    local url
    url=$(jq -r '.support.source // .homepage // empty' "$real_plugin_root/composer.json" 2>/dev/null || true)
    [ -n "$url" ] && [ "$url" != "null" ] && echo "$url" && return
  fi
  # 3. git remote (resolved skill root)
  if [ -d "$resolved_root/.git" ] || [ -f "$resolved_root/.git" ]; then
    local url
    url=$(git -C "$resolved_root" config --get remote.origin.url 2>/dev/null || true)
    [ -n "$url" ] && echo "$url" && return
  fi
  # 4. git remote (real plugin root)
  if [ -d "$real_plugin_root/.git" ] || [ -f "$real_plugin_root/.git" ]; then
    local url
    url=$(git -C "$real_plugin_root" config --get remote.origin.url 2>/dev/null || true)
    [ -n "$url" ] && echo "$url" && return
  fi
  echo ""
}

emit_skills() {
first=true
printf '['

for base in "${SEARCH_PATHS[@]}"; do
  for skill_dir in "$base"/*/; do
    [ -d "$skill_dir" ] || continue
    skill_dir="${skill_dir%/}"
    name=$(basename "$skill_dir")
    skill_md="$skill_dir/SKILL.md"
    [ -f "$skill_md" ] || continue

    # plugin_root is two levels up if base is .../plugins/cache/*/skills, otherwise skill_dir
    plugin_root="$skill_dir"
    case "$base" in
      */plugins/cache/*) plugin_root=$(dirname "$base") ;;
    esac

    repo_url=$(extract_repo_url "$skill_dir" "$plugin_root")

    # Trim trailing newlines/whitespace
    name="${name%$'\n'}"
    repo_url="${repo_url%$'\n'}"
    # A clone made with a token in its URL (https://user:token@host/…) keeps
    # it in remote.origin.url; print the URL without the userinfo.
    repo_url=$(printf '%s' "$repo_url" | sed -E 's#^([A-Za-z][A-Za-z0-9+.-]*://)[^/?\#]*@#\1#')

    $first || printf ','
    first=false
    printf '\n  {"name":%s,"path":%s,"skill_md":%s,"repo_url":%s}' \
      "$(printf '%s' "$name" | jq -Rs .)" \
      "$(printf '%s' "$skill_dir" | jq -Rs .)" \
      "$(printf '%s' "$skill_md" | jq -Rs .)" \
      "$(printf '%s' "$repo_url" | jq -Rs .)"
  done
done

printf '\n]\n'
}

# One Python pass fills every description with find-org-skills.py's
# frontmatter parser, so both discovery scripts read quoting, block scalars
# and multi-line values the same way.
# shellcheck disable=SC2016  # $-free Python source, single quotes intended
FILL_DESCRIPTIONS='
import importlib.util, json, os, sys
spec = importlib.util.spec_from_file_location("find_org_skills", sys.argv[1])
fos = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fos)
dedupe = sys.argv[2] != "claude"
skills = json.load(sys.stdin)
seen = set()
rows = []
for skill in skills:
    skill_md = skill.pop("skill_md")
    if dedupe:
        real = os.path.realpath(skill_md)
        if real in seen:
            continue
        seen.add(real)
    with open(skill_md, encoding="utf-8", errors="replace") as fh:
        fields = fos._frontmatter(fh.read())
    skill["description"] = fields.get("description", "")
    rows.append(json.dumps({k: skill[k] for k in ("name", "path", "description", "repo_url")}))
print("[" + ",".join("\n  " + r for r in rows) + "\n]")
'

emit_skills | uv run --no-project --python '>=3.11' python -c "$FILL_DESCRIPTIONS" "$SCRIPT_DIR/find-org-skills.py" "$HOST"
