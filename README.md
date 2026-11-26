# ClickUp Agent Dispatcher

A Python system that runs a team of AI coding agents from a ClickUp board. It picks up tasks tagged `agent-ready`, runs the right specialist agent in an isolated git worktree under a permission guard, and sends the result through an independent review step before anything is merged.

I built it between June and October 2026 to develop ScepterIQ, an AI voice receptionist SaaS I was building alone. It replaced me copying tasks into AI sessions by hand and checking each result myself. 26 of the commits in this history were written by the agents themselves (Quinn, the ops agent, and Atlas, the orchestrator), working on their own tooling.

## Results (July to October 2026)

- 196 live headless agent runs on 100 distinct ClickUp tasks (dry runs excluded)
- 165 review rounds by an independent, read-only reviewer: 54 passed, 99 sent back for fixes, 10 inconclusive
- Permission guard regression suite: 267 cases (116 allow, 151 block), all passing (`dispatcher/test_agent_guard.sh`)

## How it works

- **9 agents:** 1 orchestrator (Atlas) and 8 specialists for the app, database, voice server, landing site, copy, SEO, ops and growth.
- **Dispatch gate:** a task runs only when it is open, assigned to an agent and tagged `agent-ready`. Assignment alone is not enough.
- **Permission guard:** low-risk agents may push a branch and open a PR. High-risk agents (app, database, voice, ops) stop at a reviewable diff. No agent can deploy, run a production migration, read secrets or force-push.
- **Result line:** every run must end with `RESULT: DONE`, `RESULT: NOOP <why>` or `RESULT: BLOCKED <why>`. A clean exit code alone is not trusted.
- **Review step:** a stronger model reviews the work on a read-only lane and must name the commit it reviewed. After 2 failed rounds the task is parked for a human decision.
- **Rescue branches:** if a run is interrupted, its uncommitted work is pushed to a `rescue/<task_id>-<hex>` branch before cleanup, so nothing is lost.
- **One writer per repo:** an advisory file lock (`dispatcher/repo-lock.sh`) stops two agents from writing to the same repository at once.
- **Ask channel:** an agent can ask another agent a read-only question (`dispatcher/ask.py`) instead of filing a blocking task.

## Layout

```
orchestrator.py          CLI: roster, list, start, complete, delegate, dupcheck
dispatcher/
  dispatcher.py          dispatch loop and review lane
  agent_guard.py         permission guard (shell command allow/block rules)
  test_agent_guard.sh    267-case regression suite for the guard
  ask.py                 read-only agent-to-agent questions
  repo-lock.sh           one-writer-per-repo lock
  settings.*.json        permission profiles: read-only, low-risk, high-risk, prod-exec
hat-prompts/             each agent's charter
observability/           read-only access to Sentry, PostHog, GA4 and Search Console
HOW_TO_CLICKUP.md        CLI usage and work protocol
AGENTS_AUTONOMY.md       what agents may do alone and what they must hand back
```

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
printf 'CLICKUP_API_TOKEN=pk_...\nCLICKUP_TEAM_ID=...\nCLICKUP_SPACE_ID=...\n' > .env
chmod 600 .env
.venv/bin/python orchestrator.py roster
```

`.env` is gitignored. Copy `observability.env.example` to `observability.env` only if you want the read-only observability tools.

## Notes

- Built for one workspace, so the ClickUp list names and agent roster are specific to ScepterIQ.
- The agents run through Claude Code; the model choices are in `dispatcher/dispatcher.py`.
- Personal contact details were replaced with placeholders before this history was published.
