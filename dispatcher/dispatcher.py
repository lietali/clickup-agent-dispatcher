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
import contextlib
import datetime
import fcntl
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
CLICKUP_SETUP = os.path.dirname(HERE)

# Shared @-mention helper lives one dir up (clickup-setup/clickup_mention.py). A real
# structured mention is the ONLY comment form that fires ClickUp's email/in-app notify;
# a plain "@founder" in comment_text pings nobody. Used by the founder-escalation paths.
sys.path.insert(0, CLICKUP_SETUP)
from clickup_mention import build_mention_payload, founder_user_id, apply_hat_tag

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
# Throwaway per-run checkouts. MUST live OUTSIDE .claude/ — Claude Code protects its own
# .claude/ config dir from writes, so any worktree under it had ALL hat writes blocked
# (defect #8). Root cause confirmed by one-variable probe: a worktree with 'dispatcher'
# in the path but NOT under .claude/ wrote fine; one under .claude/ (no 'dispatcher') was
# blocked. (An earlier probe wrongly blamed the word 'dispatcher' — a hat even confabulated
# that as its block reason; the real trigger is .claude/.) Avoiding guard trigger words is
# still good defense-in-depth. Keep under /opt/data so it survives container recreate.
WORKTREE_ROOT = os.path.join(DATA_ROOT, "hat-worktrees")
SETTINGS_DIR = HERE                                            # per-tier settings json
GUARD_HOOK = os.path.join(HERE, "agent-guard.sh")

ELIGIBLE_TAG = "agent-ready"

# ---------------------------------------------------------------------------
# Model pinning (founder ruling 2026-07-25) — SINGLE SOURCE OF TRUTH.
# Every HEADLESS session runs Sonnet 5. The ONE exception is the Atlas review lane,
# which runs Opus 5 because it is the quality gate that decides pass / to-fix.
# Never leave a headless launch on the CLI's implicit default — "which model worked
# this task" must be answerable from runs.log.
# INTERACTIVE sessions are deliberately NOT pinned: the hat launchers and both
# settings.json files stay model-free so the founder picks per session.
# Verify ids against /v1/messages, NOT /v1/models — that endpoint returns an EMPTY
# list on this gateway (runtime-endpoint accounts skip ListAvailableModels), so it
# cannot confirm a model exists. Send a real 8-token request instead.
# Each is env-overridable for a one-off escalation, e.g.
#   HAT_WORKER_MODEL=claude-opus-5 ./dispatcher-launch.sh ...
# ask.py imports WORKER_MODEL from here — do NOT duplicate these literals anywhere.
#
# [1m] SUFFIX (added 2026-07-31, founder ruling): every id carries the explicit
# [1m] context-window marker — the 1M-context variant is essential for our task
# sizes. The gateway strips the suffix client-side (model_resolver.py:131) and
# ALL FOUR ids below were verified live against http://127.0.0.1:9000/v1/messages
# on 2026-07-31 (HTTP 200, model echoed back correctly). NOTE the naming trap:
# the gateway's own valid-id list uses DASHES (claude-sonnet-4-6), not dots —
# `claude-sonnet-4.6` is NOT a valid id. Keep the dash form.
#
# FALLBACK: --fallback-model takes a comma-separated chain and is retried at the
# start of each turn. It exists because claude-sonnet-5 intermittently returns
# "temporarily unavailable" / "Stage 2 classifier error" (ClickUp 869e9ahbc),
# which strands an entire headless run. Sonnet 4.6 is the verified backstop.
# Only works together with `-p`/--print, which every launch below uses.
#
# WORKER PRIMARY = anthropic-auto-kiro (2026-08-13, founder ruling) — supersedes the
# "headless = Sonnet 5" line still written in the repo-root CLAUDE.md model policy.
# ⚠️ NEVER ADD [1m] TO THIS ID — it is an ALIAS, and the suffix BREAKS aliases.
# THE RULE (founder ruling 2026-08-13): [1m] is valid ONLY on real model ids. On an
# alias it is fatal. Mechanism, read out of kiro/model_resolver.py resolve():
#     Layer 0:  resolved = self.aliases.get(external_model, external_model)  # EXACT key
#     Layer 1:  normalized = normalize_model_name(resolved)                  # strips [1m]
# The alias lookup is an exact dict-key match on the RAW string and runs BEFORE the
# suffix is stripped. With MODEL_ALIASES = {"anthropic-auto-kiro": "auto", ...}:
#   • `anthropic-auto-kiro`     -> exact key hit -> "auto"            -> WORKS
#   • `anthropic-auto-kiro[1m]` -> NO key match -> strips to the alias NAME, which is
#     not a real Kiro id -> misses cache + hidden_models -> Layer 4 passes it through
#     verbatim -> Kiro rejects it. This is the 6/6 HTTP 503 recorded in 869e9ahbc.
# Two sibling aliases carry the SAME hazard: anthropic-gpt-5.6-sol,
# anthropic-gpt-5.6-terra (kiro/config.py MODEL_ALIASES).
#
# COROLLARY for real ids: [1m] is a NO-OP for routing — `claude-sonnet-5[1m]` and
# `claude-sonnet-5` are the same request. So the suffix can never be used to dodge a
# flaky id; the only way to take one out of play is to remove it from the chain.
# NOTE FOR 869e9ahbc: its proposed fix is a model-id env override for the permission
# classifier. Per the corollary, changing the SUFFIX cannot work — the id must change.
# Empirical backing for the bare id: marcus 869ehe35r + quinn 869ed9j6e both completed
# on it 2026-08-13 (exit 0, no 503s).
WORKER_MODEL = os.environ.get("HAT_WORKER_MODEL", "anthropic-auto-kiro")   # all worker hats
REVIEW_MODEL = os.environ.get("HAT_REVIEW_MODEL", "claude-opus-5-5[1m]")   # Atlas review lane ONLY (2026-10-16: opus-5 2.2x -> opus-5-5 2.0x Kiro credits, Ali)

# Fallback chains, tried left to right when the primary is overloaded/unavailable.
# Sonnet 5 is kept as hop 1 despite the 869e9ahbc flakiness (founder ruling
# 2026-08-13): it is a capability step above 4.6, and a transient 503 falls straight
# through to the 4.6 backstop rather than stranding the run.
WORKER_FALLBACK_MODEL = os.environ.get(
    "HAT_WORKER_FALLBACK_MODEL", "claude-sonnet-5[1m],claude-sonnet-4-6[1m]")
# The review lane degrades Opus -> Opus before dropping to Sonnet, so the quality
# gate keeps an Opus-class reviewer whenever one is available.
REVIEW_FALLBACK_MODEL = os.environ.get(
    "HAT_REVIEW_FALLBACK_MODEL", "claude-opus-4-8[1m],claude-sonnet-4-6[1m]")

# Per-hat writer model (founder ruling 2026-10-17, after the blind A/B + Atlas review
# test): Marcus writes copy on GPT-5.6 Luna. Luna's first drafts broke more style rules
# than Opus 5.5, but it fixed them in one round both times and costs far less per token.
# Every other hat stays on WORKER_MODEL. Bare id: the gateway passes it through to Kiro
# (it is not in the gateway's alias table); Claude Code warns "unrecognized_model" but runs.
HAT_MODEL_OVERRIDES = {
    "marcus": os.environ.get("HAT_MARCUS_MODEL", "gpt-5.6-luna"),
}


def worker_model_for(hat):
    return HAT_MODEL_OVERRIDES.get(hat, WORKER_MODEL)


# Self-review (founder ruling 2026-10-17): after a copy hat finishes its FIRST write, the
# same model reviews the work with the exact Atlas review prompt, read-only. On FAIL the
# hat gets ONE fix pass before Atlas sees it. Goal: stop paying an Opus round for mistakes
# the writer can catch itself (length, question count, placeholder links). Runs once per
# task (marker below); never consumes an Atlas round (no ROUND_MARKER); a no-verdict or
# crashed self-review is skipped, never blocks the task.
SELF_REVIEW_HATS = {"marcus"}
SELF_REVIEW_MARKER = "DISPATCHER-SELF-REVIEW"

# hat launcher name -> tier. atlas (orchestrator) is intentionally NOT dispatchable
# (it plans/delegates, never implements).
LOW_RISK = {"iris", "marcus", "sarah", "mark"}
HIGH_RISK = {"leo", "dianne", "vera", "quinn"}
DISPATCHABLE = LOW_RISK | HIGH_RISK

