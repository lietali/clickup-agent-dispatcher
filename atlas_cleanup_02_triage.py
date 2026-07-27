#!/usr/bin/env python3
"""Atlas board cleanup, step 2: triage every open task.

Sets, for each open task:
  - priority   1=urgent 2=high 3=normal 4=low  (urgent reserved for launch blockers)
  - due_date   tiered by launch relevance
  - tag        'dispatchable' (a headless hat can finish it) or 'needs-founder'
               (prod credentials / real calls / host access / cross-repo)
  - dependencies (ClickUp waiting-on chains)

Run: .venv/bin/python atlas_cleanup_02_triage.py
Idempotent: re-running just re-applies the same values.
"""
import os
import datetime
import requests
from pathlib import Path

ENV = Path(__file__).parent / ".env"
for ln in ENV.read_text().splitlines():
    if "=" in ln and not ln.strip().startswith("#"):
        k, v = ln.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())

H = {"Authorization": os.environ["CLICKUP_API_TOKEN"], "Content-Type": "application/json"}
B = "https://api.clickup.com/api/v2"

URGENT, HIGH, NORMAL, LOW = 1, 2, 3, 4


def ms(y, m, d):
    return int(datetime.datetime(y, m, d, 12, 0, 0).timestamp() * 1000)


# Due-date tiers
D_TUE = ms(2026, 7, 28)   # launch blockers - tomorrow
D_WED = ms(2026, 7, 29)
D_THU = ms(2026, 7, 30)
D_FRI = ms(2026, 7, 31)   # end of launch week
D_W2 = ms(2026, 8, 3)     # launch-adjacent
D_W2B = ms(2026, 8, 5)
D_W3 = ms(2026, 8, 10)    # post-launch hardening
D_M1 = ms(2026, 8, 17)
D_M2 = ms(2026, 8, 31)    # nice-to-have
D_M3 = ms(2026, 9, 30)    # deferred

DISP, FOUND = "dispatchable", "needs-founder"

