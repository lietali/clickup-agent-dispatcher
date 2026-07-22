#!/usr/bin/env bash
# dispatcher-launch.sh — idempotent boot launcher for the hat dispatcher.
#
# Called by /opt/data/hooks/quinn-ops-init.sh on every boot so the autonomy system
# auto-starts and survives reboot / container recreate. Safe to run anytime:
#   - if a `dispatcher` tmux session already exists, it does NOTHING (no double-start).
#   - never fails the boot (all errors swallowed by the caller; we also guard here).
#
# Comes up in --live mode (founder-greenlit). This is safe because the dispatcher only
# acts on tasks carrying the `agent-ready` tag — an empty tag set means it just polls.
# To pause the whole system: `tmux kill-session -t dispatcher` (a reboot re-launches it;
# to disable across reboots, comment out the call in quinn-ops-init.sh).

SESSION="dispatcher"
VENV="/opt/data/.claude/venv/bin/python"
DISP="/opt/data/repos/scepteriq-repos/clickup-setup/dispatcher/dispatcher.py"
LOG="/opt/data/.claude/dispatcher/dispatcher.out"
INTERVAL="${DISPATCHER_INTERVAL:-120}"
CONCURRENCY="${DISPATCHER_CONCURRENCY:-2}"
TIMEOUT="${DISPATCHER_TIMEOUT:-1800}"

# Prereqs — if anything's missing, log and exit 0 (don't break boot).
command -v tmux >/dev/null 2>&1 || { echo "dispatcher-launch: tmux missing, skip"; exit 0; }
[ -x "$VENV" ] || { echo "dispatcher-launch: venv python missing ($VENV), skip"; exit 0; }
[ -f "$DISP" ] || { echo "dispatcher-launch: dispatcher.py missing ($DISP), skip"; exit 0; }

mkdir -p /opt/data/.claude/dispatcher

# Idempotent: already running? do nothing.
if tmux has-session -t "$SESSION" 2>/dev/null; then
  echo "dispatcher-launch: session '$SESSION' already running, nothing to do"
  exit 0
fi

tmux new-session -d -s "$SESSION" \
  "$VENV $DISP --live --review-lane --interval $INTERVAL --concurrency $CONCURRENCY --timeout $TIMEOUT 2>&1 | tee -a $LOG"
echo "dispatcher-launch: started '$SESSION' (--live --review-lane interval=$INTERVAL concurrency=$CONCURRENCY timeout=$TIMEOUT)"
exit 0