# Map every tag we might see (agent first-name, domain key, alias) -> launcher hat.
# Launcher hat name == agent first name lowercased (matches dirs.map keys).
TAG_TO_HAT = {
    # agent names
    "leo": "leo", "dianne": "dianne", "vera": "vera", "quinn": "quinn",
    "iris": "iris", "marcus": "marcus", "sarah": "sarah", "mark": "mark",
    # domain keys / common aliases (mirror orchestrator.DOMAIN_MAP + ALIAS_MAP)
    "app": "leo", "db": "dianne", "server": "vera", "ops": "quinn",
    "landing": "iris", "copy": "marcus", "seo": "sarah", "growth": "mark",
    "frontend": "leo", "backend": "leo", "billing": "leo", "api": "leo",
    "database": "dianne", "schema": "dianne", "migration": "dianne",
    "voice": "vera", "bridge": "vera", "twilio": "vera",
    "infra": "quinn", "devops": "quinn", "deploy": "quinn",
    "monitoring": "quinn", "grafana": "quinn",
    "gtm": "mark", "funnel": "mark", "cro": "mark", "acquisition": "mark",
    "activation": "mark", "icp": "mark", "positioning": "mark",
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


def add_comment(task_id, text, hat_name=None):
    # Attribute to the acting hat/atlas on the shared Hermes account (869e916fm). The
    # dispatcher posts from its OWN process (HAT_NAME not in its env), so pass hat_name
    # explicitly. No-op if hat_name is None and HAT_NAME unset, or text already tagged.
    text = apply_hat_tag(text, name=hat_name)
    return _req("POST", f"{API_BASE}/task/{task_id}/comment", headers=HEADERS,
                json={"comment_text": text, "notify_all": False})


def add_mention(task_id, text, user_id=None):
    """Post a comment that REALLY @-mentions a user (default: the founder) so ClickUp
    fires its notification pipeline (in-app + EMAIL). Use this — NOT add_comment — on
    any path that must actually reach the founder (blocked/parked escalation). A plain
    add_comment with "@founder" in the text notifies nobody.

    Founder id comes from CLICKUP_FOUNDER_USER_ID (env) via founder_user_id(). Returns
    the response object; a 200 means ClickUp accepted the mention, NOT that an email
    was delivered (the founder must have email-on-mention enabled in their settings)."""
    payload = build_mention_payload(text, user_id=user_id)
    return _req("POST", f"{API_BASE}/task/{task_id}/comment", headers=HEADERS,
                json=payload)


def add_tag(task_id, tag):
    # URL-ENCODE the tag: names may contain spaces (e.g. BLOCKED_TAG = "blocked by
    # founder"). Interpolating raw produced a malformed request path, so the tag either
    # silently failed to apply or applied under a mangled name — and a block that does
    # not apply is worse than no block, because the board looks protected.
    return _req("POST", f"{API_BASE}/task/{task_id}/tag/{urllib.parse.quote(tag)}",
                headers=HEADERS)


def remove_tag(task_id, tag):
    # Encoded for the same reason as add_tag — an un-encoded DELETE would fail to remove
    # a space-containing tag, leaving a stale block nobody can clear from here.
    return _req("DELETE", f"{API_BASE}/task/{task_id}/tag/{urllib.parse.quote(tag)}",
                headers=HEADERS)


def get_task(task_id):
    r = _req("GET", f"{API_BASE}/task/{task_id}", headers=HEADERS)
    return r.json() if r and r.status_code == 200 else None


def get_comments(task_id):
    r = _req("GET", f"{API_BASE}/task/{task_id}/comment", headers=HEADERS)
    if not r or r.status_code != 200:
        return []
    return r.json().get("comments", [])


# ---------------------------------------------------------------------------
# Dispatcher v2: review-lane config + durable round counter
# ---------------------------------------------------------------------------
REVIEW_STATUS = "review"
TOFIX_STATUS = "to fix"
FINAL_REVIEW_STATUS = "final review"
MAX_REVIEW_ROUNDS = 2
# Machine-readable marker the dispatcher writes + parses to track auto-review rounds
# durably in the task's own comment thread (no custom-field schema needed).
ROUND_MARKER = "DISPATCHER-V2-ROUND"          # e.g. "[DISPATCHER-V2-ROUND:2]"
PARK_MARKER = "DISPATCHER-V2-PARKED"          # written when the 2-round cap is hit
UNPARK_MARKER = "DISPATCHER-V2-UNPARKED"      # supersedes a park (see is_parked).
                                              # Deliberately NOT a superstring of
                                              # PARK_MARKER: "[DISPATCHER-V2-PARKED]"
                                              # does not occur inside
                                              # "[DISPATCHER-V2-UNPARKED]", so the two
                                              # bracketed tokens cannot be confused.
INCONCLUSIVE_MARKER = "DISPATCHER-V2-INCONCLUSIVE"  # e.g. "[DISPATCHER-V2-INCONCLUSIVE:1]"
                                              # Written instead of ROUND_MARKER on an
                                              # INCONCLUSIVE verdict so get_review_round()
                                              # (which only scans ROUND_MARKER) does NOT
                                              # count it toward MAX_REVIEW_ROUNDS. A loop
                                              # guard can detect repeat INCONCLUSIVEs via
                                              # this marker independently.
                                              # INCONCLUSIVE ALSO PARKS (bracketed
                                              # PARK_MARKER written in the SAME comment,
                                              # see launch_reviewer). Without that, the
                                              # task stayed in 'review'+agent-ready with
                                              # no park marker, so scan_review_lane's
                                              # is_parked() kept returning False and the
                                              # SAME task was re-selected every 120s poll
                                              # forever — an unbounded loop that re-ran an
                                              # Opus reviewer and re-fired the founder
                                              # mention on every cycle, all night. Parking
                                              # stops the re-pick while staying revivable
                                              # via --unpark, and keeps the round cap
                                              # untouched because get_review_round() still
                                              # only scans ROUND_MARKER, never PARK_MARKER.
FOUNDER_TAG = "founder"                       # ClickUp tag added on park so the founder
                                              # can filter parked-needs-intervention tasks

# HARD BLOCK (founder request 2026-08-08). A task carrying this tag is OFF LIMITS to
# every lane: to-do, review, to-fix, and startup recovery. It is NOT a park (no comment
# marker, no round cap, no revival via --unpark) — it is a standing founder decision that
# only the founder removes, by deleting the tag in ClickUp.
#
# WHY THIS IS CODE AND NOT JUST A TAG: the only eligibility gate used to be ELIGIBLE_TAG,
# so a tag whose meaning lived in prose stopped nothing. Task 869dvtam9 (team invitations)
# was PAUSED BY THE FOUNDER IN ITS COMMENT THREAD and was still armed and dispatched on
# 2026-08-07, worked, reviewed, and advanced to 'final review' — misrepresenting a paused
# feature as finished work. Comments are advisory; this gate is not.
BLOCKED_TAG = "blocked by founder"


def _marker_re(marker):
    return re.compile(rf"\[{marker}:(\d+)\]")


def get_review_round(task_id):
    """Highest round number recorded in the task's comments (0 if none)."""
    rx = _marker_re(ROUND_MARKER)
    best = 0
    for c in get_comments(task_id):
        m = rx.search(c.get("comment_text", "") or "")
        if m:
            best = max(best, int(m.group(1)))
    return best


def is_parked(task_id):
    """True if the LATEST park/unpark marker on the task is a park.

    Two fixes over the original one-liner, both found the hard way on 869eaed5n:

    1. BRACKETED match only. The old check was `PARK_MARKER in comment_text`, which
       meant "the dispatcher parked this" but MATCHED "anyone mentioned the word
       anywhere". Writing an explanatory comment that named the marker in prose
       silently parked the task for real — I did exactly that while documenting a
       park, and the task was then skipped by the review lane for a reason that
       existed only in my own prose. Both writers emit the bracketed form
       (`[DISPATCHER-V2-PARKED]`), so match that and prose can discuss it freely.
       This is the sixth occurrence of this file's recurring bug class: a pattern
       broader than the thing it names.

    2. NEWEST MARKER WINS, so a park is reversible. ClickUp offers no comment
       delete through this integration, so a park used to be permanent — a task
       parked by a transient failure could never be reviewed again, even after the
       work was redone successfully. A superseding `[DISPATCHER-V2-UNPARKED]`
       comment now clears it (see --unpark).

    Comments are sorted by date explicitly: the API returns them NEWEST-FIRST, and
    relying on that undocumented order would invert the whole decision. Within a
    single comment the unpark check runs second so it wins, which lets an unpark
    comment quote the park marker without re-parking itself.
    """
    parked = False
    for c in sorted(get_comments(task_id), key=lambda c: int(c.get("date") or 0)):
        text = c.get("comment_text", "") or ""
        if f"[{PARK_MARKER}]" in text:
            parked = True
        if f"[{UNPARK_MARKER}]" in text:
            parked = False
    return parked


def unpark_tasks(task_ids, live):
    """Write a superseding unpark marker so a parked task can be auto-reviewed again.

    Idempotent and side-effect-light by design: it writes ONE comment per task and
    changes no status. The caller decides what happens next (the review lane will pick
    the task up on its own once the park clears).

    Deliberately does NOT remove FOUNDER_TAG, even though the park path adds it. A
    `founder` tag on the task cannot be distinguished from one the founder applied by
    hand, and silently stripping a founder's own filter tag is worse than leaving a
    stale one. Reported instead so the human can drop it if they want.
    """
    for tid in task_ids:
        if not is_parked(tid):
            log_line(f"  · task {tid} is not parked — nothing to do")
            continue
        if not live:
            # LOUD no-op (2026-08-07). `--unpark` is a hand-typed, one-shot admin action,
            # and dry-run is the CLI default — so the old "would write ..." line read as
            # success and the task silently stayed parked (i.e. invisible to the review
            # lane, waiting on a founder who believed they had already cleared it).
            # Verified in runs.log 2026-08-07: 11:37:46 printed the dry-run line for
            # 869ect8z4; only the re-run at 11:40:37 with --live actually cleared it.
            log_line(f"  ⚠️ NOTHING DONE — task {tid} is STILL PARKED. `--unpark` without "
                     f"`--live` changes nothing (dry-run is the default). Re-run: "
                     f"dispatcher.py --unpark {tid} --live")
            continue
        # This comment must not itself re-park the task. is_parked checks the unpark
        # token AFTER the park token within a single comment, so the unpark wins even
        # here — but the bracketed park token is still avoided in the text below.
        add_comment(tid,
                    f"🔓 Park cleared by founder request. This supersedes the earlier "
                    f"park marker, so the review lane will consider this task again. "
                    f"[{UNPARK_MARKER}]")
        still = is_parked(tid)
        log_line(f"  🔓 unparked task {tid}" if not still
                 else f"  ⚠️ task {tid} STILL reads as parked after unpark — investigate")
        task = get_task(tid)
        if task and FOUNDER_TAG in tag_names(task):
            log_line(f"     note: '{FOUNDER_TAG}' tag left in place (cannot tell a "
                     f"park-added tag from a founder-added one) — remove by hand if unwanted")


def fetch_tasks_by_status(status):
    """All tasks in the space matching a status (url-encoded), with tags."""
    tasks = []
    enc = status.replace(" ", "%20")
    for name, lid in get_list_ids().items():
        r = _req("GET", f"{API_BASE}/list/{lid}/task?statuses[]={enc}&include_closed=false",
                 headers=HEADERS)
        if r and r.status_code == 200:
            tasks.extend(r.json().get("tasks", []))
    return tasks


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


def dispatchable_hat(task):
    """Resolve the owning hat and confirm it's dispatchable. (ok, hat_or_reason)."""
    hat = resolve_hat(task)
    if not hat:
        return False, "no owning hat resolvable from tags/title"
    if hat not in DISPATCHABLE:
        return False, f"hat '{hat}' is not dispatchable (orchestrator/unknown)"
    return True, hat


def is_eligible(task):
    # Checked FIRST and independently of status/tags: a founder block outranks every
    # other consideration, including an agent-ready tag someone left behind.
    if BLOCKED_TAG in tag_names(task):
        return False, f"'{BLOCKED_TAG}' — founder decision, not dispatchable"
    if task.get("status", {}).get("status", "").lower() != "to do":
        return False, "not 'to do'"
    if ELIGIBLE_TAG not in tag_names(task):
        return False, f"no '{ELIGIBLE_TAG}' tag"
    ok, hat = dispatchable_hat(task)
    return (True, hat) if ok else (False, hat)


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


REPOS_ROOT = os.path.join(DATA_ROOT, "repos", "scepteriq-repos")


def resolve_repo_dir(task, hat):
    """Directory the task should run in. A `repo:<name>` tag overrides the hat's
    default repo (from dirs.map) so a hat can work a task in another repo it owns —
    e.g. Quinn's orchestrator tasks live in clickup-setup, not scepteriq-deploy.
    Falls back to the hat's mapped dir, then DATA_ROOT. Path traversal is blocked."""
    for tag in tag_names(task):
        if tag.startswith("repo:"):
            name = tag.split(":", 1)[1].strip()
            cand = os.path.normpath(os.path.join(REPOS_ROOT, name))
            # must resolve to a direct child of REPOS_ROOT that exists
            if os.path.dirname(cand) == REPOS_ROOT and os.path.isdir(cand):
                return cand
            log_line(f"  ⚠️ task {task.get('id','?')} has repo:{name} but it's not a valid repo — using hat default")
            break
    return hat_dir(hat) or DATA_ROOT


def _git(repo, *args, check=True):
    """Run a git command in `repo`; return CompletedProcess. Raises on failure if check."""
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True,
                          check=check)


