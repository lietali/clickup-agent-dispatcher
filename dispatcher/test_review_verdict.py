#!/usr/bin/env python3
"""test_review_verdict.py — fixtures for the Atlas review lane's verdict handling.

RUN THIS AFTER ANY EDIT TO launch_reviewer / parse_verdict / extract_review_text:
    /opt/data/.claude/venv/bin/python clickup-setup/dispatcher/test_review_verdict.py

Exit 0 = all fixtures behave. Exit 1 = at least one regression.

No pytest in the venv (requirements.txt pins `requests` only), so this follows the
test_agent_guard.sh convention: a self-contained runner with a plain assert helper.

WHAT IS BEING PROTECTED (the 2026-10-16 defect, task 1amdve273dx):
a reviewer run that produced no parseable VERDICT line used to fall through to the
FAIL branch. That consumed a review round and, on the second one, PARKED the task in
'to fix' and @-mentioned the founder "please intervene" — about work no reviewer had
actually judged. Observed on 869ecuyfw (rounds 2+3) and 1amdve2730k/0j/0b with
`stdout was 1 chars, verdict=UNPARSEABLE`.

The invariant these fixtures pin down: NO VERDICT must never be scored as a defect.
It must not consume a round (no ROUND_MARKER), must not @-mention the founder, must
retry, and must end as an INCONCLUSIVE park if the retries also come back empty.
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("CLICKUP_API_TOKEN", "test-token-not-used")

import dispatcher as D  # noqa: E402

PASS = 0
FAIL = 0
FAILED = []


def check(label, got, want):
    global PASS, FAIL
    if got == want:
        PASS += 1
        print(f"  ok   {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label}\n       want={want!r}\n       got ={got!r}")
        FAILED.append(label)


def check_true(label, cond):
    check(label, bool(cond), True)


# ---------------------------------------------------------------------------
# A recorder that replaces every ClickUp side effect, so a fixture asserts on
# what the dispatcher WOULD have done without touching the live board.
# ---------------------------------------------------------------------------
class Recorder:
    def __init__(self):
        self.comments = []
        self.statuses = []
        self.tags = []
        self.mentions = []
        self.sleeps = []
        self.attempts = 0


def install(rec, attempt_results, round_n=1):
    """Patch dispatcher's side effects + the reviewer subprocess.

    attempt_results: list of (verdict, detail, stdout_text, meta) per attempt, or the
    sentinel "TIMEOUT" to raise subprocess.TimeoutExpired for that attempt.
    """
    D.add_comment = lambda tid, text, hat_name=None: rec.comments.append(text)
    D.set_status = lambda tid, status: rec.statuses.append(status)
    D.add_tag = lambda tid, tag: rec.tags.append(tag)
    D.add_mention = lambda tid, text, user_id=None: rec.mentions.append(text)
    D.log_line = lambda msg: None
    D.get_review_round = lambda tid: round_n - 1
    D.build_review_prompt = lambda task, n: "PROMPT"
    D.dispatchable_hat = lambda task: (True, "mark")
    D.resolve_repo_dir = lambda task, hat: "/tmp/does-not-matter"
    D.time.sleep = lambda s: rec.sleeps.append(s)

    def fake_attempt(cmd, repo_dir, task_id, timeout_s, env):
        idx = rec.attempts
        rec.attempts += 1
        spec = attempt_results[min(idx, len(attempt_results) - 1)]
        if spec == "TIMEOUT":
            raise subprocess.TimeoutExpired(cmd="claude", timeout=timeout_s)
        verdict, detail, text, meta = spec

        class P:
            returncode = 0
        return verdict, detail, text, "", P(), meta

    D._review_attempt = fake_attempt


def run_reviewer(rec, attempt_results, round_n=1):
    install(rec, attempt_results, round_n)
    task = {"id": "TASKID", "name": "a task", "description": "ACs"}
    return D.launch_reviewer(task, timeout_s=600, live=True)


def joined(rec):
    return "\n".join(rec.comments)


_ORIG = {name: getattr(D, name) for name in
         ("add_comment", "set_status", "add_tag", "add_mention", "log_line",
          "get_review_round", "build_review_prompt", "dispatchable_hat",
          "resolve_repo_dir", "_review_attempt")}


def restore():
    for name, fn in _ORIG.items():
        setattr(D, name, fn)


# ═══════════════════════════════════════════════════════════════════════════
print("═══ extract_review_text — the VERDICT line must survive every shape ═══")

# The real repro payload shape: claude --output-format json, verdict in `result`.
text, meta = D.extract_review_text(
    '{"type":"result","subtype":"success","is_error":false,"num_turns":9,'
    '"duration_ms":220775,"result":"notes here\\nVERDICT: INCONCLUSIVE — no ref"}')
check("json result -> text extracted", "VERDICT: INCONCLUSIVE" in text, True)
check("json result -> subtype in meta", meta.get("subtype"), "success")
check("json result -> num_turns in meta", meta.get("num_turns"), 9)
check("json result -> verdict parses", D.parse_verdict(text)[0], "INCONCLUSIVE")

# Suspect (a): the final assistant message is missing, but an earlier turn held the
# verdict. --output-format text would have lost this outright.
text, _ = D.extract_review_text(
    '{"type":"result","result":"","messages":[{"content":[{"type":"text",'
    '"text":"VERDICT: PASS"}]}]}')
check("empty result -> scraped from messages", D.parse_verdict(text)[0], "PASS")

# Non-JSON stdout must pass through verbatim, so a JSON-less binary still works.
text, meta = D.extract_review_text("plain text\nVERDICT: FAIL — broken")
check("non-json -> raw passthrough", D.parse_verdict(text), ("FAIL", "broken"))
check("non-json -> empty meta", meta, {})

# The actual production failure: 1 char of stdout.
check("1-char stdout -> no verdict", D.parse_verdict(D.extract_review_text("\n")[0])[0], None)
check("empty stdout -> no verdict", D.parse_verdict(D.extract_review_text("")[0])[0], None)
check("None stdout -> no verdict", D.extract_review_text(None)[0], "")
check("json non-dict -> raw passthrough", D.extract_review_text("[1,2]")[0], "[1,2]")
check("json null result -> empty", D.extract_review_text('{"result":null}')[0], "")

# ═══════════════════════════════════════════════════════════════════════════
print("\n═══ NO VERDICT is an infra failure — never a FAIL, never a round ═══")

rec = Recorder()
out = run_reviewer(rec, [(None, None, "\n", {"subtype": "success", "is_error": False})])
check("all-empty -> returns 'no-verdict'", out, "no-verdict")
check("all-empty -> retried to exhaustion", rec.attempts, 1 + len(D.REVIEW_RETRY_BACKOFF_S))
check("all-empty -> backed off between attempts", rec.sleeps, D.REVIEW_RETRY_BACKOFF_S)
check_true("all-empty -> parks (PARK_MARKER)", f"[{D.PARK_MARKER}]" in joined(rec))
check_true("all-empty -> marked INCONCLUSIVE", D.INCONCLUSIVE_MARKER in joined(rec))
# The round cap is the whole point: get_review_round() only scans ROUND_MARKER.
check_true("all-empty -> does NOT consume a round (no ROUND_MARKER)",
           D.ROUND_MARKER not in joined(rec))
check("all-empty -> never pings the founder", rec.mentions, [])
check("all-empty -> does NOT move to 'to fix'", rec.statuses, [])
check("all-empty -> still founder-taggable", rec.tags, [D.FOUNDER_TAG])
check_true("all-empty -> says infra, not defect", "INFRA" in joined(rec).upper()
           and "NOT a defect" in joined(rec))
check_true("all-empty -> reports the stdout size", "stdout 1 chars" in joined(rec))
restore()

# The regression that mattered most: at the round cap, a no-verdict must STILL not
# park in 'to fix' or email the founder "please intervene".
rec = Recorder()
out = run_reviewer(rec, [(None, None, "", {})], round_n=D.MAX_REVIEW_ROUNDS)
check("no-verdict AT cap -> still 'no-verdict'", out, "no-verdict")
check("no-verdict AT cap -> no 'to fix'", rec.statuses, [])
check("no-verdict AT cap -> no founder ping", rec.mentions, [])
check_true("no-verdict AT cap -> no ROUND_MARKER", D.ROUND_MARKER not in joined(rec))
restore()

# ═══════════════════════════════════════════════════════════════════════════
print("\n═══ the retry must actually rescue a flaky reviewer ═══")

rec = Recorder()
out = run_reviewer(rec, [(None, None, "\n", {}), ("PASS", "", "VERDICT: PASS", {})])
check("empty then PASS -> 'pass'", out, "pass")
check("empty then PASS -> stopped after 2 attempts", rec.attempts, 2)
check("empty then PASS -> advanced to final review", rec.statuses, [D.FINAL_REVIEW_STATUS])
check("empty then PASS -> no founder ping", rec.mentions, [])
check_true("empty then PASS -> counts its round", f"[{D.ROUND_MARKER}:1]" in joined(rec))
restore()

rec = Recorder()
out = run_reviewer(rec, [(None, None, "", {}), (None, None, "", {}),
                         ("FAIL", "a real defect", "VERDICT: FAIL — a real defect", {})])
check("empty×2 then FAIL -> 'fail'", out, "fail")
check("empty×2 then FAIL -> used all 3 attempts", rec.attempts, 3)
check_true("empty×2 then FAIL -> keeps the defect detail", "a real defect" in joined(rec))
restore()

# ═══════════════════════════════════════════════════════════════════════════
print("\n═══ real verdicts must be unaffected (no first-attempt retry) ═══")

rec = Recorder()
out = run_reviewer(rec, [("PASS", "", "VERDICT: PASS", {})])
check("PASS -> 'pass'", out, "pass")
check("PASS -> one attempt only", rec.attempts, 1)
check("PASS -> no backoff", rec.sleeps, [])
check("PASS -> final review", rec.statuses, [D.FINAL_REVIEW_STATUS])
restore()

rec = Recorder()
out = run_reviewer(rec, [("FAIL", "broken thing", "VERDICT: FAIL — broken thing", {})])
check("FAIL -> 'fail'", out, "fail")
check("FAIL -> one attempt only", rec.attempts, 1)
check("FAIL -> to fix", rec.statuses, [D.TOFIX_STATUS])
check("FAIL -> no founder ping below cap", rec.mentions, [])
check_true("FAIL -> consumes a round", f"[{D.ROUND_MARKER}:1]" in joined(rec))
restore()

# A genuine FAIL at the cap SHOULD still park and escalate — the fix must not
# weaken the real defect path.
rec = Recorder()
out = run_reviewer(rec, [("FAIL", "still broken", "VERDICT: FAIL — still broken", {})],
                   round_n=D.MAX_REVIEW_ROUNDS)
check("FAIL at cap -> 'parked'", out, "parked")
check("FAIL at cap -> to fix", rec.statuses, [D.TOFIX_STATUS])
check("FAIL at cap -> DOES ping the founder", len(rec.mentions), 1)
check_true("FAIL at cap -> parks", f"[{D.PARK_MARKER}]" in joined(rec))
restore()

# A reviewer-emitted INCONCLUSIVE keeps its own path (parks, pings, no round).
rec = Recorder()
out = run_reviewer(rec, [("INCONCLUSIVE", "ssh denied",
                          "VERDICT: INCONCLUSIVE — ssh denied", {})])
check("INCONCLUSIVE -> 'inconclusive'", out, "inconclusive")
check("INCONCLUSIVE -> one attempt only", rec.attempts, 1)
check("INCONCLUSIVE -> pings the founder", len(rec.mentions), 1)
check_true("INCONCLUSIVE -> no ROUND_MARKER", D.ROUND_MARKER not in joined(rec))
restore()

# ═══════════════════════════════════════════════════════════════════════════
print("\n═══ timeouts: left in review, never scored as a defect ═══")

rec = Recorder()
out = run_reviewer(rec, ["TIMEOUT"])
check("all timeouts -> 'timeout'", out, "timeout")
check("all timeouts -> retried", rec.attempts, 1 + len(D.REVIEW_RETRY_BACKOFF_S))
check("all timeouts -> no status change (stays in review)", rec.statuses, [])
check("all timeouts -> no founder ping", rec.mentions, [])
check("all timeouts -> no park", rec.tags, [])
check_true("all timeouts -> no ROUND_MARKER", D.ROUND_MARKER not in joined(rec))
restore()

rec = Recorder()
out = run_reviewer(rec, ["TIMEOUT", ("PASS", "", "VERDICT: PASS", {})])
check("timeout then PASS -> 'pass'", out, "pass")
check("timeout then PASS -> final review", rec.statuses, [D.FINAL_REVIEW_STATUS])
restore()

# A timeout mixed with an empty run is NOT all-timeout, so it parks as INCONCLUSIVE
# rather than being left to be re-picked forever.
rec = Recorder()
out = run_reviewer(rec, ["TIMEOUT", (None, None, "", {}), "TIMEOUT"])
check("timeout + empty -> parks as no-verdict", out, "no-verdict")
check_true("timeout + empty -> parks", f"[{D.PARK_MARKER}]" in joined(rec))
check("timeout + empty -> no founder ping", rec.mentions, [])
restore()

# ═══════════════════════════════════════════════════════════════════════════
print("\n═══ the reviewer must ask for JSON (else the verdict can be lost) ═══")
import inspect  # noqa: E402

src = inspect.getsource(D.launch_reviewer)
check_true("launch_reviewer requests --output-format json",
           '"--output-format", "json"' in src)
check_true("launch_reviewer no longer requests text output",
           '"--output-format", "text"' not in src)

print(f"\n{'═' * 60}")
print(f"PASS={PASS}  FAIL={FAIL}")
if FAILED:
    print("\nFailed fixtures:")
    for f in FAILED:
        print(f"  - {f}")
    sys.exit(1)
print("All review-verdict fixtures behave.")
sys.exit(0)
