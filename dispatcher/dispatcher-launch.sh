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

# HOME pin (added 2026-07-24 after the s6 cutover). The hat system runs under
# HOME=/opt/data — that is where git credentials, ssh config, and PATH resolve. The new
# s6 `with-contenv` boot defaults HOME=/root, where git finds NO credentials and drops to
# an interactive `Username for 'https://github.com':` prompt that hangs forever with no
# TTY — silently wedging the whole dispatch loop. Pin HOME here so the dispatcher and
# every hat it spawns inherit the correct home. GIT_TERMINAL_PROMPT=0 is belt-and-braces:
# any future credential miss becomes a fast git failure the dispatcher can report, never a
# hang. Embedded directly in the tmux command below so it does not depend on inherited env.
HAT_HOME="/opt/data"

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

# Reap any lingering dispatcher.py python child before (re)starting. A `tmux
# kill-session` removes the session but does NOT immediately reap the python process
# piped to `tee` — if it's mid-cycle it can poll once more and race the fresh process
# (double-launching e.g. an Atlas review). Kill it and WAIT for it to actually exit so
# only one dispatcher ever polls. Matches by the exact script path (not a broad pkill).
#
# ANCHORED on the venv python path (fix 2026-10-16, Hermes). The old pattern
# "python.*$DISP --live" also matched the TMUX SERVER process: the server keeps the
# cmdline of the client that started it ("tmux new-session -d -s dispatcher ... python
# .../dispatcher.py --live ..."), plus the "sh -c" wrapper. So every dispatcher restart
# SIGTERMed the whole tmux server and closed every other session on it (Leo/Quinn hat
# windows died at the 17:34 restart). "^$VENV $DISP --live" only matches the python process.
DISP_PAT="^$VENV $DISP --live"
if pgrep -f "$DISP_PAT" >/dev/null 2>&1; then
  echo "dispatcher-launch: reaping lingering dispatcher process before restart"
  pkill -TERM -f "$DISP_PAT" 2>/dev/null || true
  for _ in $(seq 1 20); do            # up to ~10s for graceful exit
    pgrep -f "$DISP_PAT" >/dev/null 2>&1 || break
    sleep 0.5
  done
  pkill -KILL -f "$DISP_PAT" 2>/dev/null || true   # force if still alive
fi

tmux new-session -d -s "$SESSION" \
  "HOME=$HAT_HOME PATH=/opt/data/.local/bin:/opt/data/home/.local/bin:/usr/local/bin:/usr/bin:/bin GIT_TERMINAL_PROMPT=0 $VENV $DISP --live --review-lane --interval $INTERVAL --concurrency $CONCURRENCY --timeout $TIMEOUT 2>&1 | tee -a $LOG"
echo "dispatcher-launch: started '$SESSION' (--live --review-lane interval=$INTERVAL concurrency=$CONCURRENCY timeout=$TIMEOUT)"
exit 0