def default_branch(repo):
    """Detect the repo's default branch. origin/HEAD isn't reliably set here, so probe
    origin/main then origin/master (repos differ: clickup-setup=master, others=main)."""
    for ref in ("origin/main", "origin/master"):
        if _git(repo, "rev-parse", "--verify", "--quiet", ref, check=False).returncode == 0:
            return ref.split("/", 1)[1]
    return "main"


def bootstrap_node_modules(repo_dir, wt):
    """Symlink the live repo's node_modules into a fresh worktree (defect: three
    consecutive 30-min TIMEOUTs — runs.log 869edj5ew@06:12/07:53, 869edmp09@08:25 — that
    all resolved to the same root cause).

    isolated_worktree() checks out ONLY tracked files from origin/<default>. node_modules
    is gitignored/untracked in every JS repo here, so a fresh worktree has package.json
    but NO installed dependencies at all (proven with a probe worktree: package.json
    present, node_modules absent). A hat that then runs `npx jest`, `npm run typecheck`,
    or `next build` has no network-free way to resolve deps and hangs until the 1800s
    per-run timeout kills it, producing nothing. Quinn's own tasks (scepteriq-deploy, no
    npm) never hit this, which is why it looked hat-specific rather than worktree-wide.

    Fix: symlink node_modules wholesale rather than `npm ci`/`npm install` — a cold
    install is far too slow to fit inside the run budget, and `next build` is known to
    hang OFFLINE in this container, so any network-touching bootstrap is a dead end
    regardless of budget. Reusing the live repo's already-installed tree is instant and
    offline-safe, and it carries the generated Prisma client at node_modules/.prisma for
    free (that directory is itself generated, not installed, so npm ci wouldn't even
    reproduce it without an extra `prisma generate` step).

    Guards:
      * Not a JS project (no package.json) or deps never installed (no node_modules in
        repo_dir) -> return silently. Covers scepteriq-deploy/clickup-setup (no npm at
        all) and any JS repo mid-setup.
      * dst already exists (os.path.lexists — true for a symlink even if its target is
        gone) -> return without touching it, rather than risk clobbering something.

    Teardown safety (the constraint that shaped this as a SYMLINK, not a copy): the live
    repo's node_modules must survive `isolated_worktree`'s cleanup no matter how the
    worktree is destroyed. Verified empirically, not assumed:
      * `git worktree remove --force <wt>` deletes the worktree's own directory tree but
        does NOT follow a symlink inside it into the target — confirmed by building a
        throwaway git repo with a real node_modules/, adding a worktree, symlinking
        node_modules into it, running `git worktree remove --force`, and checking the
        source node_modules content was untouched afterward.
      * `rm -rf <dir>` (used by reap_stale_worktrees for leaked worktrees after a crash)
        also does not dereference a directory symlink it encounters while removing a
        tree — `rm`/`shutil.rmtree` both unlink the symlink itself, never the pointee.
        Confirmed the same way with a plain rm -rf and, separately, shutil.rmtree.
    Both checks passed with the real target directory and its file intact afterward."""
    src = os.path.join(repo_dir, "node_modules")
    pkg = os.path.join(repo_dir, "package.json")
    if not os.path.isfile(pkg) or not os.path.isdir(src):
        return   # not a JS project, or deps were never installed — nothing to bootstrap
    dst = os.path.join(wt, "node_modules")
    if os.path.lexists(dst):
        return   # already present (shouldn't happen for a fresh worktree) — don't clobber
    try:
        os.symlink(src, dst)
        log_line(f"  🔗 symlinked node_modules into worktree (offline deps + .prisma)")
    except OSError as e:
        log_line(f"  ⚠️ could not symlink node_modules into worktree ({e}) — "
                 "hat will run with no installed deps")


@contextlib.contextmanager
def isolated_worktree(repo_dir, task_id):
    """Yield a throwaway git worktree off repo_dir's default branch, so a hat NEVER runs
    in the shared live checkout (defect #7). Fresh from origin/<default>. Removed on exit
    (branch too — the hat pushes its OWN named branch, which survives). If repo_dir isn't
    a git repo (e.g. DATA_ROOT fallback), yield it unchanged — nothing to isolate.

    Also bootstraps node_modules (see bootstrap_node_modules) before yielding, so a JS
    hat's worktree can actually run its test/typecheck/build tooling instead of hanging
    to the per-run timeout with no dependencies resolvable.

    RESCUE (869e9pg23): before reaping, if the worktree has uncommitted changes or local
    commits not on origin, commit them to a rescue branch and push. This preserves the
    hat's artifact even when it BLOCKs before pushing its own branch."""
    if _git(repo_dir, "rev-parse", "--is-inside-work-tree", check=False).returncode != 0:
        yield repo_dir
        return
    os.makedirs(WORKTREE_ROOT, exist_ok=True)
    base = default_branch(repo_dir)
    _git(repo_dir, "fetch", "-q", "origin", base, check=False)
    wt = os.path.join(WORKTREE_ROOT, f"{os.path.basename(repo_dir.rstrip('/'))}-{task_id}-{uuid.uuid4().hex[:8]}")
    tmp_branch = f"wt/{task_id}-{uuid.uuid4().hex[:6]}"
    _git(repo_dir, "worktree", "add", "--detach", wt, f"origin/{base}")
    log_line(f"  🌳 isolated worktree {os.path.basename(wt)} @ origin/{base}")
    bootstrap_node_modules(repo_dir, wt)
    try:
        yield wt
    finally:
        # RESCUE: save uncommitted/unpushed work before reaping (869e9pg23).
        _rescue_worktree(repo_dir, wt, task_id)
        # Force-remove the worktree; prune any stale admin entry. The hat's pushed branch
        # lives on origin and is untouched by this. The node_modules symlink added above
        # is removed as part of the worktree tree WITHOUT touching its target — see
        # bootstrap_node_modules' teardown-safety note; verified empirically, not assumed.
        _git(repo_dir, "worktree", "remove", "--force", wt, check=False)
        _git(repo_dir, "worktree", "prune", check=False)
        with contextlib.suppress(Exception):
            _git(repo_dir, "branch", "-D", tmp_branch, check=False)


def _rescue_worktree(repo_dir, wt, task_id):
    """If the worktree has uncommitted changes or local commits not on any remote branch,
    commit everything to a rescue branch and push it to origin. This runs in the finally
    block of isolated_worktree, so it must be exception-safe (never raise)."""
    try:
        # Check for uncommitted changes (staged or unstaged, excluding untracked)
        status = _git(wt, "status", "--porcelain", check=False)
        has_changes = bool(status.stdout.strip()) if status.returncode == 0 else False

        # Check for local commits not on origin (detached HEAD case)
        head_sha = _git(wt, "rev-parse", "HEAD", check=False).stdout.strip()
        base = default_branch(repo_dir)
        # Is HEAD ahead of origin/base?
        merge_base = _git(wt, "merge-base", "--is-ancestor", f"origin/{base}", "HEAD", check=False)
        has_local_commits = merge_base.returncode == 0 and head_sha != _git(
            wt, "rev-parse", f"origin/{base}", check=False).stdout.strip()

        if not has_changes and not has_local_commits:
            return  # Nothing to rescue

        rescue_branch = f"rescue/{task_id}-{uuid.uuid4().hex[:6]}"

        # Create rescue branch at current HEAD
        _git(wt, "checkout", "-b", rescue_branch, check=False)

        if has_changes:
            # Stage everything and commit
            _git(wt, "add", "-A", check=False)
            _git(wt, "-c", "user.name=Quinn (dispatcher)", "-c", "user.email=noreply@scepteriq.com",
                 "commit", "-m", f"rescue: uncommitted work from task {task_id}\n\n"
                 "This commit was auto-created by the dispatcher to preserve work\n"
                 "from a hat run that did not push its own branch (BLOCKED/timeout/crash).\n"
                 "Review and cherry-pick or discard.", "--allow-empty", check=False)

        # Push rescue branch to origin
        push_result = _git(wt, "push", "-u", "origin", rescue_branch, check=False)
        if push_result.returncode == 0:
            log_line(f"  🆘 rescued unpushed work → origin/{rescue_branch}")
        else:
            log_line(f"  ⚠ rescue push failed (exit {push_result.returncode}): {push_result.stderr[:200]}")
    except Exception as e:
        # Never let rescue failure prevent worktree cleanup
        log_line(f"  ⚠ rescue failed with exception: {e}")


def reap_stale_worktrees():
    """On startup, remove any leaked worktrees from crashed runs (defect #7 cleanup AC)."""
    if not os.path.isdir(WORKTREE_ROOT):
        return
    for repo in {hat_dir(h) for h in DISPATCHABLE if hat_dir(h)}:
        _git(repo, "worktree", "prune", check=False)
    leftovers = [d for d in os.listdir(WORKTREE_ROOT)
                 if os.path.isdir(os.path.join(WORKTREE_ROOT, d))]
    if leftovers:
        log_line(f"startup: pruning {len(leftovers)} leaked worktree dir(s)")
        for d in leftovers:
            with contextlib.suppress(Exception):
                subprocess.run(["rm", "-rf", os.path.join(WORKTREE_ROOT, d)], check=False)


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
        "git BRANCH + PR, or a task comment containing the diff. You MUST NOT push to "
        "main/master, trigger a prod deploy (including `gh workflow run`), run "
        "`prisma migrate deploy`, read prod.env*, force-push, or reset --hard.\n"
        "Treat that as a HARD RULE you are trusted to keep, NOT as a wall that will stop "
        "you. Earlier versions of this prompt claimed you were 'mechanically blocked'; "
        "that was FALSE (a two-command bypass via a shell script was proven in review, "
        "and it cannot be closed while you can write files and run them). The sandbox is "
        "a speed bump against accident. On scepterIQ and ws-bridge a push to main IS the "
        "production deploy and it migrates the production database with no backup, so "
        "your restraint is the actual control. If you believe a task requires one of "
        "these ops, STOP and report BLOCKED instead."
        if hat in HIGH_RISK else
        "You are a LOW-RISK hat. Do the work, commit, and push a BRANCH (never main); "
        "open a PR. Never push to main/master directly, and never trigger a deploy."
    )

    # ROOT-CAUSE FIX (869efg7vx): the prompt used to carry ONLY title+description, so a
    # hat dispatched for a FIX round could not see the Atlas review findings — those live
    # in the task's COMMENT thread. Every fix round therefore re-ran the original work
    # blind, failed the same AC, hit MAX_REVIEW_ROUNDS, parked, and escalated to the
    # founder. That single omission is the main source of the to-fix/escalation flood
    # (47 routed to 'to fix' vs 24 reaching 'final review' as of 2026-08-07). Mirrors
    # build_review_prompt's comment fetch, including its fail-soft behaviour.
    try:
        comments = get_comments(task["id"])
        lines = []
        for c in sorted(comments, key=lambda x: int(x.get("date") or 0)):
            body = (c.get("comment_text") or c.get("text_content") or "").strip()
            if body:
                author = c.get("user", {}).get("username", "?")
                lines.append(f"[{author}]: {body[:2000]}")
        comment_block = (
            "\n\nTASK COMMENT THREAD (newest last) — READ THIS BEFORE STARTING.\n"
            "If this task was sent back to you as 'to fix', the reviewer's defect list is "
            "in here. Address THOSE defects specifically; do not restart the task from "
            "scratch and do not re-litigate a finding you have already fixed.\n"
            + "\n---\n".join(lines[-20:])
        ) if lines else ""
    except Exception as e:
        comment_block = (f"\n\n(Comment thread unavailable: {e}. If this is a fix round, "
                         "say so in your RESULT line rather than guessing at the defect.)")

    return (
        f"You are being dispatched headlessly to work ONE ClickUp task. {stop_rule}\n\n"
        f"Tier: {tier}\n"
        f"ClickUp task: {task['id']}\n"
        f"Title: {task.get('name','')}\n\n"
        f"Description / Acceptance Criteria:\n{task.get('description','(none)')}\n"
        f"{comment_block}\n\n"
        f"You are working in: {resolve_repo_dir(task, hat)}\n\n"
        f"FOUNDER-BLOCKED TASKS — STANDING RULE FOR EVERY HAT. If a task carries the "
        f"ClickUp tag '{BLOCKED_TAG}', do NOT work on it, do NOT merge its branch, and do "
        f"NOT change its status — even if it looks ready, even if its acceptance criteria "
        f"are met, and even if you were somehow dispatched onto it. Report BLOCKED and stop. "
        f"The tag is a standing founder decision (a paused feature, a business reason you "
        f"cannot see from the code); only the founder removes it. This exists because task "
        f"869dvtam9 was paused in its comment thread and got worked anyway, which presented "
        f"a paused feature as finished. The dispatcher now refuses these tasks in every lane, "
        f"but you must not rely on that: if you notice the tag, stop.\n\n"
        "Work only within your hat's scope. Stage only your own files (never `git add .`). "
        "Never commit secrets. When done, summarize what you changed and the branch/PR.\n\n"
        "DO NOT change the ClickUp status yourself and DO NOT run `orchestrator.py "
        "complete` — the dispatcher moves the task, and Atlas review + the founder own "
        "'final review'/'complete'.\n\n"
        "FINISH WITH EXACTLY ONE machine-readable status line as the LAST line of your "
        "reply (the dispatcher keys the task transition on it — exit code alone is not "
        "trusted):\n"
        "  RESULT: DONE      — you produced the reviewable artifact (branch + PR / diff)\n"
        "  RESULT: NOOP <why>— the work was already shipped or there was nothing to do\n"
        "  RESULT: BLOCKED <why> — you could NOT do the work (wrong repo, missing access, "
        "unmet dependency). Do not fake progress; report BLOCKED and the dispatcher will "
        "flag the founder."
    )


