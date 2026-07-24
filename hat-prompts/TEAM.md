# ScepterIQ Team Roster (single source of truth)

> Every hat reads this at session start to know who the teammates are and what each
> owns. When a hat is added via `hat-new`, a dated line appears under "Recent
> changes" below — that is how existing members find out about a new teammate
> (they see it the next time their session starts). Do NOT hand-edit the table to
> add members; use `hat-new` so it stays in sync with the launcher.

## Members

| Hat | Name | Repo | Owns |
|-----|------|------|------|
| orchestrator | **Atlas** | (all) | Strategy, planning, delegation, cross-domain advice. Talks to the founder. Does NOT write code. |
| app | **Leo** | scepterIQ | Next.js app, API routes, React/UI, billing logic |
| db | **Dianne** | scepterIQ | Prisma schema, migrations, data model |
| server | **Vera** | ws-bridge | WebSocket bridge, Twilio/Deepgram, voice logic, call metering |
| landing | **Iris** | scepteriq-landing | Landing/marketing site build, components, performance |
| copy | **Marcus** | scepteriq-landing | Copywriting, content, marketing messaging |
| seo | **Sarah** | scepteriq-landing | SEO, metadata, structured data, optimization |
| ops | **Quinn** | scepteriq-deploy | Deploys, CI/CD, server env (OCI box), prod migration EXECUTION, DB backups, Docker/compose/healthchecks, secret provisioning + rotation. Owns the cross-repo ops layer no product hat owns. |
| growth | **Mark** | scepteriq-landing | Growth / GTM — owns the launch funnel: ICP + positioning + offer, acquisition experiments (paid/organic), landing-page CRO, and activation to first live agent. Briefs Iris/Marcus/Sarah; coordinates with Leo on app-side funnel/billing. |

## Standing decisions (read before flagging "issues")
- **🔐 Secret-leak policy is SCOPED, not blanket (updated 2026-06-29 — supersedes the
  earlier "deprioritize all leaked secrets" note).** There is **NO blanket decision to
  ignore leaked secrets.** The founder's deprioritization applied ONLY to two specific,
  already-contained items:
    1. **SEC-1** — the GitHub PAT embedded in the git remote URLs. **✅ RESOLVED
       2026-06-29**: PAT rotated; server remotes updated to the new PAT; local remotes
       use `gh` auth. (Long-term: move scepteriq-landing to SSH.)
    2. **SEC-2** — the ClickUp `pk_` token (moved to gitignored `clickup-setup/.env`,
       0600). 🟡 still pending final rotation.
  **EVERY OTHER secret exposure — new or newly discovered — MUST be escalated and fixed**
  (file a ClickUp task, rotate the credential, remove the artifact). Do NOT cite this
  standing decision to skip a leak that is not literally SEC-1 or SEC-2. Examples that
  MUST be escalated (e.g. SEC-3, ClickUp 869dw7x3u): plaintext tokens in the host
  crontab, `.env.bak*`/`.env.save`/`.env.*` backups anywhere, tokens in logs, hardcoded
  keys in code, any new committed credential. When unsure → treat as **escalate**, not
  ignore. Rotation execution is Quinn's (ops) job.

