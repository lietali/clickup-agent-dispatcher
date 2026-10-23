#!/usr/bin/env python3
"""test_self_review.py — fixtures for the copy-hat self-review step (2026-10-17).

RUN THIS AFTER ANY EDIT TO self_review_and_fix / _self_reviewed / launch_hat / _hat_cmd:
    /opt/data/.claude/venv/bin/python clickup-setup/dispatcher/test_self_review.py

Exit 0 = all fixtures behave. Exit 1 = at least one regression.

WHAT IS BEING PROTECTED:
- Marcus writes on GPT-5.6 Luna; every other hat stays on WORKER_MODEL.
- After a copy hat's FIRST DONE, the writer model reviews its own work with the Atlas
  prompt (read-only) and gets ONE fix pass on FAIL, then the task goes to Atlas.
- The self-review must never: run twice, run on a fix round, consume an Atlas round
  (no ROUND_MARKER), block routing, or strand a finished task on an error/timeout.
"""
import contextlib
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("CLICKUP_API_TOKEN", "test-token-not-used")

import dispatcher as D  # noqa: E402

PASS = FAIL = 0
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


class Rec:
    def __init__(self):
        self.comments, self.statuses, self.tags, self.mentions = [], [], [], []
        self.review_cmds, self.fix_cmds, self.self_review_calls = [], [], []