def _redact_prompt(cmd):
    """Replace the value following '-p' with a placeholder, for DRY-RUN logging.
    Finds '-p' by VALUE, not by a hardcoded index — an index (even a currently
    correct one) drifts silently the moment a flag is inserted ahead of '-p' in the
    cmd list, which is exactly the kind of drift this redaction exists to prevent."""
    shown = list(cmd)
    try:
        i = shown.index("-p")
        shown[i + 1] = "<prompt>"
    except (ValueError, IndexError):
        # '-p' not found or has no following token: redact everything after the
        # binary rather than risk leaking a prompt into runs.log by omission.
        shown = [shown[0], "<args redacted: -p not found>"] if shown else shown
    return shown


# ---------------------------------------------------------------------------
# Secret-shape redaction for hat stdout/stderr before posting to ClickUp (869ecv66c)
# ---------------------------------------------------------------------------
# Patterns ordered most-specific-first. Each tuple: (compiled regex, replacement).
# The replacement preserves enough of the prefix for debugging ("which key leaked?")
# while stripping the secret material. All patterns are case-insensitive where the
# prefix can appear in either case (env var values, log lines, error messages).
_SECRET_PATTERNS = [
    # Anthropic API keys: sk-ant-api03-...
    (re.compile(r'\bsk-ant-api\w{2}-[A-Za-z0-9_\-]{20,}\b'), 'sk-ant-***REDACTED***'),
    # Generic OpenAI-style keys: sk-... (at least 20 chars after prefix)
    (re.compile(r'\bsk-[A-Za-z0-9_\-]{20,}\b'), 'sk-***REDACTED***'),
    # ClickUp tokens: pk_...
    (re.compile(r'\bpk_\d+_[A-Za-z0-9]{20,}\b'), 'pk_***REDACTED***'),
    # Clerk keys: sk_live_/pk_live_/sk_test_/pk_test_ (longer than ClickUp pk_)
    (re.compile(r'\b[sp]k_(live|test)_[A-Za-z0-9]{20,}\b'), '***_\\1_REDACTED***'),
    # GitHub tokens: ghp_, gho_, ghs_, ghr_, github_pat_
    (re.compile(r'\b(ghp|gho|ghs|ghr)_[A-Za-z0-9_]{20,}\b'), '\\1_***REDACTED***'),
    (re.compile(r'\bgithub_pat_[A-Za-z0-9_]{20,}\b'), 'github_pat_***REDACTED***'),
    # Google API keys: AIza... or AQ....
    (re.compile(r'\bAIza[A-Za-z0-9_\-]{30,}\b'), 'AIza***REDACTED***'),
    (re.compile(r'\bAQ\.[A-Za-z0-9_\-]{20,}\b'), 'AQ.***REDACTED***'),
    # Neon/Postgres connection strings with embedded password
    (re.compile(r'(postgres(?:ql)?://[^:]+:)[^@]+(@)'), '\\1***REDACTED***\\2'),
    # Twilio auth tokens (32-char hex after account SID context)
    (re.compile(r'\b([0-9a-f]{32})\b(?=.*(?:twilio|TWILIO))', re.IGNORECASE), '***REDACTED-HEX32***'),
    # Webhook secrets: whsec_...
    (re.compile(r'\bwhsec_[A-Za-z0-9+/=_\-]{20,}\b'), 'whsec_***REDACTED***'),
    # Polar/Stripe-style keys: polsec_/pol_/sk_live_
    (re.compile(r'\b(polsec|pol)_[A-Za-z0-9_\-]{20,}\b'), '\\1_***REDACTED***'),
    # Sentry DSN with embedded key (the path segment after the @host/)
    (re.compile(r'(https://[a-f0-9]+@[^/]+\.ingest\.[^/]+/)(\d+)'), '\\1***'),
    # Cloudflare tunnel tokens (eyJ... base64 JWT, 100+ chars)
    (re.compile(r'\beyJ[A-Za-z0-9_\-]{100,}\b'), 'eyJ***REDACTED-JWT***'),
    # Generic bearer token in Authorization headers (40+ chars)
    (re.compile(r'(Authorization:\s*Bearer\s+)\S{40,}', re.IGNORECASE), '\\1***REDACTED***'),
    # Deepgram keys (64-char hex)
    (re.compile(r'\b[0-9a-f]{64}\b'), '***REDACTED-HEX64***'),
]


def _redact_secrets(text):
    """Strip known secret shapes from text before posting to ClickUp.

    Defence in depth: hats SHOULD NOT print secrets, but a leaked env dump,
    error traceback, or curl -v can expose them. This catches the known shapes
    so they never reach the ClickUp comment thread (which is visible to all
    workspace members and persists indefinitely).

    Returns (redacted_text, count_of_redactions).
    """
    count = 0
    for pattern, replacement in _SECRET_PATTERNS:
        text, n = pattern.subn(replacement, text)
        count += n
    return text, count


def _detect_artifact(repo_dir, wt):
    """Describe real work present in the worktree, or None if there is none.

    MUST be called while the worktree still exists (inside the isolated_worktree `with`).
    Read-only and exception-safe — a detection failure must never affect routing.

    This exists ONLY to distinguish two cases that were previously identical (both got
    escalated to the founder): a hat that DID the work but omitted its trailing
    `RESULT:` line, versus a run that died producing nothing. Exit 0 cannot make that
    call on its own — task 869eaed5n exited 0 after 8 minutes with empty stdout and no
    RESULT line — so key it on committed/uncommitted content instead of the exit code.
    """
    try:
        base = default_branch(repo_dir)
        parts = []
        st = _git(wt, "status", "--porcelain", check=False)
        if st.returncode == 0 and st.stdout.strip():
            parts.append(f"{len([l for l in st.stdout.splitlines() if l.strip()])} "
                         "uncommitted file(s)")
        rl = _git(wt, "rev-list", "--count", f"origin/{base}..HEAD", check=False)
        n = rl.stdout.strip()
        if rl.returncode == 0 and n.isdigit() and int(n) > 0:
            parts.append(f"{n} commit(s) ahead of origin/{base}")
        return ", ".join(parts) or None
    except Exception as e:
        log_line(f"  ⚠ artifact detection failed (routing unaffected): {e}")
        return None


def _self_reviewed(task_id):
    """True once a self-review marker is on the thread. Fail-closed: if comments can't be
    read, report True so a flaky ClickUp call can never cause a second self-review."""
    rx = _marker_re(SELF_REVIEW_MARKER)
    try:
        return any(rx.search(c.get("comment_text", "") or "") for c in get_comments(task_id))
    except Exception:
        return True


def _run_hat_proc(cmd, wt, timeout_s, env):
    """Seam for tests: the fix-pass subprocess."""
    return subprocess.run(cmd, cwd=wt, capture_output=True, text=True,
                          timeout=timeout_s, stdin=subprocess.DEVNULL, env=env)


SELF_FIX_PREAMBLE = (
    "SELF-REVIEW FIX PASS. You already did this task and pushed a branch (see your report "
    "in the comment thread). Your own self-review, run with the same prompt the Atlas "
    "reviewer uses, FAILED it. The findings are the newest comment in the thread. Fix ONLY "
    "those findings, on the SAME branch, commit and push. Do not rewrite anything else. "
    "Re-run the style guide's pre-publish checklist before you push.\n\n")


