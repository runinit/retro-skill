#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH
#
# link-local.sh — keep every local agent's installed retro skill symlinked to
# this repository's skills/retro directory so installs cannot drift out of sync.
#
# Usage:
#     bash scripts/link-local.sh           # create/update symlinks (fails on non-symlink dirs unless --force)
#     bash scripts/link-local.sh --force   # replace existing non-symlink copies with symlinks
#     bash scripts/link-local.sh --check   # verify every link resolves to this repo's skills/retro (exit 1 on drift)

set -euo pipefail

REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
SOURCE_DIR="$REPO_ROOT/skills/retro"

if [ ! -f "$SOURCE_DIR/SKILL.md" ]; then
  echo "link-local.sh: expected $SOURCE_DIR/SKILL.md" >&2
  exit 2
fi

MODE="apply"
FORCE=false
while [ "$#" -gt 0 ]; do
  case "$1" in
    --check)
      MODE="check"
      shift
      ;;
    --force)
      FORCE=true
      shift
      ;;
    --help|-h)
      sed -n '4,12p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "link-local.sh: unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

TARGETS=(
  "$HOME/.claude/skills/retro"
  "$HOME/.agents/skills/retro"
  "$HOME/.gemini/config/skills/retro"
  "$HOME/.config/opencode/skills/retro"
)

REAL_SOURCE=$(readlink -f "$SOURCE_DIR")
status=0

for target in "${TARGETS[@]}"; do
  if [ "$MODE" = "check" ]; then
    if [ -L "$target" ] && [ "$(readlink -f "$target")" = "$REAL_SOURCE" ]; then
      printf 'OK    %s -> %s\n' "$target" "$REAL_SOURCE"
    elif [ -L "$target" ]; then
      printf 'DRIFT %s -> %s (expected %s)\n' "$target" "$(readlink -f "$target" || true)" "$REAL_SOURCE"
      status=1
    elif [ -e "$target" ]; then
      printf 'COPY  %s (not a symlink; run with --force to replace)\n' "$target"
      status=1
    else
      printf 'MISS  %s (missing; run without --check to create)\n' "$target"
      status=1
    fi
    continue
  fi

  mkdir -p "$(dirname "$target")"
  if [ -L "$target" ] && [ "$(readlink -f "$target")" = "$REAL_SOURCE" ]; then
    printf 'OK    %s -> %s\n' "$target" "$REAL_SOURCE"
    continue
  fi
  if [ -L "$target" ]; then
    rm "$target"
  elif [ -e "$target" ]; then
    if [ "$FORCE" != true ]; then
      printf 'SKIP  %s already exists and is not a symlink (pass --force to replace)\n' "$target" >&2
      status=1
      continue
    fi
    rm -rf "$target"
  fi
  ln -s "$REAL_SOURCE" "$target"
  printf 'LINK  %s -> %s\n' "$target" "$REAL_SOURCE"
done

exit "$status"
