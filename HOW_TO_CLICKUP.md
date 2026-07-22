# 📘 How to Use ClickUp (ScepterIQ Agents)

**Goal:** Coordinate independent agent sessions without chaos.
**Core principle:** *One hat per session. High visibility. Commit hashes always.*

Talk to ClickUp via the **orchestrator.py CLI** (free — uses your ClickUp personal
API token in clickup-setup/.env to call ClickUp's REST API directly). Commands below.

Secrets live in `clickup-setup/.env` (gitignored). Never hardcode the token.

---

## ⚙️ Setup (fresh clone / after container recreate)

The CLI's only third-party dependency is `requests`. The base image ships a
PEP 668–managed Python, so a bare `pip install requests` is blocked — install into
a venv instead. **Put the venv under `/opt/data`** so it survives a container
recreate (only `/opt/data` is a persistent volume; `/usr`, system pip, and global
npm are wiped on rebuild).

```bash
cd clickup-setup
python3 -m venv .venv                              # .venv/ is gitignored
.venv/bin/pip install -r requirements.txt          # or requirements.lock.txt for exact pins
.venv/bin/python orchestrator.py list <Agent>      # run the CLI via the venv python
```

- `requirements.txt` — the declared dep (`requests`), safe range.
- `requirements.lock.txt` — exact pinned versions (incl. transitive) from the
  known-good venv, for reproducible installs. Regenerate with
  `.venv/bin/pip freeze > requirements.lock.txt`.

`.venv/` itself is **not** committed (survives recreate but not an image rebuild),
so a fresh clone/rebuild recreates it from these files in one command.

---

## 🎩 ONE HAT PER SESSION (the rule that keeps it sane)

Each session adopts exactly ONE hat and works only that hat's scope. If a request
falls outside your scope, you do NOT do it — you ask **Atlas** to file the task
and the human opens a NEW session as the right hat. This is deliberate: it keeps
each session's context small so quality stays high.

See all hats:
```bash
python3 clickup-setup/orchestrator.py roster
```

| Hat | Agent | Repo | Scope | ClickUp List |
| :-- | :-- | :-- | :-- | :-- |
| `orchestrator` | **Atlas** | (all) | Strategy, planning, delegation, cross-domain advice. Does NOT code. | ScepterIQ Backlog |
| `app` | **Leo** | scepterIQ | Next.js app, API routes, React/UI, billing logic | ScepterIQ App |
| `db` | **Dianne** | scepterIQ | Prisma schema, migrations, data model | ScepterIQ App |
| `server` | **Vera** | ws-bridge | WebSocket bridge, Twilio/Deepgram, voice, metering | WS-Bridge Server |
| `ops` | **Quinn** | scepteriq-deploy | Deploys, CI/CD, server env, monitoring/alerting, Grafana | Ops / Infra |
| `landing` | **Iris** | scepteriq-landing | Landing/marketing site build, components, perf | Landing Page |
| `copy` | **Marcus** | scepteriq-landing | Copywriting, content, messaging | Landing Page |
| `seo` | **Sarah** | scepteriq-landing | SEO, metadata, optimization | Landing Page |

**Atlas is the hat the founder talks to** for advice and to split/assign work.
Atlas delegates; the specialist hats implement, each in its own session.

---

## 🏗️ Work protocol (mandatory)

1. **Start:** move your task to IN PROGRESS — don't work a task still in TO DO.
2. **During:** if blocked, comment on the task and ask. Check teammates' comments.
3. **Complete:** include the **git commit hash** and how you verified.
4. **New tasks:** ALWAYS include **Acceptance Criteria** (concrete success conditions).

Workflow statuses: `to do → in progress → review → final review → complete`
(plus `to fix` for rework).

---

## Commands

```bash
# See all hats and the rules
python3 clickup-setup/orchestrator.py roster

# 1. View a hat's tasks
python3 clickup-setup/orchestrator.py list "Leo"

# 2. Start working (→ IN PROGRESS)
python3 clickup-setup/orchestrator.py start "8692xyz"

# 3. Communicate
python3 clickup-setup/orchestrator.py comments "8692xyz"
python3 clickup-setup/orchestrator.py reply "8692xyz" "Updated schema, see commit a1b2c3d."

# 4. Finish (commit hash REQUIRED)
python3 clickup-setup/orchestrator.py complete "8692xyz" "Fixed. Commit: 7f3a91b. Verified: npm test green."

# 5. Delegate / create a task (Acceptance Criteria REQUIRED)
python3 clickup-setup/orchestrator.py delegate "app" "Add pagination to /users" \
  "Add limit/offset.\n\nAcceptance Criteria:\n1. ?page & ?pageSize honored.\n2. Returns total count.\n3. Defaults page=1,size=20."
```

`delegate <hat>` routes to the right agent + list automatically (e.g. `app`→Leo,
`server`→Vera, `landing`→Iris, `copy`→Marcus). Aliases work too (`voice`→server,
`prisma`→db, `lp`→landing).

---

## 🔔 Mentioning / emailing the founder (`mention`)

`reply` posts **plain** comment text — an `@Ali` written there is just characters,
so ClickUp notifies nobody and sends **no email**. To actually ping the founder
(in-app **and email**), use `mention`, which posts a *structured* comment with a
real `type:tag` block referencing the user's numeric id — the only form that fires
ClickUp's notification pipeline.

```bash
# Mention the founder (id from CLICKUP_FOUNDER_USER_ID) with a message:
python3 clickup-setup/orchestrator.py mention "8692xyz" "Parked — please take a look."

# Mention any specific user by numeric id:
python3 clickup-setup/orchestrator.py mention "8692xyz" 123456789 "FYI, blocked on creds."
```

**Config — `CLICKUP_FOUNDER_USER_ID`:** the founder's ClickUp user id is read from
this env var (set it in the gitignored `clickup-setup/.env`), **not** hardcoded:

```
CLICKUP_FOUNDER_USER_ID=123456789   # Ali (founder@example.com), confirmed via /api/v2/user
```

If unset, the code falls back to the confirmed default (`123456789`) so nothing
breaks, but pinning it in `.env` is preferred.

### ⚠️ REQUIRED one-time founder step (no code can do this for you)

ClickUp only **emails** a mention if the mentioned user has email-on-mention
**enabled**. Ali must verify once:

> **ClickUp → Settings → Notifications → email notifications for mentions = ON**

If that toggle is off, **no code change delivers an email** — the mention will still
show in-app, but the inbox stays empty. An API `200` means ClickUp *accepted* the
mention; it does **not** prove an email was delivered. The only real proof is Ali
receiving the email.

**For automation:** `dispatcher.py`'s founder-escalation paths (a hat comes back
BLOCKED, or a task hits the auto-review round cap and is parked) now fire a real
`add_mention()` so the founder is actually emailed — not just tagged in inert text.
Any new escalation path (e.g. the inbound watcher, ClickUp task `869e7y59z`) should
import the shared helper: `from clickup_mention import post_mention, build_mention_payload, founder_user_id`.

---

## Cross-session memory
- **ClickUp** = what to do / in progress / done (source of truth for work).
- **`~/Documents/AGENT_LOG.md`** = cross-repo history, open issues, decisions.
- **Git** (per repo) = what actually changed (branches + commit hashes).

*Maintained by Atlas (orchestrator).*
