#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH
#
# find-installed-skills.sh — discover installed skills across supported hosts
#
# Thin wrapper around `find-org-skills.py --installed-details` emitting a JSON
# array of {name, path, description, repo_url} objects.
#
# Usage:
#     bash find-installed-skills.sh [--host auto|claude|codex|antigravity|t3] [--project <path>] [<path>]

set -euo pipefail

# A git hook exports these; they outrank `git -C`.
unset GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR GIT_INDEX_FILE GIT_OBJECT_DIRECTORY

# Hard dependency: uv runs the Python 3.11+ discovery script. A missing tool
# exits 2 rather than printing `[]`, which would read as "no skills installed".
if ! command -v uv >/dev/null 2>&1; then
  echo "find-installed-skills.sh: uv is required" >&2
  exit 2
fi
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

ARGS=(--installed-details --host "$HOST")
if [ -n "$PROJECT_DIR" ]; then
  ARGS+=("--project=$PROJECT_DIR")
fi
exec uv run --no-project --python '>=3.11' "$SCRIPT_DIR/find-org-skills.py" "${ARGS[@]}"
