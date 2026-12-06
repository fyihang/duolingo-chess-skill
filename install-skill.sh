#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_DIR="${HOME}/.gemini/config/skills/duolingo-chess"
MODE="symlink"

usage() {
  cat <<'EOF'
Install duolingo-chess as an Agent Skill (symlink by default).

Usage:
  ./install-skill.sh [--target PATH] [--copy]

Options:
  --target PATH   Destination skill directory (default: ~/.gemini/config/skills/duolingo-chess)
  --copy          Copy SKILL.md, scripts/, and references/ instead of creating a symlink
  -h, --help      Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --target)
      TARGET_DIR="$2"
      shift 2
      ;;
    --copy)
      MODE="copy"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

mkdir -p "$(dirname "$TARGET_DIR")"

if [[ -e "$TARGET_DIR" || -L "$TARGET_DIR" ]]; then
  echo "Target already exists: $TARGET_DIR" >&2
  echo "Remove it first if you want to reinstall." >&2
  exit 1
fi

if [[ "$MODE" == "symlink" ]]; then
  ln -s "$REPO_ROOT" "$TARGET_DIR"
  echo "Symlinked skill: $TARGET_DIR -> $REPO_ROOT"
else
  mkdir -p "$TARGET_DIR"
  cp "$REPO_ROOT/SKILL.md" "$TARGET_DIR/SKILL.md"
  cp -R "$REPO_ROOT/scripts" "$TARGET_DIR/scripts"
  cp -R "$REPO_ROOT/references" "$TARGET_DIR/references"
  echo "Copied skill files to: $TARGET_DIR"
fi
