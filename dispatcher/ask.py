#!/usr/bin/env python3
"""
ask.py — hat-to-hat 'ask' primitive (headless, READ-ONLY, inline answer).

Purpose: stop hats blocking on cross-hat lookups. Instead of filing a task like
"[Quinn] Pull prod logs + Sentry for 2 demo calls", a hat calls:

    ask.py quinn "What Sentry errors + prod-log lines match callSid CAxxxx in the
                  last 2h? Read-only summary please."

…which launches a HEADLESS `claude -p` session of the target hat (quinn) under a
strict READ-ONLY settings profile, asks the scoped question, captures the target
hat's final text, and returns it INLINE to the caller. The asked hat answers using
ITS OWN mapped read tools (obs.py, gcx, ssh oracle-zt reads) — least-privilege from
ClickUp 869e7baue stays intact; this does NOT broaden any hat's tool env.

Guarantees (ClickUp 869e7vtnu, Atlas-revised scope = capability B only):
- READ-ONLY: the asked session uses settings.read-only.json (full irreversible-op
  deny-list + agent-guard hook + all git writes denied + Write/Edit tools disallowed).
  It cannot write, commit, push, deploy, migrate, or read secret files.
- DEPTH-1: an ask session may NOT spawn another ask session. Enforced two ways:
  (1) ASK_DEPTH env is incremented and refused at depth >= 1; (2) settings.read-only
  denies Bash(*ask.py*)/*dispatcher.py* so the asked hat can't shell out to ask again.
- Timeout + concurrency cap + run log (shares the dispatcher's run log + a semaphore
  file lock so ask + dispatcher runs together respect one global cap).

Deps: stdlib only (reuses dispatcher.py helpers). Runs from /opt/data/.claude/venv.
"""
import argparse
import datetime
import fcntl
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# Reuse dispatcher's single source of truth for hat resolution + paths.
import dispatcher as D  # noqa: E402

READONLY_SETTINGS = os.path.join(HERE, "settings.read-only.json")
# An ask sub-session is HEADLESS, so it runs the pinned worker model + fallback.
# Reuse dispatcher's constants — single source of truth, no duplicated literal; the
# HAT_WORKER_MODEL / HAT_WORKER_FALLBACK_MODEL env overrides therefore apply here too.
ASK_MODEL = D.WORKER_MODEL
# An `ask` that dies because the primary model blipped is a wasted round-trip for the
# asking hat, and it cannot retry (depth-1 rule). ClickUp 869e9ahbc.
ASK_FALLBACK_MODEL = D.WORKER_FALLBACK_MODEL
ASK_LOG = os.path.join(D.STATE_DIR, "ask.log")
ASK_LOCK_DIR = os.path.join(D.STATE_DIR, "ask-locks")
MAX_CONCURRENCY = int(os.environ.get("ASK_CONCURRENCY", "3"))

# Tools that can mutate the filesystem/state — removed wholesale for read-only asks.
ASK_DISALLOWED = ["WebFetch", "Write", "Edit", "MultiEdit", "NotebookEdit"]


def ask_log(msg):
    ts = datetime.datetime.now().isoformat(timespec="seconds")
    line = f"[{ts}] {msg}"
    print(line, file=sys.stderr, flush=True)
    try:
        os.makedirs(D.STATE_DIR, exist_ok=True)
        with open(ASK_LOG, "a") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _acquire_slot():
    """Global concurrency cap across ask sessions (best-effort flock over N slots)."""
    os.makedirs(ASK_LOCK_DIR, exist_ok=True)
    for i in range(MAX_CONCURRENCY):
        fh = open(os.path.join(ASK_LOCK_DIR, f"slot{i}.lock"), "w")
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fh
        except OSError:
            fh.close()
    return None


OBS_RO = "/opt/data/repos/scepteriq-repos/clickup-setup/dispatcher/obs-ro"
DB_RO = "/opt/data/repos/scepteriq-repos/clickup-setup/dispatcher/db-ro"


