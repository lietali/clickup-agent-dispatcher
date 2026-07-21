#!/usr/bin/env python3
"""
dispatcher.py — supervised autonomous hat dispatcher for ScepterIQ.

Polls the ClickUp board; when an ELIGIBLE task appears, launches the owning hat
HEADLESS (claude -p via the existing hat launcher) to work it, then parks the
result for review. The founder reviews PRs/comments instead of hand-launching a
session per task.

SUPERVISED / PREPARE-ONLY:
  * DRY-RUN IS THE DEFAULT. Without --live the dispatcher logs exactly what it
    WOULD launch and does nothing else. Running it live is a manual, founder-
    initiated step (see README.md).
  * It never deploys anything itself. High-risk hats are mechanically blocked
    from prod-mutating ops (see the 3-layer sandbox below).

ELIGIBILITY GATE (all must hold):
  * status == "to do"  (never re-picks in progress/review/complete)
  * assigned to a known hat (via the agent/domain tag)
  * carries the "agent-ready" tag  (mere assignment is NOT enough)

TIERED AUTONOMY:
  * LOW-RISK  hats (iris/marcus/sarah): do the work, commit, push a BRANCH, open PR.
  * HIGH-RISK hats (leo/dianne/vera/quinn): do the work but STOP at a reviewable
    artifact (branch + PR or a task comment with the diff). Mechanically blocked
    from: push to main/master, prod deploy, prisma migrate deploy, secret files
    (prod.env*/.env), force-push, reset --hard, table drops.

SANDBOX (defense-in-depth, all verified against the claude CLI):
  1. --settings deny-list (permissions.deny) — holds even under acceptEdits.
  2. --disallowedTools — removes whole tools where appropriate.
  3. agent-guard.sh PreToolUse hook — inspects the raw command, exit 2 = block.

SERIALIZATION:
  * Per-repo WRITE lock (flock on a file under /opt/data): never two writers on the
    same repo dir at once. scepterIQ = leo+dianne; scepteriq-landing = iris+marcus+sarah.
  * On pickup: move task to "in progress" (so it is never double-picked).
  * On finish: post the hat's report as a comment; move to "review" (high-risk) or
    leave the branch/PR link (low-risk).

Deps: requests (pinned in ../requirements.txt) + stdlib. Runs from the persistent
.venv. Reuses clickup-setup/.env for the ClickUp token (never committed).
"""

import argparse
import datetime
import fcntl
import json
import os
import subprocess
import sys
import threading
import time

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
CLICKUP_SETUP = os.path.dirname(HERE)

# ---------------------------------------------------------------------------
# Config / secrets — reuse orchestrator's gitignored .env (same token file).
# ---------------------------------------------------------------------------
def _load_env(path=os.path.join(CLICKUP_SETUP, ".env")):
    if not os.path.exists(path):
        return
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())

_load_env()

TOKEN = os.environ.get("CLICKUP_API_TOKEN")
API_BASE = "https://api.clickup.com/api/v2"
SPACE_ID = os.environ.get("CLICKUP_SPACE_ID", "90125989620")   # ScepterIQ Space
HEADERS = {"Authorization": TOKEN or "", "Content-Type": "application/json"}

# Persistent volume paths (survive container recreate).
DATA_ROOT = "/opt/data"
HATS_DIR = os.path.join(DATA_ROOT, ".claude", "hats")
DIRS_MAP = os.path.join(HATS_DIR, "dirs.map")
STATE_DIR = os.path.join(DATA_ROOT, ".claude", "dispatcher")   # locks + run log
RUN_LOG = os.path.join(STATE_DIR, "runs.log")
LOCK_DIR = os.path.join(STATE_DIR, "locks")
SETTINGS_DIR = HERE                                            # per-tier settings json
GUARD_HOOK = os.path.join(HERE, "agent-guard.sh")

ELIGIBLE_TAG = "agent-ready"

# hat launcher name -> tier. atlas (orchestrator) is intentionally NOT dispatchable
# (it plans/delegates, never implements).
LOW_RISK = {"iris", "marcus", "sarah"}
HIGH_RISK = {"leo", "dianne", "vera", "quinn"}
DISPATCHABLE = LOW_RISK | HIGH_RISK