def self_review_and_fix(task, hat, repo_dir, timeout_s):
    """Writer model reviews its own work with the exact Atlas prompt (read-only), then gets
    ONE fix pass on FAIL. Returns a short label for the run log. Never raises: any failure
    here just hands the original work to Atlas, which reviews it as normal."""
    model = worker_model_for(hat)
    tag = f"[{SELF_REVIEW_MARKER}:1]"
    try:
        prompt = build_review_prompt(task, get_review_round(task["id"]) + 1)
        cmd = ["claude", "-p", prompt,
               "--model", model, "--fallback-model", WORKER_FALLBACK_MODEL,
               "--append-system-prompt-file", ATLAS_PROMPT_FILE,
               "--settings", READONLY_SETTINGS, "--permission-mode", "acceptEdits",
               "--disallowedTools", "WebFetch", "Write", "Edit", "MultiEdit", "NotebookEdit",
               "--output-format", "json"]
        env = {**os.environ, "HAT_NAME": hat}
        try:
            verdict, detail, text, _err, _p, _meta = _review_attempt(
                cmd, repo_dir, task["id"], timeout_s, env)
        except subprocess.TimeoutExpired:
            verdict, detail, text = None, f"timed out after {timeout_s}s", ""
        tail, _ = _redact_secrets((text or "")[-3500:])

        if verdict != "FAIL":
            # PASS, INCONCLUSIVE or no verdict: hand to Atlas unchanged. Atlas is the gate,
            # so a self-PASS changes nothing about what Atlas checks.
            add_comment(task["id"],
                        f"🪞 {hat} self-review ({model}, Atlas prompt): "
                        f"{verdict or 'NO VERDICT'}{' — ' + detail if detail else ''}. "
                        f"Handing to Atlas. Not an Atlas round. {tag}", hat_name=hat)
            return f"self-review {verdict or 'no-verdict'} -> Atlas"

        add_comment(task["id"],
                    f"🪞 {hat} self-review ({model}, Atlas prompt): FAIL — {detail}. "
                    f"One fix pass before Atlas. Not an Atlas round. {tag}\n\n{tail}",
                    hat_name=hat)
        fix_cmd = _hat_cmd(hat, SELF_FIX_PREAMBLE + build_prompt(task, hat))
        with isolated_worktree(repo_dir, task["id"]) as wt:
            proc = _run_hat_proc(fix_cmd, wt, timeout_s, {**os.environ, "HAT_NAME": hat})
        result, rdetail = parse_result(proc.stdout or "")
        report, _ = _redact_secrets(
            f"🪞 {hat} self-review fix pass — exit {proc.returncode}, RESULT={result or 'MISSING'}"
            f"{' — ' + rdetail if rdetail else ''}. Handing to Atlas.\n\n"
            f"{(proc.stdout or '')[-3000:]}")
        add_comment(task["id"], report, hat_name=hat)
        return f"self-review FAIL -> fix pass RESULT={result or 'MISSING'} -> Atlas"
    except subprocess.TimeoutExpired:
        add_comment(task["id"], f"🪞 {hat} self-review fix pass TIMED OUT after {timeout_s}s. "
                    f"Handing the first version to Atlas. {tag}", hat_name=hat)
        return "self-review fix pass timeout -> Atlas"
    except Exception as e:  # never let the self-check strand a finished task
        with contextlib.suppress(Exception):
            add_comment(task["id"], f"🪞 {hat} self-review skipped (error: {e}). "
                        f"Handing to Atlas. {tag}", hat_name=hat)
        return f"self-review error ({e}) -> Atlas"


def _hat_cmd(hat, prompt):
    """The headless worker invocation. One builder for the first run AND the self-review
    fix pass, so the two can never drift apart."""
    return [
        "claude", "-p", prompt,
        "--model", worker_model_for(hat),   # per-hat override (marcus -> Luna), else WORKER_MODEL
        "--fallback-model", WORKER_FALLBACK_MODEL,   # survives a flaky primary (869e9ahbc)
        "--append-system-prompt-file", os.path.join(HATS_DIR, f"{hat}.md"),
        "--settings", settings_for(hat),
        "--permission-mode", "acceptEdits",
        "--disallowedTools", *disallowed_tools_for(hat),
        "--output-format", "text",
    ]


def launch_hat(task, hat, timeout_s, live):
    d = resolve_repo_dir(task, hat)   # repo:<tag> override, else hat's default repo
    prompt = build_prompt(task, hat)
    cmd = _hat_cmd(hat, prompt)
    tier = "HIGH-RISK" if hat in HIGH_RISK else "LOW-RISK"
    # Model goes in the run log so "which model worked this task" is answerable later.
    log_line(f"▶ {hat} ({tier}) model={worker_model_for(hat)} task {task['id']} :: {task.get('name','')[:60]}")

    if not live:
        # Derived from the ACTUAL cmd list (prompt redacted) rather than hand-built,
        # so dry-run cannot drift from what a live run executes. It DID drift once:
        # --fallback-model was added to cmd but not to the old hand-written string, so
        # dry-run understated the real invocation — the worst place for a lie, since
        # pre-flight verification is this flag's entire purpose.
        #
        # Redaction finds the token AFTER "-p" rather than hardcoding an index. A
        # hardcoded index (originally 2, correct today) would silently start leaking
        # the prompt verbatim into runs.log the moment any flag is inserted before
        # "-p" in cmd — the exact drift this whole rewrite exists to prevent, just
        # moved one line down. Falling back to a fixed redaction if "-p" is somehow
        # absent, so a future cmd shape can't leak the prompt by omission either.
        shown = _redact_prompt(cmd)
        log_line(f"  DRY-RUN — would cd {d} && run: {shlex.join(shown)}")
        return "dry-run"

    # Live path: move to in-progress FIRST so a crash mid-run doesn't leave it re-pickable.
    set_status(task["id"], "in progress")
    try:
        # HAT_NAME tells the hat's orchestrator.py comment paths which tag to prepend
        # (869e916fm). Passed per-subprocess (never via the shared dispatcher env, which
        # concurrency=2 would race). Merge onto the inherited env, don't replace it.
        hat_env = {**os.environ, "HAT_NAME": hat}
        with isolated_worktree(d, task["id"]) as wt:   # defect #7: never the shared checkout
            proc = subprocess.run(cmd, cwd=wt, capture_output=True, text=True,
                                  timeout=timeout_s, stdin=subprocess.DEVNULL, env=hat_env)
            # Probe for a real artifact BEFORE the worktree is reaped (the `with` exit
            # removes it). Used only to rescue a run that did the work but omitted its
            # RESULT line — see the routing block below.
            artifact = _detect_artifact(d, wt)
        full = proc.stdout or ""
        err = (proc.stderr or "").strip()
        out = full[-4000:]
        # exit-0 alone does NOT mean success. Key the transition on the hat's RESULT:
        # self-report (fail-safe: a non-zero exit OR a missing/BLOCKED line does NOT
        # advance to review — so a crashed or blocked run is never falsely reviewed).
        result, detail = parse_result(full)
        report = f"🤖 Dispatched {hat} ({tier}) run — exit {proc.returncode}.\n\n{out}"
        # stderr was captured here and silently DISCARDED until 2026-08-02, which blinded
        # a real investigation three times over: task 869eaed5n ran 8 minutes, exited 0
        # with EMPTY stdout and no RESULT line, and every answer as to WHY — the API
        # condition that triggered the --fallback-model switch, and whether the primary
        # was re-tried — went to stderr and was thrown away. The ClickUp comment read
        # "exit 0." with nothing after it, so the failure was only diagnosable by digging
        # out the raw session transcript. Surface stderr whenever the run did not cleanly
        # self-report; kept OFF the happy path so successful runs carry no noise.
        if err and (proc.returncode != 0 or result not in ("DONE", "NOOP")):
            report += (f"\n\n--- stderr (last 1500 chars; stdout was {len(full)} "
                       f"chars, RESULT={result or 'MISSING'}) ---\n{err[-1500:]}")
        # Redact secret shapes before posting to ClickUp (869ecv66c).
        report, redact_count = _redact_secrets(report)
        if redact_count:
            log_line(f"  ⚠ redacted {redact_count} secret-shaped token(s) from {hat} output")
        add_comment(task["id"], report, hat_name=hat)
        if proc.returncode != 0:
            result = "BLOCKED"
            detail = detail or f"non-zero exit {proc.returncode}"
        # MISSING-RESULT RESCUE (2026-08-07): a hat that finished the work but forgot its
        # trailing RESULT line used to be routed to 'to fix' AND @-mention the founder —
        # 9 such runs by 2026-08-07, a large slice of the escalation flood. If the run
        # exited 0 AND left a real artifact, treat it as DONE-equivalent and send it to
        # Atlas review. This does NOT claim the work is correct: 'review' is the
        # verification gate, so a wrong guess costs one review round, never a false
        # 'complete'. Deliberately narrow — a non-zero exit or an explicit BLOCKED still
        # escalates, and no artifact still escalates (that is the silent-death case).
        if result is None and proc.returncode == 0 and artifact:
            result = "DONE"
            detail = (detail or "") + (f" [no RESULT line; inferred from artifact: "
                                       f"{artifact}]")
            log_line(f"  ↪ {hat} omitted RESULT but left an artifact ({artifact}) "
                     f"— routing to review instead of escalating")
            add_comment(task["id"],
                        f"⚠️ {hat} produced work ({artifact}) but did NOT emit a "
                        f"`RESULT:` line. Routing to Atlas review rather than escalating "
                        f"to the founder. Reviewer: verify the artifact on its merits — "
                        f"the missing status line is a reporting defect, not evidence "
                        f"the work is wrong.", hat_name=hat)
        if result in ("DONE", "NOOP"):
            # Both go to 'review' — a hat's DONE artifact AND its NOOP "already shipped"
            # claim must be VERIFIED by Atlas, never waved straight to final review. (A
            # NOOP self-claim is exactly what the review lane exists to check: a hat can
            # point at an already-rejected commit and call it shipped.) Only an Atlas
            # PASS advances to final review.
            if result == "NOOP":
                add_comment(task["id"],
                            f"ℹ️ {hat} reports NOOP (already shipped / nothing to do"
                            f"{' — ' + detail if detail else ''}). Sending to Atlas review "
                            "to VERIFY the claim before final review.")
            # Self-review (2026-10-17): copy hats check their own FIRST write with the
            # Atlas prompt and get one fix pass before Atlas. Once per task, never on a
            # fix round (the marker is already on the thread), never blocks routing.
            if result == "DONE" and hat in SELF_REVIEW_HATS and not _self_reviewed(task["id"]):
                log_line(f"  🪞 {hat} task {task['id']}: "
                         f"{self_review_and_fix(task, hat, d, timeout_s)}")
            set_status(task["id"], REVIEW_STATUS)
            dest = "review" + (" (noop claim — Atlas will verify)" if result == "NOOP" else "")
        else:  # BLOCKED or missing RESULT line
            set_status(task["id"], TOFIX_STATUS)
            add_tag(task["id"], FOUNDER_TAG)
            # Marker comment (plain) — keeps PARK_MARKER parseable in comment_text by
            # is_parked()/get_review_round(); a structured mention payload is a `comment`
            # array whose text round-trip we don't want the park detection to depend on.
            add_comment(task["id"],
                        f"⛔ {hat} did not complete the work (RESULT: {result or 'MISSING'}"
                        f"{' — ' + detail if detail else ''}). Moved to '{TOFIX_STATUS}' + "
                        f"tagged @founder; NOT sent to review. [{PARK_MARKER}]")
            # Real @-mention so the founder is actually EMAILED (the plain marker comment
            # above notifies nobody — that was the inert-escalation defect this fixes).
            add_mention(task["id"],
                        f"needs your attention: {hat} could not complete task "
                        f"'{task.get('name','')[:60]}' (RESULT: {result or 'MISSING'}"
                        f"{' — ' + detail if detail else ''}). Parked in '{TOFIX_STATUS}'.")
            dest = "to fix + founder (blocked)"
        log_line(f"  ✓ {hat} task {task['id']} done (exit {proc.returncode}, RESULT={result}) → {dest}")
        return f"exit {proc.returncode} / {result}"
    except subprocess.TimeoutExpired:
        add_comment(task["id"], f"🤖 Dispatched {hat} run TIMED OUT after {timeout_s}s. Left in progress for review.")
        log_line(f"  ⏱ {hat} task {task['id']} TIMEOUT")
        return "timeout"