# (task, priority, due, lane, one-line why)
TRIAGE = [
    # ---------- LAUNCH BLOCKERS (urgent) ----------
    ("869d60ccw", URGENT, D_TUE, FOUND, "Polar sandbox->prod. Nothing else in the money path can be verified until this flips. Polar dashboard = founder only."),
    ("869e9pe9j", URGENT, D_TUE, DISP, "Agent stops talking on background noise. Breaks every live call in a non-quiet room; you reproduced it repeatedly. Pure ws-bridge code, Vera can finish it headless."),
    ("869e6qhyw", URGENT, D_TUE, FOUND, "Three prod env gates (RESEND_API_KEY, GEMINI_API_KEY, Twilio StatusCallback URL). If any is wrong, signup emails / LLM / call metering silently fail in prod. Needs prod env access."),
    ("869d60ce3", URGENT, D_WED, FOUND, "End-to-end payment test in production. The one test that proves a stranger can pay you. Real money + prod = founder."),

    # ---------- LAUNCH WEEK (high) ----------
    ("869e7g7n8", HIGH, D_WED, FOUND, "cron.yml retry on non-200. This is the remediation I closed 869e7g7p6 in favour of - correct regardless of the Neon root cause. NOTE cross-repo: cron.yml lives in scepterIQ, Quinn is mounted on scepteriq-deploy (see 869e9pg1e)."),
    ("869duefdr", HIGH, D_THU, DISP, "MONEY-1 possible double credit grant on non-renewal subscription.updated. A money bug that overpays customers - fix before real subscriptions exist."),
    ("869d60cft", HIGH, D_THU, DISP, "Hardcoded email on the WhatsApp page. Small, visible, embarrassing at launch. Quick win."),
    ("869e9bmp9", HIGH, D_THU, DISP, "Onboarding extract 401 fired for every user and alerted nobody. Swallowed catches = we are blind to the next onboarding breakage."),
    ("869duefg2", HIGH, D_THU, FOUND, "Confirm ACTUAL prod migration state before any further deploy. Needs prod DB read (Neon unreachable from the container)."),
    ("869cw7k2q", HIGH, D_FRI, DISP, "Twilio webhook signature validation. Unauthenticated webhook endpoint = anyone can spoof call events. Security, pre-launch."),
    ("869d60cu4", HIGH, D_FRI, FOUND, "Soft launch: 5+ real test calls. Real phone calls = founder. Sequenced AFTER the noise fix so you are testing the fixed build."),
    ("869e9pg1e", HIGH, D_WED, FOUND, "Dispatcher cross-repo unsatisfiability. Every clickup-setup task burns a full run then BLOCKS. Fixing this stops the wasted runs."),
    ("869e9pg23", HIGH, D_WED, FOUND, "BLOCKED runs silently lose their artifact. Until fixed, 'BLOCKED' cannot be trusted to mean 'nothing was produced'."),
    ("869e9ahbc", HIGH, D_W2, FOUND, "Permission classifier on an unprovisioned model id causes intermittent denials that block autonomous work. Host/gateway config."),
    ("869dw7x3u", HIGH, D_W2, FOUND, "SEC-3 plaintext bearer token in crontab + .env backups on host. Explicitly NOT covered by the SEC-1/SEC-2 deprioritization. Host access + rotation."),
    ("869dvtam9", HIGH, D_W2, DISP, "Team invitations broken end-to-end (no invite sent, 404, wrong-org on accept). Was priority LOW, which is wrong for a completely broken feature."),
    ("869duefev", HIGH, D_W2, DISP, "MONEY-2 unify the provisioning sandbox gate behind one clearly-named flag. A misread gate here buys real Twilio numbers with no payment."),
    ("869dwywg1", HIGH, D_W2, DISP, "LLM fallback chain (now includes the detail from the duplicate I closed). One 403 from a think provider currently kills the whole call."),
    ("869e6qhz9", HIGH, D_W2, DISP, "Unify Twilio number provisioning behind one advisory lock. Sequenced after MONEY-2 - same files."),

    # ---------- POST-LAUNCH HARDENING (normal) ----------
    ("869e8jq30", NORMAL, D_W2B, DISP, "HVAC cold-call script. Dispatchable as writing - but see my comment: cold calling may be the wrong channel for you."),
    ("869e6p61g", NORMAL, D_W2B, DISP, "Neutralize telecom terms on agent surfaces. Entity drift hurts how AI agents describe the product."),
    ("869da2bzn", NORMAL, D_W3, DISP, "Idempotency (double webhook) check. Test-writing, dispatchable. Sequenced after the basic payment test passes."),
    ("869da2bz9", NORMAL, D_W3, DISP, "Upgrade limit check test."),
    ("869da2byk", NORMAL, D_W3, DISP, "Credit depletion & add-on test."),
    ("869da2by4", NORMAL, D_W3, DISP, "Grace period test."),
    ("869da2bxu", NORMAL, D_W3, DISP, "Expiration simulation test."),
    ("869dwz770", NORMAL, D_W3, DISP, "ws-bridge side: emit the signal for think-provider failures / abnormal terminations."),
    ("869dwzadm", NORMAL, D_W3, FOUND, "Grafana alert rule for the above. Grafana + host = founder/Quinn interactive."),
    ("869e7gf0u", NORMAL, D_W3, FOUND, "Agent autonomy policy + per-repo concurrency guard. Dispatcher code (cross-repo, same blocker as 869e9pg1e)."),
    ("869e6rqkf", NORMAL, D_W3, FOUND, "gh CLI must survive container recreate. Image/entrypoint change."),
    ("869dwjefj", NORMAL, D_W3, FOUND, "Close deploy drift: host should sync from the scepteriq-deploy repo. Host access."),
    ("869d7ah08", NORMAL, D_M1, DISP, "Flux STT - re-scoped to a spike. Explicitly sequenced AFTER the barge-in fix, since Flux would not have fixed the noise bug."),
    ("869d7ah2b", NORMAL, D_M1, DISP, "LLM tier restrictions by plan. Revenue protection, not launch-blocking."),
    ("869d60ctb", NORMAL, D_M1, FOUND, "Production monitoring dashboard. Grafana access."),

    # ---------- NICE TO HAVE (low) ----------
    ("869d60cpu", LOW, D_M1, DISP, "Post-onboarding getting-started guide. Helps activation; not a blocker."),
    ("869duefh6", LOW, D_M2, DISP, "NICE-1 harden calculateCredits against unknown PricingTier."),
    ("869d7ah3t", LOW, D_M2, DISP, "Aura-2 speech speed control."),
    ("869d60crd", LOW, D_M2, DISP, "Clean up dead Creem code. Do this AFTER 869d1c423 is settled."),
    ("869bve3am", LOW, D_M2, DISP, "Metrics for guard triggers."),
    ("869bve3ab", LOW, D_M3, DISP, "Extract magic numbers to constants. Touches BARGE_IN cfg - sequenced after the barge-in fix to avoid a merge conflict."),
    ("869bve3a0", LOW, D_M3, DISP, "Cache voicemail context checks. Micro-optimisation."),
    ("869d7ah4d", LOW, D_M3, DISP, "Migrate to reusable agent configurations. Refactor."),

    # ---------- IN REVIEW / FINAL REVIEW (awaiting founder approve) ----------
    ("869e9apfc", HIGH, D_TUE, FOUND, "Awaiting your approve. Verified shipped: 76e50d6, deploy run 30204450277 green."),
    ("869e9bmhx", HIGH, D_TUE, FOUND, "Awaiting your approve. Verified shipped: 191574c 'resolve org by user in AI extract route' (PR #10), deploy green."),
    ("869e9b0cv", NORMAL, D_TUE, FOUND, "Awaiting your approve. Verified shipped: fbcc96d + 29a59c1. Overlaps 869e8feq9 - same Trivy gate."),
    ("869e8feq9", NORMAL, D_TUE, FOUND, "Awaiting your approve. Verified shipped: a05c763. Deploy gate is green again (run 30204450277)."),
    ("869e916fm", NORMAL, D_TUE, FOUND, "Awaiting your approve. Verified shipped: 35aa599 (PR #20)."),
    ("869e87ver", NORMAL, D_TUE, FOUND, "Awaiting your approve. Verified merged 2b3b517 (PR #19)."),
    ("869e7g7qj", NORMAL, D_WED, FOUND, "Awaiting your approve - cron routes report fatal 500s to Sentry."),
    ("869e7g7pw", NORMAL, D_WED, FOUND, "Awaiting your approve - cron routes retry transient DB-connect failures. This plus 869e7g7n8 is the real cron-500 remediation."),
    ("869dvuyr4", NORMAL, D_WED, FOUND, "Awaiting your approve - billing credit-accounting final checkpoint."),
    ("869dvf5yy", NORMAL, D_WED, FOUND, "Awaiting your approve - webhook-driven onboarding completion."),
    ("869e87xx4", HIGH, D_WED, FOUND, "Awaiting your review - launch ICP / value prop / offer. Everything Marcus and Sarah write depends on you signing off on this."),
    ("869e6rdpa", NORMAL, D_W2, FOUND, "In review - Search Console CLI. Verifying needs your GSC account."),
    ("869e9acwt", NORMAL, D_W3, FOUND, "In progress - kiro-gateway not reproducible from the recreation process. Third-party upstream, local-only."),
]

