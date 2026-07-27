#!/usr/bin/env python3
"""Atlas board cleanup, step 1: close shipped + duplicate tasks.

Run: .venv/bin/python atlas_cleanup_01_close.py
Every close carries an evidence comment so the decision is auditable/reversible.
"""
import os
import requests
from pathlib import Path

ENV = Path(__file__).parent / ".env"
for ln in ENV.read_text().splitlines():
    if "=" in ln and not ln.strip().startswith("#"):
        k, v = ln.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())

H = {"Authorization": os.environ["CLICKUP_API_TOKEN"], "Content-Type": "application/json"}
B = "https://api.clickup.com/api/v2"


def comment(task, text):
    r = requests.post(f"{B}/task/{task}/comment", headers=H,
                      json={"comment_text": "[atlas] " + text, "notify_all": False}, timeout=20)
    return r.status_code


def set_status(task, status):
    r = requests.put(f"{B}/task/{task}", headers=H, json={"status": status}, timeout=20)
    return r.status_code


CLOSE = {
    "869e9a8yf": """VERIFIED ALREADY SHIPPED - closing, no work needed.

Merged 2026-07-25 as PR #21: commit 76e2959 "ops: route delegate by DOMAIN_MAP instead of hardcoded LIST_APP (869e9a8yf)", merge commit ebcebb3.

Evidence I ran: orchestrator.py:140 shows each domain (growth/ops/db/landing/copy/seo) carrying its own "list" key, and determine_target_list now resolves from DOMAIN_MAP[domain]["list"] instead of falling through to a hardcoded LIST_APP. Confirmed live end-to-end: my three delegations today routed to the correct lists with zero manual moving (Vera -> WS-Bridge Server, Quinn x2 -> Ops / Infra).

Root cause of it sitting in TO DO for 2 days: status was never written back after the merge. Same gap that caused 869e9a891 and 869e87ver to be re-dispatched onto already-finished work.""",

    "869dwhz1w": """CLOSING - the incident was already resolved by other means, so the log pull is moot.

This asked for prod logs + Sentry for 2 demo-line calls that hung up instantly (2026-06-27). Per the durable record in CLAUDE.md, that incident was root-caused and fixed: the demo org was active-but-unfunded (billingSubscriptionId null + lapsed period), so spendable credits were 0 and the call was CORRECTLY denied admission. The founder fixed it live by subscribing the demo org to Starter via Polar (100% discount) and confirmed calls work.

The code-side follow-ups from that same incident also shipped: 162bcba (resolveOutcome guard so admission-refused calls stop being mislabeled COMPLETED and inflating the digest) and 5efd4be, deployed via Actions run 28307202109.

Nothing is left for a log pull to establish. Closing rather than carrying a 4-week-old evidence-gathering task. Reopen if a NEW instant-hangup happens.""",

    "869e7g7p6": """CLOSING as de-scoped - the remediation does not depend on the answer.

Asked for Neon compute logs (2026-07-19 19:25-19:35 UTC) to distinguish autosuspend cold-start vs pooler blip vs connection-limit exhaustion behind the cron 500.

Two dispatched attempts failed for a genuine capability reason, not a defect: no Neon access in the headless sandbox (neonctl absent, NEON_API_KEY and ssh oracle-zt gated, Loki empty because the Alloy sidecar was prepare-only on 07-19). Quinn did narrow it usefully - Grafana up{job="scepteriq"}=1 across all 41 samples 19:20-19:40 with a constant process start time proves the app never crashed or restarted, so the fault was DB-connection-side.

Why close instead of retry: the fix is the SAME for all three candidate causes and is already filed - 869e7g7n8 (retry digest/cleanup curl on non-200), plus the two cron-route tasks already in final review (869e7g7pw retry transient DB-connect, 869e7g7qj report fatal 500s to Sentry). Retry-on-transient-failure is correct whether it was a cold start, a blip, or pool exhaustion. The one action that WOULD depend on the logs - paying for always-on Neon compute - would be the wrong call for a control-plane blip, so we should not buy it blind.

NOTE: Quinn's 139-line incident doc from that run was LOST (branch ops/cron-500-neon-evidence-869e7g7p6 has zero commits ahead of main, the file exists nowhere on disk, the worktree was reaped). That artifact-loss bug is filed as 869e9pg23.

Reopen if the cron 500 recurs after 869e7g7n8 ships.""",

    "869d7ah2x": """CLOSING AS DUPLICATE of 869dwywg1 ([Vera] LLM Fallback: Auto-switch think provider on failure).

Same feature in both: send a Deepgram think-provider fallback chain so a failing LLM does not kill the call. 869dwywg1 survives because it carries the real incident context (customer configured Gemini, Google Cloud returned 403 on a billing/dunning block, every call dropped).

This task's implementation detail is NOT lost - copied verbatim into 869dwywg1: agentConfig.js ~410-428, send think as an array [primary, {type:"open_ai", model:"gpt-4.1-mini"}] when bootConfig.fallbackEnabled, single object otherwise, and the Boot API must set fallbackEnabled from plan tier (Pro/Business).

Work 869dwywg1, not this one.""",

    "869bwkdr9": """CLOSING as superseded + too vague to action.

"Observability & Health Results" asked for: (1) GET /api/health returning 200 + DB status, (2) structured JSON logs in ws-bridge, (3) stack traces in error logs. Its AC even has empty placeholders ("including , ."), so it was never fully specified.

Superseded by what already exists and by sharper tasks: ws-bridge already exposes Prometheus metrics scraped by Grafana (up{job="ws-bridge"}, audioDroppedTotal, and the per-call meta used in the barge-in investigation - all read in this session), and the remaining alerting/observability work is filed concretely as 869dwz770 (Vera: alert on think-provider failures / abnormal terminations), 869dwzadm (Quinn: the matching Grafana alert), and 869bve3am (metrics for guard triggers).

Closing a 6-month-old placeholder rather than leaving it as permanent board noise. If a specific health-endpoint gap is found, file it with concrete AC.""",
}

if __name__ == "__main__":
    for task, msg in CLOSE.items():
        c = comment(task, msg)
        s = set_status(task, "complete")
        print(f"{task}  comment={c}  close={s}")

    carry = """CONSOLIDATED: 869d7ah2x ("[P1] Add LLM Fallback Chain for Pro/Business") is closed as a duplicate of THIS task. Its implementation detail, carried over verbatim so nothing is lost:

> Use Deepgram's fallback chain feature. For Pro/Business plans, send an ARRAY of think providers instead of a single one.
> File: ws-bridge/src/agentConfig.js lines 410-428
> If bootConfig.fallbackEnabled:  think = [primaryProvider, {type: "open_ai", model: "gpt-4.1-mini"}]
> Else:  think = primaryProvider (single object)
> Boot API needs to include fallbackEnabled based on plan tier.

Scope note: gate the fallback on plan tier (Pro/Business) as described, but VERIFY the array form is still what the Voice Agent API expects for agent.think.provider before implementing - those line numbers are from an older read and the Settings frame is currently built at src/agentConfig.js:845."""
    print("carry ->", comment("869dwywg1", carry))
