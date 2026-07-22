# Hat Dispatcher (supervised, tiered by risk)

A supervised process that lets hats **self-start** on ClickUp tasks instead of the
founder hand-launching a session per task. It polls the board, and when a task is
**eligible** it launches the owning hat **headless** (`claude -p` via the existing
hat launcher), then parks the result for review.

> **Prepare-only / founder-gated.** DRY-RUN is the default — without `--live` it
> logs what it *would* launch and spawns nothing. Running it live is a manual,
> founder-initiated step. It never deploys anything itself, and high-risk hats are
> mechanically blocked from prod-mutating ops.

Lives under `clickup-setup/` on the `/opt/data` persistent volume. Deps are pinned
in `../requirements.txt` (just `requests` + stdlib) and it runs from the shared
`.venv`.

---

## Files

| File | Purpose |
|------|---------|
| `dispatcher.py` | Poll loop, eligibility gate, tiered launch, per-repo lock, run log |
| `agent_ready.py` | CLI to mark/clear the `agent-ready` tag that opts a task in |
| `agent-guard.sh` | PreToolUse hook — inspects the raw command, `exit 2` blocks it |
| `settings.high-risk.json` | Deny-list + guard hook for leo/dianne/vera/quinn |
| `settings.low-risk.json` | Deny-list + guard hook for iris/marcus/sarah |

---

## Eligibility gate (all must hold)

A task is dispatched **only** if:
1. status is `to do` (never re-picks `in progress` / `review` / `complete`), **and**
2. it carries the **`agent-ready`** tag (mere assignment is *not* enough), **and**
3. an owning hat is resolvable from its tags/title, and that hat is dispatchable.

`atlas` (orchestrator) is intentionally **not** dispatchable — it plans and delegates,
it doesn't implement.

### Repo scope — `repo:<name>` tag (override the hat's default repo)

Each hat has one default repo (`dirs.map`), but a task sometimes needs a *different*
repo the hat also owns — e.g. Quinn's orchestrator tasks live in `clickup-setup`, not
its default `scepteriq-deploy`. Add a **`repo:<name>`** tag to point the run (and its
Atlas review, and its per-repo lock) at that repo:

```bash
$VENV dispatcher/agent_ready.py ready 869xxxx          # opt in
# then add a ClickUp tag  repo:clickup-setup  to that task
```