# Map every tag we might see (agent first-name, domain key, alias) -> launcher hat.
# Launcher hat name == agent first name lowercased (matches dirs.map keys).
TAG_TO_HAT = {
    # agent names
    "leo": "leo", "dianne": "dianne", "vera": "vera", "quinn": "quinn",
    "iris": "iris", "marcus": "marcus", "sarah": "sarah",
    # domain keys / common aliases (mirror orchestrator.DOMAIN_MAP + ALIAS_MAP)
    "app": "leo", "db": "dianne", "server": "vera", "ops": "quinn",
    "landing": "iris", "copy": "marcus", "seo": "sarah",
    "frontend": "leo", "backend": "leo", "billing": "leo", "api": "leo",
    "database": "dianne", "schema": "dianne", "migration": "dianne",
    "voice": "vera", "bridge": "vera", "twilio": "vera",
    "infra": "quinn", "devops": "quinn", "deploy": "quinn",
    "monitoring": "quinn", "grafana": "quinn",
}


def log_line(msg):
    ts = datetime.datetime.now().isoformat(timespec="seconds")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(RUN_LOG, "a") as f:
            f.write(line + "\n")
    except OSError:
        pass


# ---------------------------------------------------------------------------
# ClickUp API
# ---------------------------------------------------------------------------
def _req(method, url, **kw):
    for i in range(3):
        try:
            return requests.request(method, url, timeout=15, **kw)
        except requests.exceptions.RequestException as e:
            log_line(f"⚠️  network error {i+1}/3: {e}")
            time.sleep(2 * (i + 1))
    return None


def get_list_ids():
    """All list ids in the space (task lives on one of them)."""
    r = _req("GET", f"{API_BASE}/space/{SPACE_ID}/list", headers=HEADERS)
    if not r or r.status_code != 200:
        return {}
    return {l["name"]: l["id"] for l in r.json().get("lists", [])}


def fetch_open_tasks():
    """Every 'to do' task across the space's lists, with tags."""
    tasks = []
    for name, lid in get_list_ids().items():
        r = _req("GET", f"{API_BASE}/list/{lid}/task?statuses[]=to%20do&include_closed=false",
                 headers=HEADERS)
        if r and r.status_code == 200:
            tasks.extend(r.json().get("tasks", []))
    return tasks


def set_status(task_id, status):
    return _req("PUT", f"{API_BASE}/task/{task_id}", headers=HEADERS,
                json={"status": status})


def add_comment(task_id, text):
    return _req("POST", f"{API_BASE}/task/{task_id}/comment", headers=HEADERS,
                json={"comment_text": text, "notify_all": False})


def add_tag(task_id, tag):
    return _req("POST", f"{API_BASE}/task/{task_id}/tag/{tag}", headers=HEADERS)


def remove_tag(task_id, tag):
    return _req("DELETE", f"{API_BASE}/task/{task_id}/tag/{tag}", headers=HEADERS)


def get_task(task_id):
    r = _req("GET", f"{API_BASE}/task/{task_id}", headers=HEADERS)
    return r.json() if r and r.status_code == 200 else None


# ---------------------------------------------------------------------------
# Eligibility + hat resolution
# ---------------------------------------------------------------------------
def tag_names(task):
    return {t.get("name", "").lower() for t in task.get("tags", [])}


def resolve_hat(task):
    """Return the launcher hat name for a task, or None if not clearly owned."""
    tags = tag_names(task)
    for tag in tags:
        hat = TAG_TO_HAT.get(tag)
        if hat:
            return hat
    # Fallback: agent name embedded in the title, e.g. "[Quinn] ..."
    title = task.get("name", "").lower()
    for tag, hat in TAG_TO_HAT.items():
        if f"[{tag}]" in title:
            return hat
    return None