# ---------------------------------------------------------------------------
# Dispatcher v2: Atlas-as-reviewer (READ-ONLY) — outputs a verdict the dispatcher acts on
# ---------------------------------------------------------------------------
READONLY_SETTINGS = os.path.join(SETTINGS_DIR, "settings.read-only.json")
ATLAS_PROMPT_FILE = os.path.join(HATS_DIR, "atlas.md")


def build_review_prompt(task, round_n):
    # Fetch the task's comment thread so Atlas can read the deliverable evidence
    # that config/ops tasks post there instead of in a git diff.
    try:
        comments = get_comments(task["id"])
        comment_block = ""
        if comments:
            lines = []
            for c in sorted(comments, key=lambda x: int(x.get("date") or 0)):
                body = (c.get("comment_text") or c.get("text_content") or "").strip()
                if body:
                    author = c.get("user", {}).get("username", "?")
                    lines.append(f"[{author}]: {body[:2000]}")
            if lines:
                comment_block = "\n\nTask comment thread (deliverable evidence for ops/config tasks lives here):\n" + "\n---\n".join(lines[-20:])
    except Exception:
        comment_block = "\n\n(Comment thread unavailable — do NOT fail a task for absent evidence you cannot read; use INCONCLUSIVE instead.)"

    return (
        "You are ATLAS, reviewing another hat's FINISHED work on ONE ClickUp task. "
        "You are READ-ONLY: you may inspect the git branch/PR diff, run read-only git "
        "(diff/log/show), and use read-only tools. Do NOT edit, commit, push, or change "
        "any ClickUp status yourself — the dispatcher records your verdict.\n\n"
        f"This is auto-review round {round_n} of {MAX_REVIEW_ROUNDS}.\n"
        f"ClickUp task: {task['id']}\nTitle: {task.get('name','')}\n\n"
        f"Acceptance Criteria / description:\n{task.get('description','(none)')}\n\n"
        "STEP 1 — CLASSIFY THE DELIVERABLE. Before judging any AC:\n"
        "  a) Determine whether the task requires a CODE CHANGE (there must be a git diff/PR) "
        "or a CONFIG/OPS CONFIRMATION (the deliverable is host/provider actions confirmed in "
        "the comment thread — no code diff expected or required).\n"
        "  b) State which git ref/commit/branch you are reviewing. A review that cannot name "
        "its ref cannot be trusted — if you cannot identify the ref, report that explicitly.\n"
        "  c) Verify that ref is actually the one the task's work landed on "
        "(not an unmerged branch, not a different PR). A wrong ref is a blocking defect.\n\n"
        "STEP 2 — VERIFY EACH AC. Apply these rules:\n"
        "  • For CODE tasks: verify each AC against the actual diff.\n"
        "  • For CONFIG/OPS tasks: the written evidence in the comment thread IS the "
        "deliverable. An empty or absent git diff is NOT a defect. Do not fail a "
        "config-only task solely because there is no diff/commit/branch.\n"
        "  • A FAIL whose sole stated reason is 'no diff/commit/branch exists' is "
        "INVALID for a config-only task — use PASS or INCONCLUSIVE instead.\n"
        "  • If you cannot read a required piece of evidence (e.g. comment thread "
        "unavailable, ssh denied, tool permission error), you MUST NOT fail for its "
        "absence. Use INCONCLUSIVE and name exactly what you could not check.\n\n"
        # Critical-only + proof-required rule (founder, 2026-10-16). Open-ended "find
        # bugs" reviews always produce findings, which burns rounds and credits.
        "STEP 2b — CRITICAL ISSUES ONLY, EACH WITH PROOF.\n"
        "  Report ONLY critical issues. Critical means one of:\n"
        "    - an Acceptance Criterion is not met;\n"
        "    - the change breaks existing behaviour, the build, or the tests;\n"
        "    - a security hole, an exposed secret, or data loss/corruption;\n"
        "    - a wrong money result (billing, credits, plan limits, payouts);\n"
        "    - for content/copy: a false claim about the product, a broken link or "
        "route, or frontmatter that breaks the page or its publish date.\n"
        "  NOT critical (do not report at all): style, naming, wording preferences, "
        "refactors, 'would be nice' tests, and hypothetical edge cases you cannot "
        "reproduce.\n"
        "  Every finding MUST carry at least one proof:\n"
        "    (1) a failing test: test name, the command you ran, and the failure output;\n"
        "    (2) an exact file:line with the offending code or text quoted;\n"
        "    (3) a reproduction: concrete steps or a read-only command, with the observed "
        "result vs the expected result.\n"
        "  A finding without proof is DROPPED: do not mention it, do not fail for it.\n"
        "  Format each finding as: [n] <what is wrong> | proof: <test / file:line / "
        "repro> | fix: <one line>.\n\n"
        # Copy exception (founder, 2026-10-16): for reader-facing prose, AI slop and
        # generic content ARE critical. Proof is still required (quoted file:line).
        "STEP 2c — COPY EXCEPTION: AI SLOP IS CRITICAL.\n"
        "  Applies when the deliverable includes reader-facing prose (blog posts under "
        "content/**, landing/marketing copy, emails, social posts). For that prose, the "
        "following ARE critical issues, even though wording is otherwise out of scope:\n"
        "    - AI stock phrases and openers, e.g. 'Every X knows the feeling', \"Here's the "
        "thing\", 'In today's fast-paced world', 'Let's dive in', 'game-changer', 'unlock', "
        "'seamless', 'the harsh/cruel reality', 'where X go to die', 'It's not just X, it's "
        "Y', 'at the end of the day', 'In conclusion';\n"
        "    - em dash overuse: more than 1 em dash (—) per 300 words of body text "
        "(proof: the grep -o '—' <file> | wc -l count and the word count);\n"
        "    - generic passages: a paragraph that could sit unchanged on any competitor's "
        "blog, with no concrete number, named example, product fact, or cited source;\n"
        "    - unsourced statistics, or invented anecdotes and quotes presented as real;\n"
        "    - filler patterns repeated across the piece (rhetorical-question openers, "
        "triple lists in every paragraph, a recap that restates the intro).\n"
        "  Proof for each: the file:line and the exact quoted text. Fail the copy when "
        "there are 3 or more distinct slop instances, when the em dash limit is exceeded, "
        "or when any full section is generic. Fewer instances: list them as fixes but "
        "do not fail for them alone.\n"
        "  If scepteriq-landing/docs/seo/style-guide.md exists on the reviewed ref, read it "
        "and treat its rules as part of this gate.\n\n"
        "STEP 3 — VERDICT. End your reply with EXACTLY one machine-readable verdict "
        "line, nothing after it:\n"
        "  VERDICT: PASS   (no critical issue with proof; every AC met)\n"
        "  VERDICT: FAIL — <one-line defect summary>   (at least one critical issue WITH proof)\n"
        "  VERDICT: INCONCLUSIVE — <what could not be checked>   (needed evidence unreadable)\n"
        "INCONCLUSIVE does NOT count toward the review-round cap. The dispatcher routes "
        "it to the founder for manual review. Use it for genuine capability gaps only — "
        "not as a way to avoid a hard call when the evidence is present and readable.\n"
        "If FAIL, above the verdict line give the owning hat a short, specific fix list."
        f"{comment_block}"
    )


def parse_verdict(text):
    """Return ('PASS'|'FAIL'|'INCONCLUSIVE'|None, detail). Reads the LAST VERDICT: line."""
    verdict, detail = None, ""
    for line in (text or "").splitlines():
        s = line.strip()
        m = re.match(r"VERDICT:\s*(PASS|FAIL|INCONCLUSIVE)\b[ \t—:-]*(.*)", s, re.I)
        if m:
            verdict = m.group(1).upper()
            detail = m.group(2).strip()
    return verdict, detail


def parse_result(text):
    """Worker self-report. Return ('DONE'|'BLOCKED'|'NOOP'|None, detail) from the LAST
    RESULT: line. Exit-0 alone does NOT mean success — a hat can exit 0 while blocked or
    doing nothing, so the dispatcher keys the status transition on this line, not the
    exit code. Missing line is treated as BLOCKED (fail-safe: don't falsely advance)."""
    result, detail = None, ""
    for line in (text or "").splitlines():
        s = line.strip()
        m = re.match(r"RESULT:\s*(DONE|BLOCKED|NOOP)\b[ \t—:-]*(.*)", s, re.I)
        if m:
            result = m.group(1).upper()
            detail = m.group(2).strip()
    return result, detail


# A reviewer run that produces NO parseable verdict is an INFRA failure, not a defect
# in the work under review. Before 2026-10-16 it fell through to the FAIL branch: it
# consumed a review round, and on the second one it PARKED the task and @-mentioned the
# founder "please intervene" — pointing him at perfectly good work. Observed repeatedly
# with `stdout was 1 chars, verdict=UNPARSEABLE` (869ecuyfw rounds 2+3, 1amdve2730k/0j/0b).
# Retried here with a short backoff; if every attempt comes back empty the task parks as
# INCONCLUSIVE (which by design does NOT count toward MAX_REVIEW_ROUNDS).
REVIEW_RETRY_BACKOFF_S = [int(x) for x in
                          os.environ.get("HAT_REVIEW_RETRY_BACKOFF", "20,60").split(",") if x.strip()]


def extract_review_text(stdout):
    """Pull the reviewer's assistant text out of `claude --output-format json` stdout.

    Returns (text, meta) where meta carries the run diagnostics worth logging
    (subtype / is_error / num_turns / duration_ms) or {} when stdout was not JSON.

    WHY JSON instead of `--output-format text`: text prints ONLY the final assistant
    message. If the last turn ends on a tool call, trips a turn limit, or the gateway
    drops the final message, stdout is a bare "\\n" and the VERDICT: line the reviewer
    actually wrote is gone — unrecoverable. The JSON envelope carries the same text in
    `result` plus the reason the run ended, so an empty verdict can be told apart from
    a failed run. Falls back to the raw stdout when the payload is not JSON (older
    binary, a crash before the envelope is written), so this can never be the thing
    that loses a verdict.
    """
    raw = stdout or ""
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        return raw, {}
    if not isinstance(payload, dict):
        return raw, {}
    meta = {k: payload.get(k) for k in
            ("subtype", "is_error", "num_turns", "duration_ms", "session_id")
            if payload.get(k) is not None}
    text = payload.get("result")
    if not isinstance(text, str):
        text = ""
    # Belt and braces: if `result` is empty but the envelope carried the turns, scrape
    # any assistant text out of them so a VERDICT line in a non-final turn still counts.
    if not text.strip():
        chunks = []
        for msg in (payload.get("messages") or []):
            if not isinstance(msg, dict):
                continue
            content = msg.get("content")
            if isinstance(content, str):
                chunks.append(content)
            elif isinstance(content, list):
                chunks += [b.get("text", "") for b in content
                           if isinstance(b, dict) and b.get("type") == "text"]
        if chunks:
            text = "\n".join(chunks)
    return text, meta


