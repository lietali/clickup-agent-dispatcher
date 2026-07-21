#!/usr/bin/env bash
# repo-lock.sh — one-writer-per-repo coordination for ScepterIQ hats (manual + dispatched).
#
# WHY: multiple hats can target the same repo (scepterIQ = leo+dianne;
# scepteriq-landing = iris+marcus+sarah). Two writers editing the same repo
# concurrently corrupt each other. This gives every hat a shared lock keyed by the
# repo directory, in the SAME lock dir the dispatcher uses, so a human-launched hat
# and an auto-dispatched hat coordinate on the ONE file.
#
# TWO MODES (pick by how you're running):
#
#   run  <repo-dir> -- <cmd...>   Hard kernel flock held for the wrapped command's
#                                 lifetime. Exits non-zero WITHOUT running <cmd> if
#                                 the repo is already locked. Use for dispatched /
#                                 scripted work (one process = can hold the lock).
#
#   acquire <repo-dir> [ttl_min] Advisory lock for INTERACTIVE sessions. A Claude
#   release <repo-dir>           session runs each command in a fresh shell, so a
#   status  <repo-dir>           kernel flock can't survive across tool calls — this
#                                 writes an owner file (who/when/pid) instead. It's
#                                 COOPERATIVE: hats must check it. Stale locks (older
#                                 than ttl_min, default 60) are auto-reclaimable.
#
# Better than locking for TRUE parallel writers on one repo: use a git worktree
# (isolated dir + branch, merge via PR) — see AGENTS_AUTONOMY.md. No lock needed then.

set -euo pipefail

LOCK_DIR="/opt/data/.claude/dispatcher/locks"
mkdir -p "$LOCK_DIR"

_key() {  # repo dir -> lock key (matches dispatcher: basename of the repo dir)
  basename "$(cd "$1" 2>/dev/null && pwd || echo "$1")"
}

_owner_file() { echo "$LOCK_DIR/$(_key "$1").owner"; }
_flock_file() { echo "$LOCK_DIR/$(_key "$1").lock"; }

_now() { date +%s; }
_who() { echo "${HAT:-${USER:-unknown}}@$(hostname 2>/dev/null || echo host):$$"; }

cmd="${1:-}"; shift || true

case "$cmd" in
  run)
    repo="${1:-}"; shift || true
    [ "${1:-}" = "--" ] && shift || { echo "usage: repo-lock.sh run <repo-dir> -- <cmd...>" >&2; exit 2; }
    [ -n "$repo" ] || { echo "repo-lock: missing repo dir" >&2; exit 2; }
    lf="$(_flock_file "$repo")"
    exec 9>"$lf"
    if ! flock -n 9; then
      echo "🔒 repo-lock: '$(_key "$repo")' is LOCKED by another writer — not running. Retry later or use a worktree." >&2
      exit 3
    fi
    # hold fd 9 for the child's lifetime; released automatically on exit
    "$@"
    ;;

  acquire)
    repo="${1:-}"; ttl_min="${2:-60}"
    [ -n "$repo" ] || { echo "usage: repo-lock.sh acquire <repo-dir> [ttl_min]" >&2; exit 2; }
    of="$(_owner_file "$repo")"
    if [ -f "$of" ]; then
      owner="$(sed -n '1p' "$of")"; ts="$(sed -n '2p' "$of")"; ts="${ts:-0}"
      age=$(( $(_now) - ts ))
      if [ "$age" -lt $(( ttl_min * 60 )) ]; then
        echo "🔒 repo-lock: '$(_key "$repo")' already held by ${owner} ($((age/60))m ago). NOT acquired." >&2
        echo "   If that session is dead, run: repo-lock.sh release '$repo'  (or wait for the ${ttl_min}m TTL)." >&2
        exit 3
      fi
      echo "♻️  repo-lock: reclaiming STALE lock on '$(_key "$repo")' (was ${owner}, $((age/60))m old > ${ttl_min}m TTL)." >&2
    fi
    { _who; _now; date -Iseconds; } > "$of"
    echo "✅ repo-lock: acquired '$(_key "$repo")' for $(_who). Release with: repo-lock.sh release '$repo'"
    ;;

  release)
    repo="${1:-}"; [ -n "$repo" ] || { echo "usage: repo-lock.sh release <repo-dir>" >&2; exit 2; }
    of="$(_owner_file "$repo")"
    if [ -f "$of" ]; then rm -f "$of"; echo "✅ repo-lock: released '$(_key "$repo")'."; else echo "repo-lock: '$(_key "$repo")' was not locked."; fi
    ;;

  status)
    repo="${1:-}"; [ -n "$repo" ] || { echo "usage: repo-lock.sh status <repo-dir>" >&2; exit 2; }
    of="$(_owner_file "$repo")"; lf="$(_flock_file "$repo")"
    if [ -f "$of" ]; then
      owner="$(sed -n '1p' "$of")"; ts="$(sed -n '2p' "$of")"; ts="${ts:-0}"
      echo "🔒 $(_key "$repo"): advisory-held by ${owner} ($(( ($(_now)-ts)/60 ))m ago)"
    else
      echo "🔓 $(_key "$repo"): free (advisory)"
    fi
    if [ -f "$lf" ] && flock -n 8 8>"$lf" 2>/dev/null; then :; else
      [ -f "$lf" ] && echo "   (kernel flock currently held — a scripted/dispatched writer is active)"
    fi
    ;;

  *)
    cat >&2 <<'USAGE'
repo-lock.sh — one-writer-per-repo coordination
  run     <repo-dir> -- <cmd...>   hard flock for a wrapped command (scripted/dispatched)
  acquire <repo-dir> [ttl_min]     advisory lock for interactive sessions (default TTL 60m)
  release <repo-dir>               release an advisory lock
  status  <repo-dir>               show lock state
USAGE
    exit 2 ;;
esac