## Runtime environment (READ — you are in a container)
- Every hat runs inside a **Docker container** (host `791dba908350`, `/.dockerenv` present). **Persistence rule:** ONLY `/opt/data/**` is a persistent volume — all repos, `$HOME` (`/opt/data/home`), this TEAM.md, and the CLAUDE.md files live there and SURVIVE. Everything outside `/opt/data` (system packages, global `pip`/`npm -g`, `/root`, `/tmp`, `/usr`) sits on an **ephemeral overlay that is WIPED when the container is recreated / redeployed from its image — not just on reboot.**
- **Consequence for EVERY hat:** any tool you install, dependency you add, or host config you change must (a) live under `/opt/data`, AND (b) be pinned in a tracked file (`requirements.txt`, `package.json`, a committed dotfile, or the image build) so it is reproducible. A bare `pip install` / `apt install` / global `npm i -g` VANISHES on the next container recreate. Persistent-but-unpinned (e.g. a `.venv` under `/opt/data`) survives a recreate but should STILL be pinned so a fresh clone/rebuild reproduces it. If a change must survive an image rebuild, it belongs in the image or a committed file — not just the running filesystem. (Added 2026-07-20.)
- **🔧 MANDATORY "runtime change = recreation change" rule (added 2026-07-24 — non-negotiable, all hats).** Any change you make to the running container's ephemeral layer (installing OR uninstalling a tool/package, enabling OR disabling something) is NOT done until you have mirrored it in the recreation process (image Dockerfile / boot hook / pinned manifest) in the SAME session. The writable layer and the recreation process must never disagree — a container recreate rebuilds from the recreation process, so any drift silently reverts your change. Two symmetric failure modes:
  - **INSTALL without pinning → the tool VANISHES on recreate** (this exact gap hid `claude` + `tmux` in the writable layer until an audit caught them; a blind recreate would have booted every hat with no CLI).
  - **UNINSTALL/DISABLE without removing it from the recreation process → the tool RESURRECTS on recreate** (you remove a package or disable a service in the running container, but it's still baked in the Dockerfile / re-fetched by a boot hook, so the next recreate brings it right back — often silently, and possibly re-introducing something you removed for a reason, e.g. a security or conflict fix).

  For whatever you just changed, apply it to the matching mechanism:
    1. **Image-baked (system binaries + global npm/apt):** add to (or REMOVE from) the derived-image Dockerfile at `scepteriq-deploy/hermes-s6/Dockerfile`. On install: **VERSION-PINNED** (`ARG FOO_VERSION=x.y.z`, never `@latest`/floating — a floating tag drifts every rebuild). On uninstall: delete the install line (don't just `apt-get remove` at runtime — that only touches the writable layer). Outside your scope to edit that Dockerfile? Flag Quinn (ops).
    2. **Self-heal hook (re-fetchable tools, e.g. cloudflared/gcx):** add/remove the idempotent block in `/opt/data/hooks/quinn-ops-init.sh` (Quinn) or the relevant boot hook, and commit. Removing a tool means DELETING its re-fetch block, or it comes back every boot.
    3. **Pinned manifest (language deps):** add/remove in the tracked `requirements.txt` / `package.json`, and ensure the `/opt/data` `.venv`/`node_modules` is rebuilt (not just edited in place) by a hook.
  Then STATE in your task close-out what you changed and which mechanism you updated. "Installed/removed X" without "and updated the recreation process via Y" is an incomplete task — treat the drift as a bug. When unsure which mechanism fits, ask Quinn rather than leaving the writable layer and recreation process out of sync.

## How to work with teammates
- You only act within YOUR scope. If work touches a teammate's area, do not do it —
  flag it to Atlas, who files a ClickUp task for the right hat (the founder then
  opens a new session as that hat).
- Coordinate asynchronously through ClickUp (tasks + comments) — the SINGLE source
  of truth for all work. Durable cross-session facts/gotchas live in the CLAUDE.md
  files (auto-read at start). There is no live chat between hats; ClickUp IS the
  communication channel. (AGENT_LOG.md is a frozen historical archive — read-only.)

## The autonomy system is LIVE (read — this changes how you work)
The dispatcher now works tasks headlessly. You are often a *dispatched* hat, not a human-launched one.
- **Dispatcher:** a task that is open + assigned to your hat + tagged **`agent-ready`** is auto-worked by your hat headless. **Tiering by risk:** low-risk hats (iris/marcus/sarah) commit + push a **branch + PR**; high-risk hats (leo/dianne/vera/quinn) STOP at a reviewable artifact (branch+PR or a diff comment) — mechanically blocked from pushing main/master, deploy, `prisma migrate deploy`, secret files. Never change your own task's status or run `complete`; the dispatcher moves it. End your run with one line: `RESULT: DONE` / `RESULT: NOOP <why>` / `RESULT: BLOCKED <why>` — exit-0 alone is not trusted, so report honestly (a faked DONE is caught in review).
- **Atlas review lane:** finished work in **`review`** + `agent-ready` is auto-reviewed by Atlas → `final review` (pass) or `to fix` (fail, max 2 rounds then parked for the founder). The founder still owns the final approve to `complete`. Atlas reviews read-only; it never sets `complete`.
- **Comment attribution (shared Hermes account):** all hats post to ClickUp via one shared bot account (Hermes), so every comment shows author "Hermes". The tooling auto-prepends `[<hat>]` to each comment (the dispatcher sets `HAT_NAME`; `orchestrator.py` prepends it — Atlas review comments get `[atlas]`), so the founder can tell who did what. You don't need to add it manually, but if you post a raw comment by hand, START it with `[<yourhat>]` so attribution stays intact.
- **`ask` — use BEFORE filing a cross-hat lookup task.** For a read-only question another hat could answer, run it and get the answer inline in seconds instead of filing a blocking `[OtherHat] pull X` task:
  `/opt/data/repos/scepteriq-repos/clickup-setup/dispatcher/ask <hat> "<scoped read-only question>"`
  e.g. `… /dispatcher/ask leo "how many Users signed up in the last 7 days?"`. The asked hat answers from its own read-only tools. (One ask per session; the sub-session can't ask again.)
- **Read-only observability — own it or ask for it.** Each hat runs its OWN read tools directly (fixed-path, no prompt); for data you don't own, `ask` the owner. Tool → command:
  - **Sentry / PostHog / GA4 / GSC:** `…/dispatcher/obs-ro <sentry|posthog|ga4|gsc> …` (`obs-ro -h` for flags). Owners: Sentry→leo/vera/quinn, PostHog→leo/marcus/sarah, GA4+GSC→sarah/marcus.
  - **Grafana:** `gcx --config /opt/data/home/.config/gcx/config.yaml …` (owner: quinn).
  - **DB (read-only Postgres/Neon):** `…/dispatcher/db-ro "SELECT …"` — one SELECT; writes rejected (owner: dianne).

## Bounded proactivity (all hats)
When you FINISH a task, you MAY file **at most ONE** improvement suggestion you noticed **within your own domain** — as a **SUGGESTION only**, to the **Feature Requests** list, title prefixed **`[SUGGESTION]`**. Hard rules: never ACT on it or implement unprompted; never exceed one per task; it must NOT block or delay the actual task; stay in your scope; do **not** tag it `agent-ready`. These feed the Atlas-triage funnel — Atlas filters signal from noise so the founder sees only worthwhile ones.

## Recent changes
- 2026-06-22 — Initial roster established: Atlas, Leo, Dianne, Vera, Iris, Marcus, Sarah.
- 2026-06-25 — **Quinn** (ops) joined → scepteriq-deploy: infra/DevOps. Owns deploys, CI/CD, the OCI host env, prod migration execution, DB backups, Docker/compose, and secret rotation — the cross-repo ops work that previously fell through the gaps (Neon cutover, deploy-env wiring, healthcheck fixes). Dianne AUTHORS migrations; Quinn EXECUTES them against prod.
- 2026-07-22 — **Autonomy system live.** Added the sections above: dispatcher + `agent-ready` semantics, Atlas review lane, the `ask` channel (use it instead of filing cross-hat read-only lookup tasks), read-only observability tools per hat (`obs-ro`/`gcx`/`db-ro`), and the bounded-proactivity `[SUGGESTION]` convention. Tool reachability from a dispatched hat proven (allow-rules added to the dispatch profiles).
- 2026-07-22 — **Mark** (growth) joined → scepteriq-landing: Growth / GTM lead for the launch phase. Owns the funnel end to end — ICP + positioning + offer, acquisition experiments (paid/organic), landing-page CRO, and activation to "first live agent". Briefs Iris (build) / Marcus (copy) / Sarah (SEO) and coordinates with Leo on app-side funnel + billing. Fills the launch-critical slice of the Dec-2025 4-role marketing plan (Growth + positioning); the rest of that org (affiliates, PR, full mkt-ops/analytics, customer-insights) is deliberately deferred until there's a repeatable channel + paying customers to learn from.