def build_ask_prompt(hat, question):
    return (
        "You are being asked a SCOPED, READ-ONLY question by another hat via the "
        "hat-to-hat 'ask' channel. Answer ONLY from your own read-only tools.\n\n"
        "TOOLS — invoke by these EXACT commands (other forms get permission-gated and "
        "fail in this headless channel; do NOT prefix with python or use other paths):\n"
        f"  • Observability (Sentry/PostHog/GA4/GSC): run `{OBS_RO} <args>` directly. "
        f"E.g. `{OBS_RO} sentry issues --project scepteriq-app --days 14`. "
        f"Use `{OBS_RO} -h` and `{OBS_RO} <subcommand> -h` for exact flags.\n"
        "  • Grafana: `gcx --config /opt/data/home/.config/gcx/config.yaml <args>`.\n"
        f"  • Database (READ-ONLY Postgres/Neon): run `{DB_RO} \"<SQL>\"` with ONE SELECT. "
        f"E.g. `{DB_RO} \"SELECT count(*) FROM \\\"User\\\";\"`. Connects as a SELECT-only "
        f"role inside a read-only transaction — writes are rejected. SELECT only.\n"
        "You are mechanically blocked from any write/commit/push/deploy/migrate/"
        "secret-read/ssh — do not attempt them, and do not start another 'ask' session. "
        "Be concise and factual: give the answer and the evidence you pulled, nothing more. "
        "If a tool genuinely fails, say what you tried and the exact error.\n\n"
        f"You are the '{hat}' hat.\n"
        f"QUESTION:\n{question}\n"
    )


def ask(hat, question, timeout_s):
    hat = hat.lower().strip()
    # Depth-1 guard: refuse if we're already inside an ask session.
    depth = int(os.environ.get("ASK_DEPTH", "0"))
    if depth >= 1:
        ask_log(f"✗ REFUSED nested ask (depth={depth}) -> {hat}: depth-1 cap")
        print("ERROR: ask depth-1 cap — an ask session may not start another ask.",
              file=sys.stderr)
        return 3

    if hat not in D.DISPATCHABLE and hat != "atlas" and hat not in D.TAG_TO_HAT.values():
        # allow any known launcher hat (dispatchable set + orchestrator)
        pass
    hat_dir = D.hat_dir(hat)
    prompt_file = os.path.join(D.HATS_DIR, f"{hat}.md")
    if not hat_dir or not os.path.exists(prompt_file):
        print(f"ERROR: unknown hat '{hat}' (no dir/prompt). Known: "
              f"{sorted(D.DISPATCHABLE)}", file=sys.stderr)
        return 2

    slot = _acquire_slot()
    if slot is None:
        ask_log(f"⏸ ask -> {hat} SKIPPED — all {MAX_CONCURRENCY} slots busy")
        print(f"ERROR: ask concurrency cap ({MAX_CONCURRENCY}) reached; retry shortly.",
              file=sys.stderr)
        return 4

    cmd = [
        "claude", "-p", build_ask_prompt(hat, question),
        # Headless => Sonnet 5 (founder ruling 2026-07-25). Imported from dispatcher so
        # there is ONE source of truth for the id (and one env override, HAT_WORKER_MODEL).
        "--model", ASK_MODEL,
        "--fallback-model", ASK_FALLBACK_MODEL,
        "--append-system-prompt-file", prompt_file,
        "--settings", READONLY_SETTINGS,
        "--permission-mode", "acceptEdits",   # deny-list still wins over acceptEdits
        "--disallowedTools", *ASK_DISALLOWED,
        "--output-format", "text",
    ]
    env = dict(os.environ, ASK_DEPTH="1")     # mark child so it can't ask again
    ask_log(f"▶ ask -> {hat} model={ASK_MODEL} : {question[:70]}")
    try:
        proc = subprocess.run(cmd, cwd=hat_dir, capture_output=True, text=True,
                              timeout=timeout_s, stdin=subprocess.DEVNULL, env=env)
        answer = (proc.stdout or "").strip()
        ask_log(f"  ✓ ask -> {hat} done (exit {proc.returncode}, {len(answer)} chars)")
        # INLINE answer to stdout (this is what the calling hat consumes).
        print(answer)
        if proc.returncode != 0 and not answer:
            print(f"(ask: {hat} exited {proc.returncode} with no output)", file=sys.stderr)
        return 0
    except subprocess.TimeoutExpired:
        ask_log(f"  ⏱ ask -> {hat} TIMEOUT after {timeout_s}s")
        print(f"ERROR: ask -> {hat} timed out after {timeout_s}s.", file=sys.stderr)
        return 5
    finally:
        fcntl.flock(slot, fcntl.LOCK_UN)
        slot.close()


def main():
    ap = argparse.ArgumentParser(
        description="Ask another hat a scoped READ-ONLY question (headless, inline answer).")
    ap.add_argument("hat", help="target hat (e.g. quinn, vera, dianne, leo, sarah, marcus, iris)")
    ap.add_argument("question", help="a scoped, read-only question")
    ap.add_argument("--timeout", type=int, default=600, help="per-ask timeout seconds (default 600)")
    a = ap.parse_args()
    sys.exit(ask(a.hat, a.question, a.timeout))


if __name__ == "__main__":
    main()
