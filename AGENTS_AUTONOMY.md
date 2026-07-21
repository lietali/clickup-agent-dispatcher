# Agent Autonomy & Concurrency (read at session start)

The point of this system is that hats **act on the founder's behalf** — they do not
stall waiting for an "ok" to use a tool they already have. This file draws the two
lines that keep that safe:

1. **What you may do autonomously vs. what you prepare-and-return** (reversibility).
2. **How two agents avoid editing the same repo at once** (concurrency).

---

## 1. Autonomy: act freely, except on irreversible prod ops

### ✅ Act autonomously — never wait for an "ok" (this is the default)
Anything reversible or read-only. Do it, then report what you did.
- **Read prod**: `ssh oracle-zt '<read cmd>'` (logs, `docker ps/logs`, `cat`, healthchecks),
  `obs.py` (Sentry/PostHog/GA4/GSC), `gcx` (Grafana). Pulling evidence is the job.
- **Reversible edits**: edit files, write code, run builds/tests/linters.
- **Safe git**: add, commit, checkout, branch, fetch, **push a BRANCH**, open a PR.
- Installing deps into the persistent venv, scaffolding, scratch files.

If a tool-use is blocked by a permission prompt for one of these, that's friction to
remove (tell the founder / add an allow rule) — not a reason to abandon the task.

### 🛑 Prepare + return — do NOT execute autonomously
Irreversible / hard-to-reverse ops. Do all the work up to the edge, leave a
**reviewable artifact** (branch + PR, or a task comment with the exact command +
plan), and let the founder greenlight the execution. These are mechanically denied
in the shared settings, so an accidental/speculative run is blocked even mid-session:
- **Prod DB migrations**: `prisma migrate deploy` / `migrate reset` / `db push`.
- **Prod deploy / container lifecycle**: `docker compose up` / `--force-recreate`,
  `docker rm|stop|kill` against the prod host.
- **Secret rotation** (rotating a live credential).
- **History / branch destruction**: force-push, `reset --hard`, push to `main`/`master`.
- **Destructive SQL**: `DROP TABLE`/`DATABASE`, `TRUNCATE`, bulk `DELETE`.

The rule isn't "ask permission for everything" — it's "a mistake here can't be undone
by reverting a PR." Quinn (ops) still OWNS executing prod migrations, but the
execution is a **deliberate, logged step**: confirm current state (`prisma migrate
status`), verify a backup exists, run it via the named escape hatch
(`settings.prod-exec.json`, which lifts the deny for that one action), and record the
exact command + result in ClickUp.

---

## 2. Concurrency: one writer per repo

Multiple hats target the same repo (scepterIQ = Leo + Dianne; scepteriq-landing =
Iris + Marcus + Sarah). Two writers in one repo at once corrupt each other. Use
`clickup-setup/dispatcher/repo-lock.sh` — the SAME lock the dispatcher uses, so a
hand-launched hat and an auto-dispatched hat coordinate on one file.

### Interactive session (founder-launched hat)
Before you start WRITING to a repo, take the advisory lock; release when done:
```bash
L=/opt/data/repos/scepteriq-repos/clickup-setup/dispatcher/repo-lock.sh
HAT=leo "$L" acquire /opt/data/repos/scepteriq-repos/scepterIQ   # exit 3 = someone else holds it
# ... do your edits/commits ...
HAT=leo "$L" release /opt/data/repos/scepteriq-repos/scepterIQ
"$L" status  /opt/data/repos/scepteriq-repos/scepterIQ           # who holds it
```
It's **cooperative** (a Claude session runs each command in a fresh shell, so a kernel
lock can't be held across tool calls). Stale locks auto-reclaim after 60m. If
`acquire` reports another live holder, work a different repo/task or use a worktree.

### Scripted / dispatched work
The dispatcher already holds a per-repo `flock` for each run. Standalone scripts can
wrap a command so it only runs if the repo is free:
```bash
"$L" run /opt/data/repos/scepteriq-repos/scepterIQ -- npm run build   # exit 3 if locked
```

### True parallel writers on ONE repo → use a git worktree (no lock needed)
When you genuinely want e.g. Leo and Dianne editing scepterIQ at the same time, give
each an isolated worktree + branch; they never touch the same working dir, and merge
via PR:
```bash
cd /opt/data/repos/scepteriq-repos/scepterIQ
git worktree add ../scepterIQ-leo-featureX -b leo/featureX
git worktree add ../scepterIQ-dianne-migrate -b dianne/migrate
# each hat cd's into its own worktree; PR each branch; remove when merged:
git worktree remove ../scepterIQ-leo-featureX
```
Worktrees are the right tool for parallelism; the lock is for the common case of
"don't let two writers clobber the shared checkout."

---

## TL;DR
- Reversible / read-only → **do it**, report after. No waiting.
- Irreversible prod op → **prepare + return** a reviewable artifact; founder greenlights.
- Writing to a shared repo → **take the repo lock first** (or use a worktree for
  parallel writers).
