# Observability access for hats (read-only)

Gives hats **direct, read-only** access to live product/ops signals so they stop
flying blind — this backs the incident-reflex playbook (a bug that needs prod
evidence: pull it, don't guess). This is **access wiring**, not new instrumentation
(PostHog + GA4 are already instrumented; see `ANALYTICS_CONVENTIONS.md`).

Everything here is **read-only**: `obs.py` only issues GET/read queries; the tokens
are scoped to Read; the Google SA has Viewer/Restricted (never edit) grants.

---

## Tool → hat mapping

| Tool | Signal | Hats | How |
|------|--------|------|-----|
| **Sentry** | errors / incidents | Leo (app), Vera (server), **Quinn (ops)** | `obs.py sentry …` |
| **PostHog** | product analytics / funnels | Leo (app), Marcus (copy), Sarah (seo) | `obs.py posthog …` |
| **Grafana** | ops metrics / dashboards / alert state | **Quinn (ops)** | `gcx` (OAuth) — see below |
| **GA4** | traffic | Sarah (seo), Marcus (copy) | `obs.py ga4 …` |
| **GSC** | search performance | Sarah (seo), Marcus (copy) | `obs.py gsc …` |

Highest leverage is Sentry → the three engineering hats, per the incident reflex.

---

## Usage

```bash
VENV=/opt/data/.claude/venv/bin/python
OBS="$VENV /opt/data/repos/scepteriq-repos/clickup-setup/observability/obs.py"

$OBS check                                   # one-line health per configured tool
$OBS sentry  issues --days 14                # unresolved issues, all prod projects
$OBS sentry  issues --project scepteriq-app  # one project
$OBS posthog events --days 7                 # event + distinct-user count
$OBS posthog query "select event, count() from events group by event order by 2 desc limit 10"
$OBS ga4     sessions --property landing     # or --property app
$OBS gsc     queries  --property domain      # or --property url
```

### Grafana (Quinn) — via gcx, not obs.py

Grafana uses OAuth (not a token in `observability.env`). On this box gcx needs its
config passed explicitly (HOME mismatch):

```bash
GCX=/opt/data/home/.local/bin/gcx
CFG=/opt/data/home/.config/gcx/config.yaml
"$GCX" --config "$CFG" metrics query 'up' -d grafanacloud-prom     # datasource UID
"$GCX" --config "$CFG" alert rules list                            # alert state
```

---

## Per-hat access (least privilege)

`obs.py` reads whatever is in `observability.env`, so scoping is done at the
**launcher** layer: each hat only gets the env vars for its mapped tools. The hat
launcher (`/opt/data/.claude/profiles/scepter_hats.sh`) can source a per-hat env
subset before `claude`, e.g. a hat that isn't mapped to PostHog simply doesn't get
`POSTHOG_API_KEY` in its environment and `obs.py posthog …` will report it
unconfigured. (Sentry/PostHog tokens are themselves Read-only, so this is
defense-in-depth, not the only control.)

Mapping used by the launcher wrapper:

| Hat | env keys exposed |
|-----|------------------|
| leo | SENTRY_*, POSTHOG_* |
| vera | SENTRY_* |
| quinn | SENTRY_* (+ gcx for Grafana) |
| marcus | POSTHOG_*, GA4_*, GSC_*, GOOGLE_* |
| sarah | POSTHOG_*, GA4_*, GSC_*, GOOGLE_* |
| dianne / iris | (none by default) |

---

## Coordination with the dispatcher

Headless hat runs (see `../dispatcher/README.md`) get the same access: the dispatcher
launches each hat with `--append-system-prompt-file` in the hat's repo dir, and the
hat inherits the process environment. To give a dispatched hat its mapped tools,
`observability.env` is sourced in the dispatcher's environment before launch (the
dispatcher does not need `--mcp-config` — `obs.py` is a plain CLI on the venv). The
read-only guarantee holds regardless: `obs.py` cannot write, and the dispatcher's
`agent-guard.sh` still blocks any destructive shell op.

---

## Security & scopes (per the scoped secret policy)

- **No secret is committed.** `observability.env` and `google-sa.json` are gitignored
  (`*.env`, `google-sa.json`, `*-sa.json`). This README + `observability.env.example`
  reference env vars only.
- Scopes granted (all Read):
  - **Sentry** internal integration — Issues&Events:Read, Project:Read, Organization:Read.
  - **PostHog** personal API key — Query/Insight/Event-Definition/Person/Project: Read.
  - **Google SA** — GA4 property **Viewer**; GSC property **Restricted** (read-only);
    APIs enabled: Analytics Data API, Search Console API.
  - **Grafana** — gcx OAuth (Grafana-API read scope).
- Any *new* secret exposure is **escalate-not-ignore** (only SEC-1/SEC-2 are
  deprioritized). The initial Sentry token was rotated after setup (it had briefly
  appeared in chat) — see the SEC task.

---

## Reproduce after a container recreate

Everything is on `/opt/data` and committed (except the two gitignored secrets):

1. Recreate/refresh the venv and install deps (adds `google-auth`):
   `.venv/bin/pip install -r requirements.txt` (or use `/opt/data/.claude/venv`).
2. Restore the two gitignored secrets from your secret store:
   - `clickup-setup/observability.env` (copy from `observability.env.example`, fill in)
   - `clickup-setup/google-sa.json` (the GCP service-account key), then `chmod 600` both.
3. `chmod +x observability/obs.py`.
4. Verify: `$VENV observability/obs.py check` → all configured tools ✅.

Smoke output at wiring time (2026-07-21): sentry ✅ (3 projects, 1 unresolved app
issue), posthog ✅ (7d: 20 events / 4 users), ga4 landing ✅ (7d: 4 sessions), gsc
domain ✅ (top queries returned). All read-only.
