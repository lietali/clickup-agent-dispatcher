# Hat-to-hat `ask` (headless, read-only, inline answer)

`ask.py` lets one hat get an answer from another hat **without filing a blocking
ClickUp task**. Instead of `[Quinn] Pull prod logs + Sentry for 2 demo calls`, a hat
runs `ask.py quinn "..."` and gets the answer inline in seconds.

> Scope note (ClickUp 869e7vtnu, Atlas-revised): this is the **hat-to-hat ask** only.
> The original "universal read-only tools in every hat's env" half was **dropped** by
> founder decision — `ask.py` is the sole cross-hat data path. Each hat keeps ONLY its
> own mapped read-only tools (least-privilege from 869e7baue is unchanged). For data a
> hat doesn't own, it asks the owning hat.

## Usage

```bash
VENV=/opt/data/.claude/venv/bin/python
ASK="$VENV /opt/data/repos/scepteriq-repos/clickup-setup/dispatcher/ask.py"

$ASK quinn  "How many unresolved Sentry issues in scepteriq-app over 14 days, and the top one?"
$ASK sarah  "What are the top 5 GSC search queries for the domain property last 7 days?"
$ASK dianne "Describe the current Prisma schema for the billing tables (read-only)."
$ASK <hat> "<scoped read-only question>" --timeout 600
```

The target hat answers using **its own** mapped read tools, then its final text is
returned on stdout (the caller consumes that). Diagnostics/log lines go to stderr.

## What the asked hat can and cannot do

The asked session runs under `settings.read-only.json` — strictly read-only:

- ✅ **Allowed** (its own read tools, no prompt): the `obs-ro` wrapper
  (Sentry/PostHog/GA4/GSC via `obs.py`, correct venv interpreter baked in), `gcx`
  (Grafana read), the `db-ro` wrapper (READ-ONLY Neon SELECTs, see below), and
  read-only shell (`git status/diff/log/show`, `cat/ls/grep/head/tail/rg`).
- 🛑 **Blocked** (deny-list + `agent-guard.sh` hook + removed Write/Edit tools): any
  git write (commit/add/push/merge/rebase/reset/checkout/stash), prod deploy,
  container up/rm/stop, `prisma migrate/db push`, destructive/mutating SQL, reading
  `prod.env*`/`.env`, **`ssh`** (no general prod shell), and file edits.

### The hard line on prod logs / DB (unchanged from the task)

The ask channel serves the **SaaS read APIs only** (read-only by token scope). It does
**not** grant a prod shell or DB access:

- **Prod host/app logs** (need SSH): `ssh` is denied in the read-only profile. A
  read-only, scoped log-fetch wrapper (service/callSid/time-window) is **not built
  yet** — until it exists, prod-log questions are answered by Quinn from a *full*
  (non-ask) session, or deferred. Creating that wrapper is a separate prepare-only step.
- **DB reads** (Neon): ✅ **now available** via the `db-ro` wrapper. It connects with a
  dedicated **SELECT-only Neon role (`hat_readonly`)** AND forces a read-only
  transaction, so writes are rejected two ways over (proven: SELECT works, INSERT/UPDATE
  blocked). The connection string lives in the gitignored 0600 `db-readonly.env`
  (`NEON_RO_URL`); `ask.py` never carries app write creds. Ask a DB question with:
  `db-ro "SELECT ..."` (one statement). Founder created the role (prepare-only step).

  **Revoke path:** to remove this access entirely, run `DROP ROLE hat_readonly;` in the
  Neon SQL editor, and delete `db-readonly.env`. Nothing else is affected.

## Safety mechanics

- **Depth-1 cap:** an ask session may not start another. Enforced two ways: (1)
  `ASK_DEPTH=1` is set on the child and `ask.py` refuses when `ASK_DEPTH>=1` (exit 3);
  (2) `settings.read-only.json` denies `Bash(*ask.py*)`/`*dispatcher.py*`. Both proven.
- **Timeout:** `--timeout` (default 600s); the run is killed and reported on overrun.
- **Concurrency cap:** `ASK_CONCURRENCY` (default 3) global slots via flock in
  `/opt/data/.claude/dispatcher/ask-locks/`; over-cap asks are refused (exit 4), not queued.
- **Run log:** every ask (start / done / refused / timeout) is appended to
  `/opt/data/.claude/dispatcher/ask.log`.

## Files

| File | Role |
|------|------|
| `ask.py` | the CLI: launches the headless read-only hat session, returns inline |
| `settings.read-only.json` | strict read-only profile (allow reads, deny all writes/ssh/ask-recursion) |
| `obs-ro` | fixed-path wrapper: runs `obs.py` with the shared-venv interpreter (one allow rule, no ambiguity) |
| `db-ro` / `db_ro.py` | fixed-path wrapper → read-only Neon SELECTs (SELECT-only role + read-only transaction; reads `NEON_RO_URL` from gitignored `db-readonly.env`) |

## Reproduce after container recreate

All files are on `/opt/data` and committed to `clickup-setup`. After a rebuild:
1. Ensure the shared venv exists with deps (`requests`, `google-auth`, `psycopg[binary]`): `pip install -r requirements.txt`.
2. `chmod +x dispatcher/ask.py dispatcher/obs-ro dispatcher/db-ro dispatcher/db_ro.py`.
3. Secrets stay in the gitignored 0600 files: `observability.env` (obs tools) and `db-readonly.env` (`NEON_RO_URL` for `db-ro`).
4. Verify: `$ASK quinn "how many unresolved Sentry issues in scepteriq-app over 14 days?"` → inline answer.

Verified end-to-end 2026-07-22: `ask quinn` returned live Sentry data
(`1 unresolved, PrismaClientKnownRequestError`) with no ClickUp task filed; a commit
attempt and a nested-ask attempt in the asked session were both mechanically blocked.
