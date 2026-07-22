#!/usr/bin/env bash
# restore-hats.sh — restore hat startup prompts to /opt/data/.claude/hats/.
#
# WHY: /opt/data/.claude/hats/ holds every hat's startup prompt (TEAM.md + <hat>.md) but
# is NOT a git repo and is NOT backed up — a bad container recreate wipes edits made there
# (same class as the "hat system not under git" gotcha). This directory (committed in
# clickup-setup/hat-prompts/) is the tracked source of truth. Run this after a recreate,
# or any time the live prompts drift from the tracked copy.
#
# Usage:  bash clickup-setup/hat-prompts/restore-hats.sh          # restore
#         bash clickup-setup/hat-prompts/restore-hats.sh --check  # diff only, no write
set -euo pipefail
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DST="/opt/data/.claude/hats"
mkdir -p "$DST"
if [ "${1:-}" = "--check" ]; then
  rc=0
  for f in "$SRC"/*.md "$SRC"/dirs.map; do
    [ -e "$f" ] || continue
    b="$(basename "$f")"
    if ! diff -q "$f" "$DST/$b" >/dev/null 2>&1; then echo "DRIFT: $b"; rc=1; fi
  done
  [ $rc -eq 0 ] && echo "in sync: live prompts match the tracked backup"
  exit $rc
fi
for f in "$SRC"/*.md "$SRC"/dirs.map; do
  [ -e "$f" ] || continue
  cp "$f" "$DST/$(basename "$f")"
  echo "restored $(basename "$f")"
done
echo "done -> $DST"