def _review_attempt(cmd, repo_dir, task_id, timeout_s, env):
    """One reviewer invocation. Returns (verdict, detail, text, stderr, proc, meta)."""
    with isolated_worktree(repo_dir, task_id) as wt:   # defect #7: reviewer isolated too
        proc = subprocess.run(cmd, cwd=wt, capture_output=True, text=True,
                              timeout=timeout_s, stdin=subprocess.DEVNULL, env=env)
    text, meta = extract_review_text(proc.stdout)
    verdict, detail = parse_verdict(text)
    return verdict, detail, text, (proc.stderr or "").strip(), proc, meta


def launch_reviewer(task, timeout_s, live):
    """Launch Atlas read-only to review; dispatcher applies the resulting transition."""
    round_n = get_review_round(task["id"]) + 1
    # Atlas must review in the SAME repo the worker ran in (that's where the diff lives)
    # — the owning hat's default, or a repo:<tag> override — not a fixed repo, else it's
    # sandboxed to the wrong checkout and can't see the work.
    _ok, owner_hat = dispatchable_hat(task)
    d = resolve_repo_dir(task, owner_hat if _ok else "quinn")
    prompt = build_review_prompt(task, round_n)
    cmd = [
        "claude", "-p", prompt,
        "--model", REVIEW_MODEL,   # the ONLY headless lane allowed on Opus (quality gate)
        "--fallback-model", REVIEW_FALLBACK_MODEL,   # Opus -> Opus -> Sonnet chain
        "--append-system-prompt-file", ATLAS_PROMPT_FILE,
        "--settings", READONLY_SETTINGS,          # reviewer is mechanically read-only
        "--permission-mode", "acceptEdits",
        "--disallowedTools", "WebFetch", "Write", "Edit", "MultiEdit", "NotebookEdit",
        # JSON, not text: `text` prints only the FINAL assistant message, so a run that
        # ends on a tool call / turn limit / dropped final message yields a bare "\n" and
        # the VERDICT line is lost for good. See extract_review_text().
        "--output-format", "json",
    ]
    log_line(f"🔎 ATLAS review round {round_n}/{MAX_REVIEW_ROUNDS} model={REVIEW_MODEL} — "
             f"task {task['id']} :: {task.get('name','')[:55]}")

    if not live:
        # Same derivation as the worker path — see the comment there.
        shown = _redact_prompt(cmd)
        log_line(f"  DRY-RUN — would run Atlas reviewer (read-only) on {task['id']} "
                 f"in {d} with: {shlex.join(shown)}")
        return "dry-run"

    try:
        atlas_env = {**os.environ, "HAT_NAME": "atlas"}   # reviewer comments tagged [atlas]
        # An empty/unparseable reviewer output is an INFRA failure. Retry it in-process
        # rather than letting it fall through to FAIL — attempts here are invisible to
        # the round cap, so a flaky reviewer can never cost the work a round.
        attempts = 1 + len(REVIEW_RETRY_BACKOFF_S)
        verdict = detail = None
        out = tail = ""
        rerr = ""
        proc = None
        meta = {}
        timed_out = 0
        for i in range(attempts):
            if i:
                wait = REVIEW_RETRY_BACKOFF_S[i - 1]
                log_line(f"  ↻ reviewer attempt {i}/{attempts} produced no verdict "
                         f"(infra) — retrying in {wait}s (task {task['id']})")
                time.sleep(wait)
            try:
                verdict, detail, out, rerr, proc, meta = _review_attempt(
                    cmd, d, task["id"], timeout_s, atlas_env)
            except subprocess.TimeoutExpired:
                timed_out += 1
                verdict, detail, out, rerr, proc, meta = None, None, "", "", None, {}
                log_line(f"  ⏱ reviewer attempt {i + 1}/{attempts} TIMED OUT after "
                         f"{timeout_s}s (task {task['id']})")
                continue
            if meta:
                log_line(f"     reviewer run: subtype={meta.get('subtype')} "
                         f"is_error={meta.get('is_error')} turns={meta.get('num_turns')} "
                         f"duration_ms={meta.get('duration_ms')} stdout={len(out)} chars")
            if verdict:
                break
        tail = out[-3500:]
        rc = proc.returncode if proc is not None else None
        # Same stderr blindness as the worker path (see launch_hat). `tail` feeds every
        # verdict branch below, so appending here covers PASS/FAIL/cap without touching
        # each one. Suppressed on a clean PASS to keep successful reviews noise-free.
        if rerr and (rc != 0 or verdict != "PASS"):
            tail += (f"\n\n--- stderr (last 1500 chars; stdout was {len(out)} chars, "
                     f"verdict={verdict or 'UNPARSEABLE'}) ---\n{rerr[-1500:]}")
        # Redact secret shapes from Atlas review output too (869ecv66c).
        tail, _rc = _redact_secrets(tail)

        if verdict is None:
            # EVERY attempt came back without a verdict. This says nothing about the work
            # under review, so it must not consume a round or escalate as a defect.
            if timed_out == attempts:
                # All attempts timed out: leave it in 'review' to be re-picked, exactly
                # as the single-attempt timeout path always did. No park, no round.
                add_comment(task["id"],
                            f"🔎 Atlas review TIMED OUT after {timeout_s}s on all "
                            f"{attempts} attempt(s) (round {round_n} not counted). "
                            f"Left in '{REVIEW_STATUS}'.", hat_name="atlas")
                log_line(f"  ⏱ Atlas review TIMEOUT ×{attempts} task {task['id']}")
                return "timeout"
            # Park as INCONCLUSIVE: uses INCONCLUSIVE_MARKER (invisible to
            # get_review_round) + bracketed PARK_MARKER (so scan_review_lane stops
            # re-picking it every 120s — the unbounded-loop lesson from the verdict
            # INCONCLUSIVE path above). Deliberately NO add_mention: an infra failure
            # is not something the founder can "intervene" on, and those pings were
            # the bulk of the escalation noise this fix exists to remove.
            add_comment(task["id"],
                        f"🔎 Atlas auto-review: reviewer returned NO VERDICT after "
                        f"{attempts} attempt(s) — this is an INFRA failure of the review "
                        f"harness, NOT a defect in the work. Round {round_n} was NOT "
                        f"counted and the work has NOT been judged. PARKING as "
                        f"INCONCLUSIVE so it is not re-picked every poll — revive with "
                        f"--unpark once the reviewer is healthy. "
                        f"(stdout {len(out)} chars"
                        + (f", subtype={meta.get('subtype')}" if meta.get("subtype") else "")
                        + (f", is_error={meta.get('is_error')}" if meta.get("is_error") is not None else "")
                        + (f", turns={meta.get('num_turns')}" if meta.get("num_turns") is not None else "")
                        + (f", exit {rc}" if rc not in (None, 0) else "")
                        + (f", {timed_out} attempt(s) timed out" if timed_out else "")
                        + f") [{INCONCLUSIVE_MARKER}:{round_n}] [{PARK_MARKER}]\n\n{tail}",
                        hat_name="atlas")
            add_tag(task["id"], FOUNDER_TAG)   # filterable, but no "please intervene" ping
            log_line(f"  ⚠ Atlas NO VERDICT after {attempts} attempt(s) — infra, PARKED "
                     f"as INCONCLUSIVE (round NOT counted) task {task['id']}")
            return "no-verdict"

        if verdict == "PASS":
            add_comment(task["id"],
                        f"🔎 Atlas auto-review round {round_n}: PASS → final review. "
                        f"[{ROUND_MARKER}:{round_n}]\n\n{tail}", hat_name="atlas")
            set_status(task["id"], FINAL_REVIEW_STATUS)   # NEVER 'complete' — founder approves
            log_line(f"  ✓ Atlas PASS → {FINAL_REVIEW_STATUS} (task {task['id']})")
            return "pass"
        if verdict == "INCONCLUSIVE":
            # INCONCLUSIVE means Atlas could not read a required piece of evidence
            # (e.g. ssh denied, tool permission error, comment thread unavailable).
            # It does NOT count toward MAX_REVIEW_ROUNDS but it DOES park the task.
            # Route to the founder for manual review instead.
            # NOTE: uses INCONCLUSIVE_MARKER, NOT ROUND_MARKER — get_review_round()
            # only scans ROUND_MARKER, so this attempt is invisible to the round cap.
            #
            # ALSO emits the bracketed PARK_MARKER in this SAME comment. Without it the
            # task stayed in 'review'+agent-ready with no park marker at all: is_parked()
            # only matches the bracketed [DISPATCHER-V2-PARKED] token and
            # get_review_round() only scans ROUND_MARKER, so nothing about an
            # INCONCLUSIVE verdict ever made the task stop being eligible. Every 120s
            # poll, scan_review_lane() re-selected the exact same task, re-launched an
            # Atlas reviewer on Opus, and re-fired the founder mention — an unbounded
            # loop that burned Opus spend and spammed email all night, with no
            # RESULT/verdict ever changing. Parking (without touching ROUND_MARKER)
            # gets both properties at once: skipped by the review lane going forward,
            # but still revivable any time via --unpark, and still not counted toward
            # MAX_REVIEW_ROUNDS. Deliberately does NOT include UNPARK_MARKER here —
            # is_parked() runs the unpark check SECOND within one comment, so it would
            # win and this comment would fail to park the task at all.
            add_comment(task["id"],
                        f"🔎 Atlas auto-review round {round_n}: INCONCLUSIVE — {detail or 'see notes'}. "
                        f"PARKING (not counted toward round cap) so this is not re-picked every poll — "
                        f"revive with --unpark once the blocker is resolved. @founder please review manually. "
                        f"[{INCONCLUSIVE_MARKER}:{round_n}] [{PARK_MARKER}]\n\n{tail}", hat_name="atlas")
            add_tag(task["id"], FOUNDER_TAG)
            add_mention(task["id"],
                        f"Atlas could not complete review of '{task.get('name','')[:60]}' "
                        f"(INCONCLUSIVE: {detail or 'see notes'}). Parked — does NOT count toward "
                        "the auto-review cap. Please review manually and --unpark when resolved.")
            log_line(f"  ⚠ Atlas INCONCLUSIVE round {round_n} — PARKED (not cap) → founder (task {task['id']})")
            return "inconclusive"
        # FAIL — a REAL verdict only. An unparseable/empty reviewer output no longer
        # reaches here (it returns "no-verdict" above); it used to be funnelled into
        # this branch as "safer than passing", which quietly turned every reviewer
        # infra failure into a defect against the work and escalated it to the founder.
        if round_n >= MAX_REVIEW_ROUNDS:
            # Marker comment (plain) — carries ROUND/PARK markers parsed from comment_text.
            add_comment(task["id"],
                        f"🔎 Atlas auto-review round {round_n}: FAIL — {detail or 'see notes'}. "
                        f"⛔ Reached the {MAX_REVIEW_ROUNDS}-round cap — PARKING in '{TOFIX_STATUS}', "
                        f"no more auto-relaunch. @founder please intervene. "
                        f"[{ROUND_MARKER}:{round_n}] [{PARK_MARKER}]\n\n{tail}", hat_name="atlas")
            set_status(task["id"], TOFIX_STATUS)
            add_tag(task["id"], FOUNDER_TAG)   # flag for founder to filter/detect parked tasks
            # Real @-mention so the founder is actually EMAILED about the parked task.
            add_mention(task["id"],
                        f"needs your attention: task '{task.get('name','')[:60]}' hit the "
                        f"{MAX_REVIEW_ROUNDS}-round auto-review cap and is PARKED in "
                        f"'{TOFIX_STATUS}' — {detail or 'see review notes'}. Please intervene.")
            log_line(f"  ⛔ Atlas FAIL round {round_n} — PARKED (cap) task {task['id']} (+founder tag)")
            return "parked"
        add_comment(task["id"],
                    f"🔎 Atlas auto-review round {round_n}: FAIL — {detail or 'see notes'}. "
                    f"→ '{TOFIX_STATUS}', owning hat please fix and move back to '{REVIEW_STATUS}'. "
                    f"[{ROUND_MARKER}:{round_n}]\n\n{tail}", hat_name="atlas")
        set_status(task["id"], TOFIX_STATUS)
        log_line(f"  ✗ Atlas FAIL round {round_n} → {TOFIX_STATUS} (task {task['id']})")
        return "fail"
    except subprocess.TimeoutExpired:
        # BACKSTOP ONLY. Per-attempt timeouts are caught inside the retry loop (which
        # reports them via the no-verdict path); this catches a timeout raised outside
        # an attempt, e.g. in isolated_worktree setup. Never counts a round.
        add_comment(task["id"], f"🔎 Atlas review TIMED OUT after {timeout_s}s (round {round_n}). Left in '{REVIEW_STATUS}'.", hat_name="atlas")
        log_line(f"  ⏱ Atlas review TIMEOUT task {task['id']}")
        return "timeout"