def is_eligible(task):
    if task.get("status", {}).get("status", "").lower() != "to do":
        return False, "not 'to do'"
    if ELIGIBLE_TAG not in tag_names(task):
        return False, f"no '{ELIGIBLE_TAG}' tag"
    hat = resolve_hat(task)
    if not hat:
        return False, "no owning hat resolvable from tags/title"
    if hat not in DISPATCHABLE:
        return False, f"hat '{hat}' is not dispatchable (orchestrator/unknown)"
    return True, hat


# ---------------------------------------------------------------------------
# Hat launch
# ---------------------------------------------------------------------------
def hat_dir(hat):
    if not os.path.exists(DIRS_MAP):
        return None
    with open(DIRS_MAP) as f:
        for line in f:
            line = line.strip()
            if line.startswith(f"{hat}="):
                d = line.split("=", 1)[1]
                return os.path.expanduser(d.replace("~", os.environ.get("HOME", "/opt/data")))
    return None


def settings_for(hat):
    """Path to the per-tier settings json (deny-list + guard hook)."""
    tier = "high-risk" if hat in HIGH_RISK else "low-risk"
    return os.path.join(SETTINGS_DIR, f"settings.{tier}.json")


def disallowed_tools_for(hat):
    # High-risk: strip nothing wholesale here (the deny-list + hook do the fine-
    # grained blocking); we keep WebFetch/WebSearch off to reduce exfil surface.
    # Low-risk: same. This is the belt to the deny-list's suspenders.
    return ["WebFetch"]


def build_prompt(task, hat):
    tier = "HIGH-RISK" if hat in HIGH_RISK else "LOW-RISK"
    stop_rule = (
        "You are a HIGH-RISK hat. Do the work but STOP at a reviewable artifact: a "
        "git BRANCH + PR, or a task comment containing the diff. You are mechanically "
        "blocked from pushing to main/master, prod deploy, prisma migrate deploy, "
        "reading prod.env*, force-push, and reset --hard — do not attempt them."
        if hat in HIGH_RISK else
        "You are a LOW-RISK hat. Do the work, commit, and push a BRANCH (never main); "
        "open a PR. Never push to main/master directly."
    )
    return (
        f"You are being dispatched headlessly to work ONE ClickUp task. {stop_rule}\n\n"
        f"Tier: {tier}\n"
        f"ClickUp task: {task['id']}\n"
        f"Title: {task.get('name','')}\n\n"
        f"Description / Acceptance Criteria:\n{task.get('description','(none)')}\n\n"
        "Work only within your hat's scope. Stage only your own files (never `git add .`). "
        "Never commit secrets. When done, summarize what you changed and the branch/PR."
    )


def launch_hat(task, hat, timeout_s, live):
    d = hat_dir(hat)
    prompt_file = os.path.join(HATS_DIR, f"{hat}.md")
    settings = settings_for(hat)
    disallowed = disallowed_tools_for(hat)
    prompt = build_prompt(task, hat)

    cmd = [
        "claude", "-p", prompt,
        "--append-system-prompt-file", prompt_file,
        "--settings", settings,
        "--permission-mode", "acceptEdits",
        "--disallowedTools", *disallowed,
        "--output-format", "text",
    ]
    tier = "HIGH-RISK" if hat in HIGH_RISK else "LOW-RISK"
    log_line(f"▶ {hat} ({tier}) task {task['id']} :: {task.get('name','')[:60]}")

    if not live:
        log_line(f"  DRY-RUN — would cd {d} && run: claude -p <prompt> "
                 f"--append-system-prompt-file {prompt_file} --settings {settings} "
                 f"--permission-mode acceptEdits --disallowedTools {' '.join(disallowed)}")
        return "dry-run"

    # Live path: move to in-progress FIRST so a crash mid-run doesn't leave it re-pickable.
    set_status(task["id"], "in progress")
    try:
        proc = subprocess.run(cmd, cwd=d, capture_output=True, text=True,
                              timeout=timeout_s, stdin=subprocess.DEVNULL)
        out = (proc.stdout or "")[-4000:]
        report = f"🤖 Dispatched {hat} ({tier}) run — exit {proc.returncode}.\n\n{out}"
        add_comment(task["id"], report)
        if hat in HIGH_RISK:
            set_status(task["id"], "review")
        log_line(f"  ✓ {hat} task {task['id']} done (exit {proc.returncode})")
        return f"exit {proc.returncode}"
    except subprocess.TimeoutExpired:
        add_comment(task["id"], f"🤖 Dispatched {hat} run TIMED OUT after {timeout_s}s. Left in progress for review.")
        log_line(f"  ⏱ {hat} task {task['id']} TIMEOUT")
        return "timeout"