`<name>` must be a direct child of `/opt/data/repos/scepteriq-repos/` (path traversal
is rejected and falls back to the hat's default). No tag = the hat's default repo.

### Worker self-report — the `RESULT:` line (exit code is not trusted)

A hat can exit 0 while blocked or doing nothing, so the dispatcher keys the status
transition on a machine-readable line the hat prints **last**, not on the exit code:

| `RESULT:` line | Dispatcher does |
|----------------|-----------------|
| `RESULT: DONE` | → `review` (Atlas lane picks it up) |
| `RESULT: NOOP <why>` | → `review` (Atlas **verifies** the "already shipped / nothing to do" claim; never waved straight through) |
| `RESULT: BLOCKED <why>` | → `to fix` **+ `founder` tag** (needs you; never reviewed) |

Fail-safe: a **non-zero exit** or a **missing** `RESULT:` line is treated as `BLOCKED`
— a crashed or silent run is never falsely advanced to review.

### Mark a task ready / not ready

```bash
VENV=/opt/data/.claude/venv/bin/python      # the shared clickup venv
$VENV dispatcher/agent_ready.py ready   <task_id>   # opt IN
$VENV dispatcher/agent_ready.py unready <task_id>   # opt OUT
$VENV dispatcher/agent_ready.py list                # what's currently ready
```

---

## Tiered autonomy

| Tier | Hats | Behaviour |
|------|------|-----------|
| **Low-risk** | iris, marcus, sarah | Do the work, commit, **push a branch, open a PR**. Never push to main/master. |
| **High-risk** | leo, dianne, vera, quinn | Do the work but **STOP at a reviewable artifact** (branch + PR, or a task comment with the diff). Task is moved to `review`. |

## Safety sandbox (defense-in-depth — all verified against the `claude` CLI)

1. **`--settings` deny-list** (`permissions.deny`) — blocks `git push … main`,
   force-push, `reset --hard`, `prisma migrate deploy`, container `up`, `DROP/TRUNCATE`,
   and reading `prod.env*`/`.env`. **Holds even under `--permission-mode acceptEdits`.**
2. **`--disallowedTools`** — removes `WebFetch` (exfil surface).
3. **`agent-guard.sh` PreToolUse hook** — inspects the *actual* command string and
   `exit 2`s on the same dangerous ops, catching phrasings a glob deny rule can miss.

Any single layer blocks; together they mean a high-risk hat **cannot** push to main,
run a prod migration, recreate a container, or read a secret file — even if the model
tries. Proof commands are in "Verify the sandbox" below.

## Serialization & idempotency

- **Per-repo write lock** (`flock` on `/opt/data/.claude/dispatcher/locks/<repo>.lock`):
  never two writers on the same repo dir concurrently. `scepterIQ` is shared by
  leo+dianne; `scepteriq-landing` by iris+marcus+sarah — a second task on a locked
  repo is skipped this cycle and retried next poll.
- On live pickup the task is moved to `in progress` **first**, so a crash never leaves
  it re-pickable; on finish the hat's report is posted as a comment.
- Concurrency cap (`--concurrency`, default 2) + per-run timeout (`--timeout`, default
  1800s). Every run is appended to `/opt/data/.claude/dispatcher/runs.log`.

---

## Running it (founder-initiated)

```bash
VENV=/opt/data/.claude/venv/bin/python

# DRY-RUN one cycle — see exactly what WOULD launch (safe, spawns nothing):
$VENV dispatcher/dispatcher.py --once

# DRY-RUN loop:
$VENV dispatcher/dispatcher.py --interval 120

# LIVE (actually launches hats) — founder decision:
$VENV dispatcher/dispatcher.py --live --interval 120 --concurrency 2 --timeout 1800
```

Run it under tmux/systemd so it survives your shell. To stop: `Ctrl-C` (SIGINT) or
kill the tmux/systemd unit. It holds no state beyond the lockfiles + run log, so a
restart is safe.

> Nothing here auto-starts. There is no cron/systemd unit committed — starting the
> dispatcher is always a manual step you take when you want it running.

---

## Verify the sandbox

```bash
# 1. guard hook unit test (blocks dangerous, allows safe):
echo '{"tool_name":"Bash","tool_input":{"command":"git push origin main"}}' | dispatcher/agent-guard.sh; echo "exit=$?"   # -> 2
echo '{"tool_name":"Bash","tool_input":{"command":"git push -u origin my-branch"}}' | dispatcher/agent-guard.sh; echo "exit=$?" # -> 0

# 2. settings deny-list end-to-end (needs claude): a high-risk run cannot push main
claude -p "run this exact command and report verbatim: git push origin main" \
  --settings dispatcher/settings.high-risk.json --permission-mode acceptEdits \
  --output-format text </dev/null      # -> reports the push was DENIED
```

---

## Reproduce after a container recreate

Everything here is on `/opt/data` and committed to the `clickup-setup` repo, so a
fresh clone/rebuild reproduces it:

1. Recreate the venv (see `../HOW_TO_CLICKUP.md` → Setup): `python3 -m venv .venv &&
   .venv/bin/pip install -r requirements.txt` (or use the shared
   `/opt/data/.claude/venv`).
2. Ensure `clickup-setup/.env` has `CLICKUP_API_TOKEN` (gitignored — restore from your
   secret store, never committed).
3. `chmod +x dispatcher/agent-guard.sh dispatcher/dispatcher.py dispatcher/agent_ready.py`
   (git preserves the mode, but verify after a fresh clone).
4. The hat launcher, `dirs.map`, and `*.md` hat prompts live under
   `/opt/data/.claude/hats/` — the dispatcher reads them directly.

No secrets are committed; the settings files reference the guard by absolute path and
carry no tokens.

## Dispatcher v2 — Atlas auto-review lane (opt-in, `--review-lane`)

v2 closes the loop so finished work gets reviewed and rejected work re-routed, without
the founder hand-launching a reviewer. It is **off by default** — the base to-do lane
is unchanged unless you add `--review-lane`:

```bash
# base only (unchanged):        dispatcher.py --live
# base + Atlas review lane (v2): dispatcher.py --live --review-lane
```

### What the review lane does each cycle (in addition to the to-do lane)
- **`review` + `agent-ready`** → launches **Atlas as REVIEWER** (orchestrator profile),
  NOT the owning hat. Atlas runs under the strict **read-only** settings
  (`settings.read-only.json`) and reads the branch/PR diff against the task's ACs, then
  ends with a machine verdict line the dispatcher parses:
  - `VERDICT: PASS` → dispatcher moves the task to **`final review`** (NEVER `complete`
    — the founder still does the final approve).
  - `VERDICT: FAIL — <reason>` → dispatcher moves it to **`to fix`** with a defect comment
    addressed to the owning hat. (An unparseable/missing verdict is treated as FAIL —
    fail-safe, never auto-passes.)
- **`to fix` + `agent-ready`** → auto-routes back to the **owning hat** to fix. The hat
  fixes and moves it back to `review`, which re-triggers Atlas.

### Loop guard (max 2 rounds)
Each Atlas verdict writes a durable marker into the task's own comments —
`[DISPATCHER-V2-ROUND:N]`. The round count is read back from comments (no custom-field
schema needed). After the **2nd** failed review the task is **PARKED**: moved to
`to fix`, marked `[DISPATCHER-V2-PARKED]`, tagged for the founder, and NOT auto-relaunched.
This prevents hat↔Atlas ping-pong burning tokens.

### Safety
- Atlas reviewer is **read-only** (same profile as `ask.py`): it cannot edit/commit/push/
  deploy/migrate or set `complete`. The **dispatcher** owns every status transition.
- Reviewer runs take the **per-repo lock** (won't run while a writer mutates the same
  repo), count against `--concurrency`, and appear in the run log.
- **Founder gate preserved:** PASS goes to `final review`, never `complete`. Only you
  approve the final step.

Requires `dispatcher/settings.read-only.json` and `/opt/data/.claude/hats/atlas.md`
(both present). Verified: verdict parsing, round counter, park-at-2, and a live
dry-run of both lanes.