class Proc:
    def __init__(self, stdout="", returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, "", returncode


@contextlib.contextmanager
def fake_worktree(repo_dir, task_id):
    yield "/tmp/fake-wt"


_NAMES = ("add_comment", "set_status", "add_tag", "add_mention", "log_line", "get_comments",
          "get_review_round", "build_review_prompt", "build_prompt", "_review_attempt",
          "_run_hat_proc", "isolated_worktree", "resolve_repo_dir", "_detect_artifact",
          "self_review_and_fix", "_self_reviewed")
_ORIG = {n: getattr(D, n) for n in _NAMES}
_ORIG_RUN = subprocess.run


def restore():
    for n, fn in _ORIG.items():
        setattr(D, n, fn)
    subprocess.run = _ORIG_RUN


def install(rec, review_spec=("PASS", "", "VERDICT: PASS"), fix_spec=None, comments=None):
    """review_spec: (verdict, detail, text) or "TIMEOUT" or "RAISE".
    fix_spec: Proc for the fix pass, or "TIMEOUT"."""
    D.add_comment = lambda tid, text, hat_name=None: rec.comments.append(text)
    D.set_status = lambda tid, s: rec.statuses.append(s)
    D.add_tag = lambda tid, t: rec.tags.append(t)
    D.add_mention = lambda tid, t, user_id=None: rec.mentions.append(t)
    D.log_line = lambda m: None
    D.get_comments = lambda tid: comments or []
    D.get_review_round = lambda tid: 0
    D.build_review_prompt = lambda task, n: "REVIEW-PROMPT"
    D.build_prompt = lambda task, hat: "HAT-PROMPT"
    D.isolated_worktree = fake_worktree
    D.resolve_repo_dir = lambda task, hat: "/tmp/repo"
    D._detect_artifact = lambda d, wt: None

    def fake_review(cmd, repo_dir, task_id, timeout_s, env):
        rec.review_cmds.append(cmd)
        if review_spec == "TIMEOUT":
            raise subprocess.TimeoutExpired(cmd="claude", timeout=timeout_s)
        if review_spec == "RAISE":
            raise RuntimeError("boom")
        v, det, text = review_spec
        return v, det, text, "", Proc(), {}
    D._review_attempt = fake_review

    def fake_fix(cmd, wt, timeout_s, env):
        rec.fix_cmds.append(cmd)
        if fix_spec == "TIMEOUT":
            raise subprocess.TimeoutExpired(cmd="claude", timeout=timeout_s)
        return fix_spec or Proc("fixed\nRESULT: DONE")
    D._run_hat_proc = fake_fix


TASK = {"id": "TASKID", "name": "[Marcus] rewrite posts", "description": "ACs"}


def joined(rec):
    return "\n".join(rec.comments)


def arg(cmd, flag):
    return cmd[cmd.index(flag) + 1]


# ═══════════════════════════════════════════════════════════════════════════
print("═══ per-hat writer model ═══")
check("marcus writes on Luna", D.worker_model_for("marcus"), "gpt-5.6-luna")
for h in ("sarah", "iris", "mark", "leo", "quinn", "dianne", "vera"):
    check(f"{h} stays on WORKER_MODEL", D.worker_model_for(h), D.WORKER_MODEL)
check("_hat_cmd(marcus) passes Luna", arg(D._hat_cmd("marcus", "p"), "--model"), "gpt-5.6-luna")
check("_hat_cmd(leo) passes WORKER_MODEL", arg(D._hat_cmd("leo", "p"), "--model"), D.WORKER_MODEL)
check("_hat_cmd keeps text output for hats", arg(D._hat_cmd("marcus", "p"), "--output-format"), "text")
check("self-review only for marcus", D.SELF_REVIEW_HATS, {"marcus"})

# ═══════════════════════════════════════════════════════════════════════════
print("\n═══ self_review_and_fix: PASS / no verdict hand straight to Atlas ═══")
rec = Rec()
install(rec, ("PASS", "", "VERDICT: PASS"))
out = D.self_review_and_fix(TASK, "marcus", "/tmp/repo", 600)
check("PASS -> label", out, "self-review PASS -> Atlas")
check("PASS -> no fix pass", rec.fix_cmds, [])
check("PASS -> one comment", len(rec.comments), 1)
check_true("PASS -> marker written", f"[{D.SELF_REVIEW_MARKER}:1]" in joined(rec))
check_true("PASS -> no Atlas round consumed", D.ROUND_MARKER not in joined(rec))
check("PASS -> no status change here", rec.statuses, [])
cmd = rec.review_cmds[0]
check("review runs on the WRITER model", arg(cmd, "--model"), "gpt-5.6-luna")
check("review uses the Atlas system prompt", arg(cmd, "--append-system-prompt-file"), D.ATLAS_PROMPT_FILE)
check("review is read-only settings", arg(cmd, "--settings"), D.READONLY_SETTINGS)
check_true("review cannot Write/Edit", {"Write", "Edit", "MultiEdit"} <= set(cmd))
check("review asks for json", arg(cmd, "--output-format"), "json")
restore()

rec = Rec()
install(rec, (None, None, ""))
out = D.self_review_and_fix(TASK, "marcus", "/tmp/repo", 600)
check("no verdict -> handed to Atlas", out, "self-review no-verdict -> Atlas")
check("no verdict -> no fix pass", rec.fix_cmds, [])
check_true("no verdict -> marker written (never retried)", D.SELF_REVIEW_MARKER in joined(rec))
check("no verdict -> no founder ping", rec.mentions, [])
restore()

rec = Rec()
install(rec, ("INCONCLUSIVE", "cannot see ref", "VERDICT: INCONCLUSIVE — cannot see ref"))
out = D.self_review_and_fix(TASK, "marcus", "/tmp/repo", 600)
check("INCONCLUSIVE -> handed to Atlas, no fix", (out, rec.fix_cmds),
      ("self-review INCONCLUSIVE -> Atlas", []))
restore()

rec = Rec()
install(rec, "TIMEOUT")
out = D.self_review_and_fix(TASK, "marcus", "/tmp/repo", 600)
check("review timeout -> treated as no verdict", out, "self-review no-verdict -> Atlas")
check("review timeout -> no fix pass", rec.fix_cmds, [])
restore()

# ═══════════════════════════════════════════════════════════════════════════
print("\n═══ self_review_and_fix: FAIL gets exactly one fix pass ═══")
rec = Rec()
install(rec, ("FAIL", "892 words, under 900", "findings...\nVERDICT: FAIL — 892 words, under 900"))
out = D.self_review_and_fix(TASK, "marcus", "/tmp/repo", 600)
check("FAIL -> label", out, "self-review FAIL -> fix pass RESULT=DONE -> Atlas")
check("FAIL -> exactly one fix pass", len(rec.fix_cmds), 1)
check("FAIL -> fix pass on the writer model", arg(rec.fix_cmds[0], "--model"), "gpt-5.6-luna")
check_true("FAIL -> fix prompt carries the preamble", D.SELF_FIX_PREAMBLE in rec.fix_cmds[0][2])
check_true("FAIL -> findings posted to the thread", "892 words" in joined(rec))
check_true("FAIL -> marker written", f"[{D.SELF_REVIEW_MARKER}:1]" in joined(rec))
check_true("FAIL -> no Atlas round consumed", D.ROUND_MARKER not in joined(rec))
check("FAIL -> no park / founder ping", (rec.tags, rec.mentions), ([], []))
check("FAIL -> no status change here", rec.statuses, [])
restore()

rec = Rec()
install(rec, ("FAIL", "x", "VERDICT: FAIL — x"), fix_spec="TIMEOUT")
out = D.self_review_and_fix(TASK, "marcus", "/tmp/repo", 600)
check("fix timeout -> handed to Atlas", out, "self-review fix pass timeout -> Atlas")
restore()

rec = Rec()
install(rec, ("FAIL", "x", "VERDICT: FAIL — x"), fix_spec=Proc("oops", returncode=1))
out = D.self_review_and_fix(TASK, "marcus", "/tmp/repo", 600)
check("fix crash -> still handed to Atlas", out, "self-review FAIL -> fix pass RESULT=MISSING -> Atlas")
restore()

rec = Rec()
install(rec, "RAISE")
out = D.self_review_and_fix(TASK, "marcus", "/tmp/repo", 600)
check_true("unexpected error -> never raises, hands to Atlas", out.startswith("self-review error"))
check_true("unexpected error -> marker written", D.SELF_REVIEW_MARKER in joined(rec))
restore()

# ═══════════════════════════════════════════════════════════════════════════
print("\n═══ _self_reviewed: once per task, fail-closed ═══")
D.get_comments = lambda tid: []
check("no comments -> not reviewed", D._self_reviewed("T"), False)
D.get_comments = lambda tid: [{"comment_text": f"🪞 ... [{D.SELF_REVIEW_MARKER}:1]"}]
check("marker present -> reviewed", D._self_reviewed("T"), True)
D.get_comments = lambda tid: [{"comment_text": f"prose that names {D.SELF_REVIEW_MARKER} unbracketed"}]
check("unbracketed mention -> not a marker", D._self_reviewed("T"), False)


def boom(tid):
    raise RuntimeError("clickup down")


D.get_comments = boom
check("comments unreadable -> fail closed (True)", D._self_reviewed("T"), True)
restore()

# ═══════════════════════════════════════════════════════════════════════════
print("\n═══ launch_hat wiring ═══")


def run_launch(hat, stdout, already_reviewed=False, returncode=0):
    rec = Rec()
    install(rec)
    D._self_reviewed = lambda tid: already_reviewed
    D.self_review_and_fix = lambda task, h, d, t: rec.self_review_calls.append(h) or "stub"
    subprocess.run = lambda *a, **k: Proc(stdout, returncode)
    out = D.launch_hat(dict(TASK), hat, 600, live=True)
    restore()
    return rec, out


rec, out = run_launch("marcus", "wrote 4 posts\nRESULT: DONE")
check("marcus DONE -> self-review runs once", rec.self_review_calls, ["marcus"])
check("marcus DONE -> then review", rec.statuses, ["in progress", D.REVIEW_STATUS])

rec, out = run_launch("marcus", "fixed\nRESULT: DONE", already_reviewed=True)
check("marcus fix round -> no second self-review", rec.self_review_calls, [])
check("marcus fix round -> still to review", rec.statuses[-1], D.REVIEW_STATUS)

rec, out = run_launch("sarah", "done\nRESULT: DONE")
check("other hats -> no self-review", rec.self_review_calls, [])

rec, out = run_launch("marcus", "cannot push\nRESULT: BLOCKED no access")
check("marcus BLOCKED -> no self-review", rec.self_review_calls, [])
check("marcus BLOCKED -> to fix", rec.statuses[-1], D.TOFIX_STATUS)

rec, out = run_launch("marcus", "nothing to do\nRESULT: NOOP already shipped")
check("marcus NOOP -> no self-review", rec.self_review_calls, [])

print(f"\n{'═' * 60}")
print(f"PASS={PASS}  FAIL={FAIL}")
if FAILED:
    print("\nFailed fixtures:")
    for f in FAILED:
        print(f"  - {f}")
    sys.exit(1)
print("All self-review fixtures behave.")
sys.exit(0)