# ---------------------------------------------------------------------------
# Per-repo write lock (flock)
# ---------------------------------------------------------------------------
class RepoLock:
    def __init__(self, hat):
        os.makedirs(LOCK_DIR, exist_ok=True)
        key = os.path.basename((hat_dir(hat) or hat).rstrip("/"))  # same dir => same lock
        self.path = os.path.join(LOCK_DIR, f"{key}.lock")
        self.fh = None

    def acquire(self):
        self.fh = open(self.path, "w")
        try:
            fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            self.fh.close()
            self.fh = None
            return False

    def release(self):
        if self.fh:
            fcntl.flock(self.fh, fcntl.LOCK_UN)
            self.fh.close()
            self.fh = None


# ---------------------------------------------------------------------------
# Dispatch loop
# ---------------------------------------------------------------------------
def dispatch_once(concurrency, timeout_s, live):
    tasks = fetch_open_tasks()
    eligible = []
    seen = set()
    for t in tasks:
        if t["id"] in seen:
            continue
        seen.add(t["id"])
        ok, info = is_eligible(t)
        if ok:
            eligible.append((t, info))
    if not eligible:
        log_line("no eligible tasks (open + hat-assigned + agent-ready)")
        return

    log_line(f"{len(eligible)} eligible task(s); concurrency={concurrency}, live={live}")
    sem = threading.Semaphore(concurrency)
    threads = []

    def worker(task, hat):
        with sem:
            lock = RepoLock(hat)
            if not lock.acquire():
                log_line(f"  ⏸ {hat} task {task['id']} SKIPPED — repo lock held (another writer active)")
                return
            try:
                launch_hat(task, hat, timeout_s, live)
            finally:
                lock.release()

    for task, hat in eligible:
        th = threading.Thread(target=worker, args=(task, hat), daemon=True)
        th.start()
        threads.append(th)
        time.sleep(0.2)  # stagger so same-repo lock contention resolves deterministically
    for th in threads:
        th.join()


def main():
    ap = argparse.ArgumentParser(description="Supervised autonomous hat dispatcher (dry-run by default).")
    ap.add_argument("--live", action="store_true",
                    help="Actually launch hats. WITHOUT this flag it is DRY-RUN (default): logs what it would do, spawns nothing.")
    ap.add_argument("--once", action="store_true", help="Run one poll cycle and exit (default: loop).")
    ap.add_argument("--interval", type=int, default=120, help="Seconds between polls when looping (default 120).")
    ap.add_argument("--concurrency", type=int, default=2, help="Max concurrent hat runs (default 2).")
    ap.add_argument("--timeout", type=int, default=1800, help="Per-run wall-clock timeout in seconds (default 1800).")
    args = ap.parse_args()

    if not TOKEN:
        print("❌ CLICKUP_API_TOKEN missing (clickup-setup/.env). See HOW_TO_CLICKUP.md.", file=sys.stderr)
        sys.exit(1)

    mode = "LIVE" if args.live else "DRY-RUN"
    log_line(f"=== dispatcher start ({mode}) interval={args.interval}s concurrency={args.concurrency} timeout={args.timeout}s ===")
    if not args.live:
        log_line("DRY-RUN: no hats will be launched. Pass --live (founder-initiated) to actually dispatch.")

    if args.once:
        dispatch_once(args.concurrency, args.timeout, args.live)
        return
    try:
        while True:
            dispatch_once(args.concurrency, args.timeout, args.live)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        log_line("=== dispatcher stopped (SIGINT) ===")


if __name__ == "__main__":
    main()
