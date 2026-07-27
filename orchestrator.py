import requests
import json
import sys
import argparse
import datetime
import time
import os

# Shared @-mention helper (real structured mention that fires ClickUp's email/in-app
# notification — a plain "@name" in comment_text notifies nobody). See clickup_mention.py.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from clickup_mention import post_mention, founder_user_id, apply_hat_tag

# ==================== CONFIGURATION ====================
# Secrets are loaded from a gitignored `.env` (same file the ClickUp MCP reads),
# NOT hardcoded. Zero-dependency loader so no extra pip install is needed.
def _load_env(path=os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")):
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
if not TOKEN:
    print("❌ CLICKUP_API_TOKEN missing. Add it to clickup-setup/.env "
          "(CLICKUP_API_TOKEN=pk_...). See HOW_TO_CLICKUP.md.")
    sys.exit(1)

API_BASE = "https://api.clickup.com/api/v2"
SPACE_ID = os.environ.get("CLICKUP_SPACE_ID", "90125989620")  # ScepterIQ Space
TEAM_ID = os.environ.get("CLICKUP_TEAM_ID", "90121406852")    # ScepterIQ Team
HEADERS = {"Authorization": TOKEN, "Content-Type": "application/json"}

# Lists
LIST_BUGS = "Bugs"
LIST_FEATURES = "Feature Requests"
LIST_APP = "ScepterIQ App"
LIST_SERVER = "WS-Bridge Server"
LIST_LANDING = "Landing Page"
LIST_BACKLOG = "ScepterIQ Backlog"
LIST_OPS = "Ops / Infra"
ALL_LIST_NAMES = [LIST_APP, LIST_SERVER, LIST_LANDING, LIST_BUGS, LIST_FEATURES, LIST_BACKLOG, LIST_OPS]

# ==================== NETWORK HELPERS ====================
def safe_request(method, url, **kwargs):
    """Executes a request with retries and timeout."""
    attempts = 3
    timeout = kwargs.pop('timeout', 10) # Default 10s timeout
    
    for i in range(attempts):
        try:
            resp = requests.request(method, url, timeout=timeout, **kwargs)
            return resp
        except requests.exceptions.RequestException as e:
            print(f"⚠️ Network error (Attempt {i+1}/{attempts}): {e}")
            if i < attempts - 1:
                time.sleep(2 * (i + 1)) # Exponential backoff
            else:
                print("❌ Failed after multiple attempts.")
                return None

def safe_get(url, **kwargs): return safe_request("GET", url, **kwargs)
def safe_post(url, **kwargs):
    # Single choke point for hat attribution (869e916fm): every comment this CLI posts
    # via a {"comment_text": ...} body gets "[<hat>] " prepended from HAT_NAME (set by the
    # dispatcher per launch). Done here — not at the 9 call sites — so no path can be
    # missed. No-op when HAT_NAME is unset (human at the CLI) or text is already tagged.
    # The structured @-mention path uses a "comment" array (no comment_text) and is tagged
    # upstream in build_mention_payload, so it is untouched here (no double-prefix).
    if url.endswith("/comment"):
        body = kwargs.get("json")
        if isinstance(body, dict) and "comment_text" in body:
            body["comment_text"] = apply_hat_tag(body["comment_text"])
    return safe_request("POST", url, **kwargs)
def safe_put(url, **kwargs): return safe_request("PUT", url, **kwargs)
def safe_delete(url, **kwargs): return safe_request("DELETE", url, **kwargs)

# ==================== DOMAIN LOGIC ====================
# Each hat = ONE scope = ONE session. An agent session adopts exactly one hat and
# only works tasks in that scope; anything out of scope must be delegated (by
# Atlas) to the right hat in a SEPARATE session. `agent`/`list` keys are required
# by the rest of this file; `desc`/`repo`/`scope` are metadata for humans + the
# CLAUDE.md bootstrap.
DOMAIN_MAP = {
    # Co-founder / orchestrator — the hat the human talks to. Gives cross-domain
    # advice (product, eng, sales, marketing), splits work, and DELEGATES to the
    # other hats. Does NOT write production code itself.
    "orchestrator": {"agent": "Atlas",  "list": LIST_BACKLOG, "repo": "(all)",
                     "scope": "strategy, planning, delegation, cross-domain advice",
                     "desc": "Co-founder. Plans and assigns; does not implement."},

    # App fullstack (Next.js): API routes, frontend/UI, React, billing logic.
    "app":      {"agent": "Leo",    "list": LIST_APP, "repo": "scepterIQ",
                 "scope": "Next.js app, API routes, React/UI, billing logic",
                 "desc": "Fullstack app engineer."},

    # Database: Prisma schema, migrations, data integrity (scepterIQ repo).
    "db":       {"agent": "Dianne", "list": LIST_APP, "repo": "scepterIQ",
                 "scope": "Prisma schema, migrations, data model",
                 "desc": "Database engineer."},

    # Voice/server: ws-bridge, Twilio + Deepgram integration, call metering.
    "server":   {"agent": "Vera",   "list": LIST_SERVER, "repo": "ws-bridge",
                 "scope": "WebSocket bridge, Twilio/Deepgram, voice logic, metering",
                 "desc": "Voice/realtime backend engineer."},

    # Landing page engineering (separate marketing site repo).
    "landing":  {"agent": "Iris",   "list": LIST_LANDING, "repo": "scepteriq-landing",
                 "scope": "landing/marketing site build, components, perf",
                 "desc": "Landing-page engineer."},

    # Marketing copy / content (surfaces on the Landing list).
    "copy":     {"agent": "Marcus", "list": LIST_LANDING, "repo": "scepteriq-landing",
                 "scope": "copywriting, content, marketing messaging",
                 "desc": "Copywriter / content."},

    # SEO / metadata / optimization (surfaces on the Landing list).
    "seo":      {"agent": "Sarah",  "list": LIST_LANDING, "repo": "scepteriq-landing",
                 "scope": "SEO, metadata, structured data, optimization",
                 "desc": "SEO specialist."},

    # Infra / DevOps: deploys, CI/CD, server env (OCI box), prod migration EXECUTION,
    # DB backups, Docker/compose/healthcheck, secret rotation. Owns the cross-repo
    # ops work no single product hat owns. Lives in the scepteriq-deploy repo.
    "ops":      {"agent": "Quinn",  "list": LIST_OPS, "repo": "scepteriq-deploy",
                 "scope": "deploys, CI/CD, server env, prod migration execution, backups, infra, monitoring/alerting",
                 "desc": "Infra / DevOps engineer."},

    # Growth / GTM: owns the launch funnel end to end — ICP + positioning + offer,
    # acquisition experiments (paid/organic), landing-page CRO, activation to first
    # live agent. Briefs Iris/Marcus/Sarah; coordinates with Leo on app-side funnel.
    # Surfaces on the Landing list (works in the scepteriq-landing repo).
    "growth":   {"agent": "Mark",   "list": LIST_LANDING, "repo": "scepteriq-landing",
                 "scope": "GTM funnel, ICP/positioning/offer, acquisition experiments, landing CRO, activation",
                 "desc": "Growth / GTM lead."},
}

ALIAS_MAP = {
    # → orchestrator
    "atlas": "orchestrator", "cofounder": "orchestrator", "co-founder": "orchestrator",
    "strategy": "orchestrator", "plan": "orchestrator", "planning": "orchestrator",
    "advice": "orchestrator", "delegate": "orchestrator", "pm": "orchestrator",
    # → app
    "frontend": "app", "react": "app", "nextjs": "app", "ui": "app", "api": "app",
    "backend": "app", "billing": "app", "leo": "app",
    # → server
    "voice": "server", "websocket": "server", "bridge": "server", "twilio": "server",
    "deepgram": "server", "metering": "server", "vera": "server",
    # → db
    "database": "db", "schema": "db", "prisma": "db", "migration": "db", "dianne": "db",
    # → landing
    "lp": "landing", "marketing-site": "landing", "website": "landing", "iris": "landing",
    # → copy / seo
    "content": "copy", "copywriting": "copy", "marketing": "copy", "marcus": "copy",
    "metadata": "seo", "search": "seo", "sarah": "seo",
    # → ops (infra / devops)
    "quinn": "ops", "infra": "ops", "devops": "ops", "deploy": "ops",
    "ci": "ops", "cd": "ops", "operations": "ops", "monitoring": "ops",
    "grafana": "ops", "alerts": "ops", "observability": "ops",
    # → growth (GTM / funnel)
    "mark": "growth", "gtm": "growth", "funnel": "growth", "acquisition": "growth",
    "cro": "growth", "conversion": "growth", "activation": "growth", "icp": "growth",
    "positioning": "growth", "offer": "growth", "paid": "growth", "ads": "growth",
}

# ==================== TASK HYGIENE (869e9pe9j follow-up, 2026-07-27) ====================
# Every task created through this CLI MUST carry: a lane tag, a priority, a due date.
# Rationale: on 2026-07-27 the board had 143 tasks, ZERO due dates and ZERO dependencies,
# so nothing could be sequenced and everything read as equally urgent. Two tasks were
# also re-dispatched onto already-merged work because nothing forced a duplicate check.
# These are enforced HERE (at the single creation choke point) rather than by asking
# hats to remember, because a rule that depends on memory is a rule that drifts.

# --- Lanes: can a headless dispatched hat actually finish this task? ---
LANE_DISPATCHABLE = "dispatchable"   # a container can do it end to end
LANE_FOUNDER = "needs-founder"       # needs prod creds / real calls / host access / cross-repo
LANES = (LANE_DISPATCHABLE, LANE_FOUNDER)

LANE_HELP = (
    "dispatchable = a headless hat can finish it inside its own repo with no human step. "
    "needs-founder = requires something a container cannot reach: production credentials "
    "(Polar/Neon/env vars), real phone calls, SSH/host access, Grafana, a paid dashboard, "
    "or files in a repo the hat is not mounted on. When in doubt choose needs-founder — "
    "a mis-tagged dispatchable burns a full run and parks in 'to fix'."
)

# --- Due-date tiers (days from today). Keep the vocabulary small on purpose. ---
DUE_TIERS = {
    "blocker": 1,    # launch blocker: cannot ship without it
    "week": 4,       # this launch week
    "next": 11,      # launch-adjacent / hardening
    "month": 25,     # nice to have
    "someday": 65,   # deferred; revisit rather than delete
}

PRIORITY_NAMES = {1: "urgent", 2: "high", 3: "normal", 4: "low"}


def due_from_tier(tier):
    """Tier name or an explicit YYYY-MM-DD -> ClickUp epoch-ms (noon local)."""
    if not tier:
        return None
    if tier in DUE_TIERS:
        d = datetime.date.today() + datetime.timedelta(days=DUE_TIERS[tier])
    else:
        try:
            d = datetime.datetime.strptime(tier, "%Y-%m-%d").date()
        except ValueError:
            return None
    return int(datetime.datetime(d.year, d.month, d.day, 12, 0, 0).timestamp() * 1000)


_STOPWORDS = {
    # generic filler
    "the", "a", "an", "to", "for", "of", "on", "in", "and", "or", "fix", "add",
    "update", "make", "task", "with", "from", "into", "that", "this", "our",
    "via", "per", "not", "new", "all", "any", "one", "its", "but", "are", "was",
    # hat/agent names + triage markers: they appear in nearly every title as a
    # prefix ("[Vera] [BUG][P1] ...") and would otherwise dominate the overlap.
    "vera", "leo", "dianne", "quinn", "iris", "marcus", "sarah", "mark", "atlas",
    "bug", "bugfix", "urgent", "money", "sec", "ops", "app", "infra", "copy", "seo",
}


def _title_tokens(title):
    import re
    words = re.findall(r"[a-z0-9]+", (title or "").lower())
    return {w for w in words if len(w) > 2 and w not in _STOPWORDS}


def _overlap_score(want, have):
    """Containment, NOT Jaccard.

    Jaccard was tried first and produced FALSE NEGATIVES on this board: our titles
    carry long prefixes and parentheticals, so a short query against a 20-token
    title scored 7/18 = 0.39 and slipped under the threshold even though every
    query token matched. Containment (shared / smaller-set) is the right measure
    when one title is a summary of the other, which is the duplicate shape we
    actually get. The >=3 shared-token floor keeps short titles from matching on
    one incidental word.
    """
    if not want or not have:
        return 0.0
    shared = want & have
    if len(shared) < 3:
        return 0.0
    return len(shared) / min(len(want), len(have))


def find_possible_duplicates(title, threshold=0.6):
    """Return OPEN tasks whose titles overlap `title` enough to be worth a human look.

    Deliberately not clever. It exists to stop the two failure modes we actually hit:
    (a) filing a second task for work already on the board (869d7ah2x duplicated
    869dwywg1 for weeks), and (b) filing a task for work that already SHIPPED but was
    never written back to ClickUp (869e9a891 and 869e87ver were both re-dispatched onto
    merged code). It is a PROMPT for a human check, not an authority — hence --force.
    """
    want = _title_tokens(title)
    if not want:
        return []
    out = []
    for lname in ALL_LIST_NAMES:
        lid = get_list_id(lname)
        if not lid:
            continue
        resp = safe_get(f"{API_BASE}/list/{lid}/task", headers=HEADERS,
                        params={"subtasks": "true"})
        if not resp or resp.status_code != 200:
            continue
        for t in resp.json().get("tasks", []):
            score = _overlap_score(want, _title_tokens(t.get("name", "")))
            if score >= threshold:
                out.append((round(score, 2), t["id"], t["status"]["status"], t.get("name", "")))
    return sorted(out, reverse=True)


def apply_hygiene(task_id, lane=None, due=None, depends_on=None, blocks=None):
    """Attach lane tag / due date / dependencies to a task that already exists."""
    results = {}
    if lane in LANES:
        r = safe_post(f"{API_BASE}/task/{task_id}/tag/{lane}", headers=HEADERS)
        results["lane"] = getattr(r, "status_code", None)
        other = LANE_FOUNDER if lane == LANE_DISPATCHABLE else LANE_DISPATCHABLE
        safe_delete(f"{API_BASE}/task/{task_id}/tag/{other}", headers=HEADERS)
    if due:
        r = safe_put(f"{API_BASE}/task/{task_id}", headers=HEADERS,
                     json={"due_date": due, "due_date_time": False})
        results["due"] = getattr(r, "status_code", None)
    for dep in (depends_on or []):
        r = safe_post(f"{API_BASE}/task/{task_id}/dependency", headers=HEADERS,
                      json={"depends_on": dep})
        results[f"waits_on:{dep}"] = getattr(r, "status_code", None)
    for dep in (blocks or []):
        r = safe_post(f"{API_BASE}/task/{task_id}/dependency", headers=HEADERS,
                      json={"dependency_of": dep})
        results[f"blocks:{dep}"] = getattr(r, "status_code", None)
    return results


# ==================== CORE FUNCTIONS ====================

def get_list_id(list_name):
    resp = safe_get(f"{API_BASE}/space/{SPACE_ID}/list", headers=HEADERS)
    if resp and resp.status_code == 200:
        for l in resp.json().get('lists', []):
            if l['name'].lower() == list_name.lower():
                return l['id']
    return None

def resolve_domain(input_type):
    t = input_type.lower()
    if t in DOMAIN_MAP: return t
    return ALIAS_MAP.get(t, "app")

def domain_from_tags(tags):
    """Best-effort: find a hat/domain among a task's tags. Accepts a real domain
    key ("ops"), an alias ("infra"), or an agent name ("Quinn") — all of which
    `delegate` writes as tags. Returns None when nothing usable is present."""
    for t in tags or []:
        if not isinstance(t, str):
            continue
        k = t.strip().lower()
        if k in DOMAIN_MAP:
            return k
        if k in ALIAS_MAP:
            return ALIAS_MAP[k]
    return None

def determine_target_list(task_name, tags, domain=None):
    """Resolve which ClickUp list a task belongs in.

    PRECEDENCE (highest wins) — 869e9a8yf:
      1. Explicit TRIAGE TAGS ("bug" -> Bugs, "feature"/"idea" -> Feature
         Requests, "server" -> WS-Bridge Server). Intentional triage override.
      2. The caller's DOMAIN, resolved through DOMAIN_MAP[domain]["list"].
         DOMAIN_MAP is the SINGLE source of truth for domain -> list; this
         function never hardcodes a second copy of that mapping. If no domain
         was passed we try to infer one from the tags.
      3. TITLE KEYWORDS — only consulted when no usable domain exists. An
         explicit domain always outranks incidental title wording, so a task
         merely containing the word "fix" (e.g. an infra "fix the deploy env"
         task) no longer gets dragged into Bugs.
      4. LIST_APP as the last-resort default (no domain, no keyword match).
    """
    # 1. Explicit tags first.
    if "bug" in tags: return LIST_BUGS
    if "feature" in tags or "idea" in tags: return LIST_FEATURES
    if "server" in tags: return LIST_SERVER

    # 2. Domain -> list, straight from DOMAIN_MAP.
    d = domain or domain_from_tags(tags)
    if d and d in DOMAIN_MAP:
        mapped = DOMAIN_MAP[d].get("list")
        if mapped:
            return mapped

    # 3. Title keywords (whole words only) — ONLY when the domain is unknown.
    name_lower = task_name.lower()
    import re
    words = set(re.findall(r'\w+', name_lower))

    if "bug" in words or "fix" in words: return LIST_BUGS
    if "vera" in words: return LIST_SERVER

    # 4. Fallback.
    return LIST_APP

def determine_correct_tags(task_name, current_tags):
    new_tags = set(current_tags)
    domain = None
    if "Vera" in task_name or "server" in current_tags: domain = "server"
    elif "Leo" in task_name or "app" in current_tags: domain = "app"
    elif "Dianne" in task_name: domain = "app"
    elif "Marcus" in task_name: domain = "app"
    
    if domain:
        new_tags.add(domain)
        op = "server" if domain == "app" else "app"
        if op in new_tags: new_tags.remove(op)
    return list(new_tags)

# --- ACTION: DELEGATE ---
def action_delegate(args):
    domain = resolve_domain(args.type)
    info = DOMAIN_MAP.get(domain)
    if not info:
        print(f"❌ Unknown type '{args.type}'.")
        return

    agent = info['agent']
    # Pass the resolved domain explicitly: DOMAIN_MAP[domain]["list"] is the default
    # target, so ops/db/landing/copy/seo/growth land on their real list instead of
    # falling through to ScepterIQ App (869e9a8yf).
    target_list_name = determine_target_list(args.name, [domain, args.type], domain=domain)
    target_list_id = get_list_id(target_list_name)
    if not target_list_id:
        print(f"❌ Could not find list: {target_list_name}")
        return

    # Priority is derived from the RESOLVED list, so it is now correct by
    # construction: only a genuine Bugs/Features routing (explicit bug/feature/idea
    # tag, or a keyword match when no domain was given) raises the priority. A bare
    # "fix" in the title of a domain task no longer silently sets Urgent.
    priority = 3
    if target_list_name == LIST_BUGS: priority = 1
    if target_list_name == LIST_FEATURES: priority = 2
    # An explicit --priority always wins over the list-derived default.
    if getattr(args, "priority", None):
        priority = int(args.priority)

    # --- DUPLICATE GATE (2026-07-27) ---------------------------------------
    # Refuse to create a near-duplicate title unless the caller passes --force.
    # This is the guard that would have prevented 869d7ah2x (duplicate of
    # 869dwywg1) and the two re-dispatches onto already-merged work.
    dupes = find_possible_duplicates(args.name)
    if dupes and not getattr(args, "force", False):
        print("🛑 NOT CREATED — possible duplicate(s) already on the board:\n")
        for score, tid, status, name in dupes[:6]:
            print(f"   {score:>4}  [{tid}]  ({status})  {name[:78]}")
        print("\nBefore you re-file, check whether the work already SHIPPED but was never")
        print("written back to ClickUp — that exact gap re-dispatched two finished tasks")
        print("on 2026-07-27. Read the task, and prefer commenting on it over creating a")
        print("second one. If this really is distinct work, re-run with --force.")
        return

    # --- HYGIENE GATE ------------------------------------------------------
    lane = getattr(args, "lane", None)
    if lane not in LANES:
        print(f"🛑 NOT CREATED — --lane is required (one of: {', '.join(LANES)}).\n\n{LANE_HELP}")
        return
    due_ms = due_from_tier(getattr(args, "due", None))
    if not due_ms:
        print("🛑 NOT CREATED — --due is required. Use a tier "
              f"({', '.join(DUE_TIERS)}) or an explicit YYYY-MM-DD.\n"
              "  blocker=cannot launch without it, week=this launch week, "
              "next=launch-adjacent, month=nice to have, someday=deferred.")
        return

    desc = f"""
# 🤖 Task for {agent}
**Domain:** {domain.upper()}
**Objective:** {args.name}

## 📋 Instructions
{args.prompt}

---
*Created via ScepterIQ Orchestrator*
    """

    payload = {
        "name": f"[{agent}] {args.name}",
        "description": desc,
        "tags": [agent, domain, lane],
        "status": "to do",
        "priority": priority,
        "due_date": due_ms,
        "due_date_time": False,
    }

    print(f"🚀 Delegating to {agent} in [{target_list_name}]...")
    resp = safe_post(f"{API_BASE}/list/{target_list_id}/task", headers=HEADERS, json=payload)
    if not (resp and resp.status_code == 200):
        print(f"❌ Create failed: {getattr(resp, 'status_code', 'no response')} "
              f"{getattr(resp, 'text', '')[:200]}")
        return
    task = resp.json()
    print(f"✅ Success: {task['url']}")
    print(f"   lane={lane}  priority={PRIORITY_NAMES.get(priority, priority)}  "
          f"due={datetime.datetime.fromtimestamp(due_ms/1000).strftime('%Y-%m-%d')}")

    deps = [d for d in (getattr(args, "after", None) or "").split(",") if d.strip()]
    blocks = [d for d in (getattr(args, "before", None) or "").split(",") if d.strip()]
    if deps or blocks:
        res = apply_hygiene(task["id"], depends_on=[d.strip() for d in deps],
                            blocks=[d.strip() for d in blocks])
        for k, v in res.items():
            print(f"   {k} -> {v}")
    else:
        print("   ⚠️  no dependency set. If this task must wait on another (or blocks one),")
        print("      add it now:  hygiene <task_id> --after <id>  /  --before <id>")


# --- ACTION: HYGIENE (retrofit lane/due/deps onto an existing task) ---
def action_hygiene(args):
    due = due_from_tier(args.due) if args.due else None
    if args.due and not due:
        print(f"❌ Bad --due '{args.due}'. Use a tier ({', '.join(DUE_TIERS)}) or YYYY-MM-DD.")
        return
    if args.priority:
        safe_put(f"{API_BASE}/task/{args.task_id}", headers=HEADERS,
                 json={"priority": int(args.priority)})
    res = apply_hygiene(
        args.task_id,
        lane=args.lane,
        due=due,
        depends_on=[d.strip() for d in (args.after or "").split(",") if d.strip()],
        blocks=[d.strip() for d in (args.before or "").split(",") if d.strip()],
    )
    print(f"🧹 hygiene {args.task_id}: {res or 'nothing to do'}")


# --- ACTION: DUPCHECK (run the duplicate scan without creating anything) ---
def action_dupcheck(args):
    dupes = find_possible_duplicates(args.title)
    if not dupes:
        print("✅ No near-duplicate open task found. Safe to file.")
        return
    print("⚠️  Possible duplicates — read these BEFORE filing:\n")
    for score, tid, status, name in dupes[:10]:
        print(f"   {score:>4}  [{tid}]  ({status})  {name[:78]}")

# --- ACTION: FEATURE ---
def action_feature(args):
    lid = get_list_id(LIST_FEATURES)
    if not lid: return
    payload = {
        "name": f"💡 {args.title}",
        "description": args.desc,
        "tags": ["idea", "feature"],
        "priority": 4
    }
    safe_post(f"{API_BASE}/list/{lid}/task", headers=HEADERS, json=payload)
    print(f"✅ Feature Logged in {LIST_FEATURES}")

# --- ACTION: LIST ---
def action_list(args):
    print(f"\n📋 Tasks for {args.agent}:")
    grand_total = 0
    for lname in ALL_LIST_NAMES:
        lid = get_list_id(lname)
        if not lid:
            print(f"   ⚠️ Skipping {lname} (List ID not found - network?)")
            continue
            
        resp = safe_get(f"{API_BASE}/list/{lid}/task?statuses[]=to%20do&statuses[]=in%20progress&statuses[]=review&statuses[]=final%20review&statuses[]=to%20fix", headers=HEADERS)
        if resp and resp.status_code == 200:
            tasks = resp.json().get('tasks', [])
            count = 0
            for t in tasks:
                matches = args.agent.lower() in t['name'].lower()
                for tag in t['tags']:
                    if tag['name'].lower() == args.agent.lower(): matches = True
                
                if matches:
                    status = t['status']['status'].upper()
                    print(f"[{t['id']}] {t['name']} ({status}) - {t['url']}")
                    count += 1
            grand_total += count
    
    if grand_total == 0:
        print("   (No tasks found. Check network or assignment.)")
    else:
        print("\n⚠️  Tasks in REVIEW / TO FIX / FINAL REVIEW may carry reviewer")
        print("    findings from Atlas. A task is NOT done until its comments are")
        print("    clear. Before reworking or assuming complete, run:")
        print("        python3 orchestrator.py comments <task_id>")


# --- ACTION: COMMENTS (View) ---
def action_comments(args):
    print(f"💬 Fetching comments for Task {args.task_id}...")
    resp = safe_get(f"{API_BASE}/task/{args.task_id}/comment", headers=HEADERS)
    if resp and resp.status_code == 200:
        comments = resp.json().get('comments', [])
        if not comments:
            print("No comments yet.")
            return

        comments.sort(key=lambda x: int(x['date']))
        for c in comments:
            user = c.get('user', {}).get('username', 'Unknown')
            text = c.get('comment_text', '')
            dt = datetime.datetime.fromtimestamp(int(c['date'])/1000).strftime('%Y-%m-%d %H:%M')
            print(f"\n[{dt}] {user}:\n{text}")
            print("-" * 40)
    else:
        print("❌ Error fetching comments.")

# --- ACTION: REPLY (Post Comment) ---
def action_reply(args):
    payload = {"comment_text": args.text}
    resp = safe_post(f"{API_BASE}/task/{args.task_id}/comment", headers=HEADERS, json=payload)
    if resp and resp.status_code == 200:
        print(f"✅ Comment posted to Task {args.task_id}")
    else:
        print("❌ Error posting comment.")

# --- ACTION: MENTION (post a REAL @-mention comment that emails the founder) ---
def action_mention(args):
    """Post a comment that REALLY mentions a user (default: the founder), so ClickUp
    fires its notification pipeline (in-app + EMAIL). Unlike `reply`, this does NOT
    post plain comment_text — an "@name" in plain text notifies nobody. Founder id
    comes from CLICKUP_FOUNDER_USER_ID (env), never a hardcoded literal.

    Usage:
      orchestrator.py mention <task_id> "<text>"            # mentions the founder
      orchestrator.py mention <task_id> <user_id> "<text>"  # mentions any user id
    """
    # `rest` is nargs="+": one arg = the text (mention founder); two args = <user_id> <text>.
    rest = args.rest
    user_id = None
    if len(rest) == 1:
        text = rest[0]
    elif len(rest) == 2:
        try:
            user_id = int(rest[0])
        except ValueError:
            print("❌ With two arguments after the task id, the first must be a numeric user id.")
            return
        text = rest[1]
    else:
        print('❌ Usage: mention <task_id> "<text>"  |  mention <task_id> <user_id> "<text>"')
        return

    uid = user_id if user_id is not None else founder_user_id()
    resp = post_mention(API_BASE, HEADERS, args.task_id, text,
                        user_id=user_id, request_fn=safe_request)
    if resp and resp.status_code == 200:
        print(f"✅ Real @-mention posted to Task {args.task_id} (user id {uid}).")
        print("   NOTE: a 200 means ClickUp accepted the mention — it does NOT prove an")
        print("   email was delivered. The founder must have email-on-mention ENABLED in")
        print("   ClickUp → Settings → Notifications, or no email is sent.")
    else:
        code = resp.status_code if resp else "no response"
        print(f"❌ Error posting mention (status: {code}).")


# --- ACTION: APPEND (Update Description) ---
def action_append(args):
    """Appends text to a task's description."""
    # 1. Get current description
    resp = safe_get(f"{API_BASE}/task/{args.task_id}", headers=HEADERS)
    if not resp or resp.status_code != 200:
        print("❌ Failed to fetch task.")
        return
    
    current_desc = resp.json().get('description', '') or ''
    new_desc = current_desc + "\n\n" + args.text
    
    print(f"📝 Updating description for Task {args.task_id}...")
    resp = safe_put(f"{API_BASE}/task/{args.task_id}", headers=HEADERS, json={"description": new_desc})
    if resp and resp.status_code == 200:
        print(f"✅ Description updated.")
    else:
        print("❌ Failed to update description.")

# --- ACTION: START (Mark as In Progress) ---
def action_start(args):
    """Marks a task as IN PROGRESS."""
    print(f"🚀 Starting Task {args.task_id}...")
    resp = safe_put(f"{API_BASE}/task/{args.task_id}", headers=HEADERS, json={"status": "in progress"})
    if resp and resp.status_code == 200:
        print(f"✅ Task {args.task_id} marked IN PROGRESS.")
    else:
        print("❌ Failed to update status.")

# --- ACTION: PRIORITY ---
def action_priority(args):
    """Updates the priority of a task (1=Urgent, 2=High, 3=Normal, 4=Low)."""
    p_map = {"1": "urgent", "2": "high", "3": "normal", "4": "low"}
    p_name = p_map.get(str(args.level), "normal")
    
    print(f"⏫ Setting Priority to {p_name.upper()} ({args.level}) for Task {args.task_id}...")
    resp = safe_put(f"{API_BASE}/task/{args.task_id}", headers=HEADERS, json={"priority": int(args.level)})
    if resp and resp.status_code == 200:
        print(f"✅ Priority updated.")
    else:
        print("❌ Failed to update priority.")

# --- ACTION: COMPLETE (Submits for Review) ---
def action_complete(args):
    safe_post(f"{API_BASE}/task/{args.task_id}/comment", headers=HEADERS, 
                  json={"comment_text": f"✅ **WORK SUBMITTED:**\n{args.summary}\n\n*Waiting for Review*"})
    
    resp = safe_put(f"{API_BASE}/task/{args.task_id}", headers=HEADERS, json={"status": "review"})
    if not resp or resp.status_code != 200:
        resp = safe_put(f"{API_BASE}/task/{args.task_id}", headers=HEADERS, json={"status": "in review"})
        
    if resp and resp.status_code == 200:
        print(f"✅ Task {args.task_id} moved to REVIEW status.")
    else:
        print("❌ Failed to update status.")

# --- ACTION: FINAL REVIEW (Atlas verified → hand to founder to close) ---
def action_finalreview(args):
    """Move a task from REVIEW to FINAL REVIEW (the founder's sign-off stage).
    Atlas uses this after verifying the work is on origin/main."""
    if args.note:
        safe_post(f"{API_BASE}/task/{args.task_id}/comment", headers=HEADERS,
                  json={"comment_text": f"🔎 **ATLAS VERIFIED → FINAL REVIEW:**\n{args.note}\n\n*Founder to review + close.*"})
    resp = safe_put(f"{API_BASE}/task/{args.task_id}", headers=HEADERS, json={"status": "final review"})
    if resp and resp.status_code == 200:
        print(f"✅ Task {args.task_id} moved to FINAL REVIEW.")
    else:
        print("❌ Failed to update status (is 'final review' a valid status on this space?).")

# --- ACTION: TO FIX (reviewer found a defect → send back for rework) ---
def action_tofix(args):
    """Move a task to TO FIX — the signal a hat's `list` surfaces so a finished
    task that turned out to have a bug is unmissable (not buried in a comment on
    a REVIEW task). The note carries the defect detail."""
    if args.note:
        safe_post(f"{API_BASE}/task/{args.task_id}/comment", headers=HEADERS,
                  json={"comment_text": f"🛠️ **REVIEW FOUND A DEFECT → TO FIX:**\n{args.note}\n\n*Owning hat: rework, then move back to REVIEW.*"})
    resp = safe_put(f"{API_BASE}/task/{args.task_id}", headers=HEADERS, json={"status": "to fix"})
    if resp and resp.status_code == 200:
        print(f"✅ Task {args.task_id} moved to TO FIX.")
    else:
        print("❌ Failed to update status (is 'to fix' a valid status on this space?).")

# --- ACTION: ASSIGN (route an EXISTING orphan task to a hat) ---
def action_assign(args):
    """Assign an existing task to a hat by tagging it with the hat's agent name
    (so `list <Agent>` surfaces it) and prefixing the title. Use for orphan/
    mislabeled tasks that `delegate` (which only CREATES tasks) can't fix."""
    domain = resolve_domain(args.hat)
    info = DOMAIN_MAP.get(domain)
    if not info:
        print(f"❌ Unknown hat '{args.hat}'.")
        return
    agent = info['agent']
    # Fetch current name to re-prefix if needed.
    resp = safe_get(f"{API_BASE}/task/{args.task_id}", headers=HEADERS)
    if not resp or resp.status_code != 200:
        print("❌ Failed to fetch task.")
        return
    name = resp.json().get('name', '')
    # Add the agent tag (this is what `list` matches on).
    safe_post(f"{API_BASE}/task/{args.task_id}/tag/{agent}", headers=HEADERS)
    safe_post(f"{API_BASE}/task/{args.task_id}/tag/{domain}", headers=HEADERS)
    # Re-prefix the title with [Agent] if it isn't already owned.
    if not name.startswith(f"[{agent}]"):
        new_name = f"[{agent}] {name}"
        safe_put(f"{API_BASE}/task/{args.task_id}", headers=HEADERS, json={"name": new_name})
    if args.note:
        safe_post(f"{API_BASE}/task/{args.task_id}/comment", headers=HEADERS,
                  json={"comment_text": f"📌 **ASSIGNED → {agent} ({domain}):**\n{args.note}"})
    print(f"✅ Task {args.task_id} assigned to {agent} ({domain}).")

# --- ACTION: APPROVE (Reviewer only) ---
def action_approve(args):
    safe_post(f"{API_BASE}/task/{args.task_id}/comment", headers=HEADERS, 
                  json={"comment_text": f"🏆 **APPROVED:**\n{args.comment}\n\n*Task Closed*"})
    safe_put(f"{API_BASE}/task/{args.task_id}", headers=HEADERS, json={"status": "complete"})
    print(f"✅ Task {args.task_id} marked COMPLETE.")

# --- ACTION: REORGANIZE ---
def action_reorganize(args):
    print("🔄 Starting Global Reorganization...")
    list_ids = {}
    for lname in ALL_LIST_NAMES:
        lid = get_list_id(lname)
        if lid: list_ids[lname] = lid
        
    for lname, lid in list_ids.items():
        print(f"Scanning {lname}...")
        resp = safe_get(f"{API_BASE}/list/{lid}/task", headers=HEADERS)
        if not resp or resp.status_code != 200: continue
        
        tasks = resp.json().get('tasks', [])
        for t in tasks:
            current_tags = [tag['name'] for tag in t['tags']]
            t_name = t['name']
            
            correct_list_name = determine_target_list(t_name, current_tags)
            correct_list_id = list_ids.get(correct_list_name)
            new_tags = determine_correct_tags(t_name, current_tags)
            
            if correct_list_id and correct_list_id != lid:
                print(f"-> Moving '{t_name}' to {correct_list_name}...")
                safe_put(f"{API_BASE}/task/{t['id']}", headers=HEADERS, json={"list": correct_list_id})
            
            if set(new_tags) != set(current_tags):
                for tag in new_tags:
                    if tag not in current_tags:
                        safe_post(f"{API_BASE}/task/{t['id']}/tag/{tag}", headers=HEADERS)
                for tag in current_tags:
                    if tag not in new_tags:
                        safe_delete(f"{API_BASE}/task/{t['id']}/tag/{tag}", headers=HEADERS)

# --- ACTION: FIX REVIEWS (Migration) ---
def action_fix_reviews(args):
    print("🔄 Checking for tasks that skipped review...")
    count = 0
    for lname in ALL_LIST_NAMES:
        lid = get_list_id(lname)
        if not lid: continue
        resp = safe_get(f"{API_BASE}/list/{lid}/task?statuses[]=complete", headers=HEADERS)
        if resp and resp.status_code == 200:
            for t in resp.json().get('tasks', []):
                print(f"-> Moving completed task '{t['name']}' to REVIEW...")
                safe_put(f"{API_BASE}/task/{t['id']}", headers=HEADERS, json={"status": "review"})
                count += 1
    print(f"✅ Moved {count} tasks to Review.")

# ==================== CLI HANDLER ====================
def action_roster(args):
    """Print the hat roster so a fresh session can self-onboard. ONE hat per
    session: adopt a single role, work only its scope, delegate the rest."""
    print("\n🎩 ScepterIQ Agent Roster — ONE hat per session\n")
    print(f"{'HAT':<14}{'AGENT':<9}{'REPO':<20}SCOPE")
    print("-" * 78)
    for hat, info in DOMAIN_MAP.items():
        print(f"{hat:<14}{info['agent']:<9}{info.get('repo','-'):<20}{info.get('scope','')}")
    print("\nUsage:")
    print('  python3 orchestrator.py list <Agent>            # your open tasks')
    print('  python3 orchestrator.py start <task_id>         # mark IN PROGRESS')
    print('  python3 orchestrator.py complete <task_id> "<summary + commit hash>"')
    print('  python3 orchestrator.py delegate <hat> "<title>" "<desc + AC>"')
    print("\nRule: if a request falls OUTSIDE your hat's scope, do NOT do it —")
    print("ask Atlas (orchestrator) to delegate it, then open a NEW session for it.\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command")

    p_roster = subparsers.add_parser("roster")
    p_roster.set_defaults(func=action_roster)

    p_del = subparsers.add_parser(
        "delegate",
        help="create a task. --lane and --due are REQUIRED; near-duplicate titles are refused.")
    p_del.add_argument("type")
    p_del.add_argument("name")
    p_del.add_argument("prompt")
    p_del.add_argument("--lane", choices=list(LANES), required=False,
                       help=LANE_HELP)
    p_del.add_argument("--due", required=False,
                       help=f"tier ({', '.join(DUE_TIERS)}) or YYYY-MM-DD")
    p_del.add_argument("--priority", choices=["1", "2", "3", "4"], required=False,
                       help="1=urgent (launch blocker only) 2=high 3=normal 4=low")
    p_del.add_argument("--after", default="",
                       help="comma-separated task ids this task WAITS ON")
    p_del.add_argument("--before", default="",
                       help="comma-separated task ids this task BLOCKS")
    p_del.add_argument("--force", action="store_true",
                       help="create even if a near-duplicate title exists (say why in the desc)")
    p_del.set_defaults(func=action_delegate)

    p_hyg = subparsers.add_parser(
        "hygiene", help="retrofit lane/due/priority/dependencies onto an EXISTING task")
    p_hyg.add_argument("task_id")
    p_hyg.add_argument("--lane", choices=list(LANES))
    p_hyg.add_argument("--due", help=f"tier ({', '.join(DUE_TIERS)}) or YYYY-MM-DD")
    p_hyg.add_argument("--priority", choices=["1", "2", "3", "4"])
    p_hyg.add_argument("--after", default="", help="task ids this task WAITS ON")
    p_hyg.add_argument("--before", default="", help="task ids this task BLOCKS")
    p_hyg.set_defaults(func=action_hygiene)

    p_dup = subparsers.add_parser(
        "dupcheck", help="scan the board for near-duplicate titles before filing")
    p_dup.add_argument("title")
    p_dup.set_defaults(func=action_dupcheck)

    p_feat = subparsers.add_parser("feature")
    p_feat.add_argument("title")
    p_feat.add_argument("desc")
    p_feat.set_defaults(func=action_feature)
    
    p_list = subparsers.add_parser("list")
    p_list.add_argument("agent")
    p_list.set_defaults(func=action_list)

    p_comm = subparsers.add_parser("comments")
    p_comm.add_argument("task_id")
    p_comm.set_defaults(func=action_comments)

    p_rep = subparsers.add_parser("reply")
    p_rep.add_argument("task_id")
    p_rep.add_argument("text")
    p_rep.set_defaults(func=action_reply)

    # Real @-mention (fires ClickUp email/in-app notify). founder id from env.
    p_men = subparsers.add_parser(
        "mention",
        help='post a REAL @-mention comment (emails the mentioned user). '
             'mention <task_id> "<text>"  or  mention <task_id> <user_id> "<text>"')
    p_men.add_argument("task_id")
    p_men.add_argument("rest", nargs="+",
                       help='"<text>" (mentions founder) OR <user_id> "<text>"')
    p_men.set_defaults(func=action_mention)

    p_done = subparsers.add_parser("complete")
    p_done.add_argument("task_id")
    p_done.add_argument("summary")
    p_done.set_defaults(func=action_complete)
    
    p_app = subparsers.add_parser("approve")
    p_app.add_argument("task_id")
    p_app.add_argument("comment")
    p_app.set_defaults(func=action_approve)

    p_fr = subparsers.add_parser("finalreview")
    p_fr.add_argument("task_id")
    p_fr.add_argument("note", nargs="?", default="", help="optional verification note")
    p_fr.set_defaults(func=action_finalreview)

    p_tf = subparsers.add_parser("tofix")
    p_tf.add_argument("task_id")
    p_tf.add_argument("note", nargs="?", default="", help="defect detail for the owning hat")
    p_tf.set_defaults(func=action_tofix)

    p_as = subparsers.add_parser("assign")
    p_as.add_argument("hat", help="hat/agent to assign to (e.g. leo, vera, quinn)")
    p_as.add_argument("task_id")
    p_as.add_argument("note", nargs="?", default="", help="optional context note")
    p_as.set_defaults(func=action_assign)

    p_start = subparsers.add_parser("start")
    p_start.add_argument("task_id")
    p_start.set_defaults(func=action_start)

    p_append = subparsers.add_parser("append")
    p_append.add_argument("task_id")
    p_append.add_argument("text")
    p_append.set_defaults(func=action_append)
    
    p_prio = subparsers.add_parser("priority")
    p_prio.add_argument("task_id")
    p_prio.add_argument("level", help="1=Urgent, 2=High, 3=Normal, 4=Low")
    p_prio.set_defaults(func=action_priority)

    p_reorg = subparsers.add_parser("reorganize")
    p_reorg.set_defaults(func=action_reorganize)

    p_fix = subparsers.add_parser("fix_reviews")
    p_fix.set_defaults(func=action_fix_reviews)

    args = parser.parse_args()
    if hasattr(args, 'func'):
        args.func(args)
    else:
        parser.print_help()