# depends_on: task X cannot start until Y is done  -> (X, Y)
DEPS = [
    ("869d60ce3", "869d60ccw"),   # payment test  <- Polar prod
    ("869da2bzn", "869d60ce3"),   # billing edge tests <- basic payment works
    ("869da2bz9", "869d60ce3"),
    ("869da2byk", "869d60ce3"),
    ("869da2by4", "869d60ce3"),
    ("869da2bxu", "869d60ce3"),
    ("869d60cu4", "869e9pe9j"),   # real test calls <- noise fix
    ("869d7ah08", "869e9pe9j"),   # Flux spike     <- noise fix
    ("869bve3ab", "869e9pe9j"),   # magic numbers  <- noise fix (same cfg file)
    ("869dwzadm", "869dwz770"),   # Grafana alert  <- bridge emits signal
    ("869e6qhz9", "869duefev"),   # provisioning lock <- sandbox gate flag
    ("869d60crd", "869d1c423"),   # dead Creem cleanup <- Creem decision
    ("869e8jq30", "869e87xx4"),   # cold-call script <- ICP signed off
    ("869e6p61g", "869e87xx4"),   # copy neutralize  <- ICP signed off
]


def apply_one(task, prio, due, lane):
    r = requests.put(f"{B}/task/{task}", headers=H,
                     json={"priority": prio, "due_date": due, "due_date_time": False}, timeout=20)
    t = requests.post(f"{B}/task/{task}/tag/{lane}", headers=H, timeout=20)
    other = FOUND if lane == DISP else DISP
    requests.delete(f"{B}/task/{task}/tag/{other}", headers=H, timeout=20)
    return r.status_code, t.status_code


if __name__ == "__main__":
    print("=== priority / due / lane ===")
    for task, prio, due, lane, why in TRIAGE:
        a, b = apply_one(task, prio, due, lane)
        d = datetime.datetime.fromtimestamp(due / 1000).strftime("%m-%d")
        print(f"{task} p={prio} due={d} {lane:<14} put={a} tag={b}")

    print("\n=== dependencies ===")
    for x, y in DEPS:
        r = requests.post(f"{B}/task/{x}/dependency", headers=H,
                          json={"depends_on": y}, timeout=20)
        print(f"{x} waits on {y} -> {r.status_code} {r.text[:60]}")
