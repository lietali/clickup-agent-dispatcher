#!/usr/bin/env bash
# agent-guard.sh — PreToolUse hook for headless hat runs launched by dispatcher.py.
#
# THIN SHIM. All matching logic lives in agent_guard.py (rewritten 2026-07-31,
# ClickUp 869ec1rja). This file stays as the entry point so the `command` paths in
# settings.high-risk.json / settings.low-risk.json / settings.read-only.json do not
# have to change.
#
# Contract: exit 2 = block the tool call (stderr is shown to the model); exit 0 = allow.
#
# WHY THE REWRITE: this script used to `tr` the whole command to lowercase and run
# glob `case` patterns over it, which blocked legitimate work — any branch containing
# "main" (domain-validation, maintenance-window), any commit MESSAGE or FILENAME
# mentioning "docker compose up", and read-only `grep -rn prod.env docs/`. See the
# docstring in agent_guard.py and the fixtures in test_agent_guard.sh.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GUARD_PY="$HERE/agent_guard.py"

# Resolve an interpreter. PATH first, then known-good absolute fallbacks.
PY=""
for cand in python3 /usr/bin/python3 /opt/hermes/.venv/bin/python3 \
            /opt/data/home/.venvs/pre-commit/bin/python3; do
  if command -v "$cand" >/dev/null 2>&1; then PY="$cand"; break; fi
done

# FAIL CLOSED. A security guard that silently vanishes is worse than one that is
# loudly broken: without an interpreter we cannot inspect the command at all, so we
# must not wave it through. If you hit this, the container is broken — fix python3.
if [ -z "$PY" ] || [ ! -f "$GUARD_PY" ]; then
  echo "🚫 BLOCKED by agent-guard: guard could not run (interpreter or ${GUARD_PY##*/} missing) — failing closed. This is an infrastructure fault, not a policy decision; report it to the founder." >&2
  exit 2
fi

exec "$PY" "$GUARD_PY"