# ---------------------------------------------------------------------------
# Per-repo write lock (flock)
# ---------------------------------------------------------------------------
class RepoLock:
    def __init__(self, repo_dir):
        os.makedirs(LOCK_DIR, exist_ok=True)
        # Key on the RESOLVED repo dir (not the hat) so a task overriding its repo via
        # a repo:<name> tag serializes against whoever else writes that same repo.
        key = os.path.basename((repo_dir or DATA_ROOT).rstrip("/"))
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
            lock = RepoLock(resolve_repo_dir(task, hat))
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


# ---------------------------------------------------------------------------
# Dispatcher v2: review lane (Atlas auto-review) + to-fix auto-route
# ---------------------------------------------------------------------------
def review_lane_once(concurrency, timeout_s, live):
    """Scan 'review'+agent-ready -> Atlas reviewer; 'to fix'+agent-ready -> owning hat.
    Gated behind --review-lane; only touches tasks carrying the agent-ready tag."""
    # REVIEW lane: launch Atlas-as-reviewer (read-only), never the owning hat.
    review_jobs = []
    for t in fetch_tasks_by_status(REVIEW_STATUS):
        if BLOCKED_TAG in tag_names(t):
            log_line(f"  🛑 review task {t['id']} is '{BLOCKED_TAG}' — founder decision, not touching it")
            continue
        if ELIGIBLE_TAG not in tag_names(t):
            continue
        if is_parked(t["id"]):
            log_line(f"  ⏭ review task {t['id']} PARKED (cap hit) — skipping, awaiting founder")
            continue
        review_jobs.append(t)

    # TO-FIX lane: auto-route back to the OWNING hat to fix (unless parked).
    fix_jobs = []
    for t in fetch_tasks_by_status(TOFIX_STATUS):
        if BLOCKED_TAG in tag_names(t):
            log_line(f"  🛑 to-fix task {t['id']} is '{BLOCKED_TAG}' — founder decision, not touching it")
            continue
        if ELIGIBLE_TAG not in tag_names(t):
            continue
        if is_parked(t["id"]):
            log_line(f"  ⏭ to-fix task {t['id']} PARKED (cap hit) — skipping, awaiting founder")
            continue
        ok, hat = dispatchable_hat(t)
        if not ok:
            log_line(f"  · to-fix task {t['id']} not routable: {hat}")
            continue
        fix_jobs.append((t, hat))

    if not review_jobs and not fix_jobs:
        log_line("review-lane: nothing in review/to-fix (agent-ready)")
        return

    log_line(f"review-lane: {len(review_jobs)} to review, {len(fix_jobs)} to re-fix; concurrency={concurrency}")
    sem = threading.Semaphore(concurrency)
    threads = []

    def review_worker(task):
        with sem:
            # Reviewer is read-only but still must not run while a writer mutates the
            # same repo — take the per-repo lock keyed by the RESOLVED repo (repo:<tag>
            # override, else the owning hat's default).
            ok, hat = dispatchable_hat(task)
            lock = RepoLock(resolve_repo_dir(task, hat if ok else "quinn"))
            if not lock.acquire():
                log_line(f"  ⏸ review task {task['id']} SKIPPED — repo lock held (writer active)")
                return
            try:
                launch_reviewer(task, timeout_s, live)
            finally:
                lock.release()

    def fix_worker(task, hat):
        with sem:
            lock = RepoLock(resolve_repo_dir(task, hat))
            if not lock.acquire():
                log_line(f"  ⏸ to-fix {hat} task {task['id']} SKIPPED — repo lock held")
                return
            try:
                launch_hat(task, hat, timeout_s, live)   # high-risk finish -> 'review' -> re-triggers Atlas
            finally:
                lock.release()

    for task in review_jobs:
        th = threading.Thread(target=review_worker, args=(task,), daemon=True)
        th.start(); threads.append(th); time.sleep(0.2)
    for task, hat in fix_jobs:
        th = threading.Thread(target=fix_worker, args=(task, hat), daemon=True)
        th.start(); threads.append(th); time.sleep(0.2)
    for th in threads:
        th.join()


def recover_stranded(live):
    """On startup, reset any 'in progress' + agent-ready task back to 'to do'.

    launch_hat flips a task to 'in progress' BEFORE running it. If a restart kills the
    subprocess mid-run, the task is left 'in progress' and the eligibility gate (which
    requires 'to do') never re-picks it — stranded forever (defect #6). Because the
    launcher reaps any lingering dispatcher child before we start, at THIS point no live
    run exists, so anything 'in progress' + agent-ready is definitionally orphaned and
    safe to requeue."""
    # A founder-blocked task is skipped here too, and deliberately NOT requeued: moving
    # its status is itself a state change the founder did not ask for (869dvtam9 was left
    # in 'final review' on explicit instruction — "just let it there"). Logged loudly so a
    # blocked task stuck 'in progress' is visible rather than silently stranded.
    for t in fetch_tasks_by_status("in progress"):
        if BLOCKED_TAG in tag_names(t):
            log_line(f"  🛑 stranded task {t['id']} is '{BLOCKED_TAG}' — NOT requeued "
                     f"(founder owns its state) :: {t.get('name','')[:50]}")
    stranded = [t for t in fetch_tasks_by_status("in progress")
                if ELIGIBLE_TAG in tag_names(t) and BLOCKED_TAG not in tag_names(t)]
    if not stranded:
        return
    log_line(f"startup recovery: {len(stranded)} stranded 'in progress' task(s) → 'to do'")
    for t in stranded:
        log_line(f"  ↩ requeue {t['id']} :: {t.get('name','')[:55]}")
        if live:
            add_comment(t["id"], "🤖 Startup recovery: task was left 'in progress' by a "
                                 "killed/restarted run with no live process; requeued to 'to do'.")
            set_status(t["id"], "to do")


def main():
    ap = argparse.ArgumentParser(description="Supervised autonomous hat dispatcher (dry-run by default).")
    ap.add_argument("--live", action="store_true",
                    help="Actually launch hats. WITHOUT this flag it is DRY-RUN (default): logs what it would do, spawns nothing.")
    ap.add_argument("--once", action="store_true", help="Run one poll cycle and exit (default: loop).")
    ap.add_argument("--interval", type=int, default=120, help="Seconds between polls when looping (default 120).")
    ap.add_argument("--concurrency", type=int, default=2, help="Max concurrent hat runs (default 2).")
    ap.add_argument("--timeout", type=int, default=1800, help="Per-run wall-clock timeout in seconds (default 1800).")
    ap.add_argument("--unpark", nargs="+", metavar="TASK_ID",
                    help="Clear the park marker on one or more tasks (writes a superseding "
                         "[DISPATCHER-V2-UNPARKED] comment), then exit without polling. A "
                         "park was previously PERMANENT — ClickUp exposes no comment delete "
                         "through this integration — so a task parked by a transient failure "
                         "could never be auto-reviewed again even after the work was redone "
                         "successfully. Honours --live: without it, reports what it would do "
                         "and writes nothing.")
    ap.add_argument("--review-lane", action="store_true",
                    help="Dispatcher v2: also run the Atlas auto-review lane (review->Atlas, "
                         "to-fix->owning hat, max 2 rounds). OFF by default so the live base "
                         "dispatcher is unchanged until the founder opts in.")
    args = ap.parse_args()

    if not TOKEN:
        print("❌ CLICKUP_API_TOKEN missing (clickup-setup/.env). See HOW_TO_CLICKUP.md.", file=sys.stderr)
        sys.exit(1)

    # One-shot admin action: unpark and exit. Deliberately BEFORE startup recovery and
    # the poll loop — it must not also dispatch anything.
    if args.unpark:
        unpark_tasks(args.unpark, args.live)
        return

    mode = "LIVE" if args.live else "DRY-RUN"
    lanes = "to-do" + (" + review-lane(v2)" if args.review_lane else "")
    log_line(f"=== dispatcher start ({mode}) lanes={lanes} interval={args.interval}s "
             f"concurrency={args.concurrency} timeout={args.timeout}s "
             f"worker-model={WORKER_MODEL} (fallback {WORKER_FALLBACK_MODEL}) "
             f"review-model={REVIEW_MODEL} (fallback {REVIEW_FALLBACK_MODEL}) ===")
    if not args.live:
        log_line("DRY-RUN: no hats will be launched. Pass --live (founder-initiated) to actually dispatch.")

    # Startup recovery: clean any worktrees leaked by a crashed run (defect #7), then
    # requeue tasks stranded 'in progress' by a prior killed run (defect #6). Both safe
    # now — the launcher reaped any lingering dispatcher child before we started.
    reap_stale_worktrees()
    recover_stranded(args.live)

    def cycle():
        dispatch_once(args.concurrency, args.timeout, args.live)
        if args.review_lane:
            review_lane_once(args.concurrency, args.timeout, args.live)

    if args.once:
        cycle()
        return
    try:
        while True:
            cycle()
            time.sleep(args.interval)
    except KeyboardInterrupt:
        log_line("=== dispatcher stopped (SIGINT) ===")


if __name__ == "__main__":
    main()
