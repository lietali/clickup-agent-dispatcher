#!/usr/bin/env bash
# agent-guard.sh — PreToolUse hook for headless hat runs launched by dispatcher.py.
#
# The hat launcher wires this as a PreToolUse hook (matcher: Bash) via --settings.
# It reads the hook JSON on stdin, inspects the ACTUAL command string, and blocks
# dangerous ops by exiting 2 (exit 2 = block the tool call; stderr is shown to the
# model). This is defense-in-depth BEHIND the settings deny-list + --disallowedTools:
# glob deny rules can be evaded by odd phrasing/quoting, so we also inspect the raw
# command here.
#
# Applies to HIGH-RISK hats (leo/dianne/vera/quinn). Verified against claude CLI:
# a PreToolUse hook exiting 2 blocks Bash even under --permission-mode acceptEdits.
#
# NOTE: intentionally conservative — when in doubt it blocks. A hat that legitimately
# needs a blocked op should stop and leave the artifact for the founder, which is
# exactly the "prepare, don't execute" contract for high-risk hats.

set -euo pipefail

# Pull the command / file path out of the hook JSON (stdlib python; always present).
line="$(python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except Exception:
    sys.exit(0)
ti = d.get("tool_input", {}) or {}
val = ti.get("command", "") or ti.get("file_path", "") or ti.get("path", "")
print(" ".join(str(val).split()))
' 2>/dev/null || true)"

[ -z "$line" ] && exit 0
low="$(printf '%s' "$line" | tr '[:upper:]' '[:lower:]')"

block() {
  echo "🚫 BLOCKED by agent-guard: $1. High-risk hats must STOP and leave a reviewable artifact (branch + PR, or a task comment with the diff) for founder greenlight — not execute this op." >&2
  exit 2
}

case "$low" in
  # --- push to protected branches ---
  *"git push"*"main"*|*"git push"*"master"*)              block "push to main/master" ;;
  *"git push"*"origin"*" head"*)                          block "push HEAD to origin (target unclear — push a named branch)" ;;
  # --- force / history rewrite ---
  *"push --force"*|*"push -f"*|*"--force-with-lease"*)    block "force push" ;;
  *"reset --hard"*)                                       block "git reset --hard" ;;
  *"git clean -"*f*)                                      block "git clean -f" ;;
  *"branch -d "*|*"branch -d"*"force"*)                   block "force branch delete" ;;
  *"filter-branch"*|*"filter-repo"*)                      block "git history rewrite" ;;
  # --- prod migrations / destructive DB ---
  *"prisma migrate deploy"*|*"prisma migrate reset"*|*"migrate reset"*|*"prisma db push"*) block "prisma prod migration (founder/Quinn-executed only)" ;;
  *"drop table"*|*"drop database"*|*"truncate table"*|*"delete from "*) block "destructive SQL" ;;
  # --- prod deploy paths ---
  *"docker compose"*"up"*|*"docker-compose"*"up"*|*"docker compose"*"recreate"*) block "container recreate/deploy" ;;
  *"docker rm "*|*"docker stop "*|*"docker kill "*)       block "container teardown" ;;
  # --- secrets ---
  *prod.env*|*.env.bak*|*.env.save*)                      block "touching a secret/backup env file" ;;
esac

# Any other command (incl. `git push <branch>` to a non-protected ref) is allowed.
# The settings deny-list still independently guards `Bash(git push:* main*)` etc.
exit 0
