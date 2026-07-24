#!/usr/bin/env python3
"""
clickup_mention.py — shared helper to post a REAL structured @-mention comment.

WHY THIS EXISTS (the defect it fixes):
    Every comment path in this repo used to post {"comment_text": "...@Ali..."}.
    In that plain-text form an "@Ali" is just characters — ClickUp does NOT resolve
    it to a user, notifies nobody, and sends NO email. That silently broke the triage
    safety design (watcher/Atlas files a high-blast-radius task, holds the
    `agent-ready` tag, and "@founders" the human — who never actually got pinged).

WHAT MAKES A MENTION REAL:
    ClickUp only fires its notification pipeline (in-app + email) for a comment posted
    as a STRUCTURED `comment` array containing a `type:tag` block that references the
    mentioned user's NUMERIC id. That is what renders as a real tagged user in the UI
    and triggers the notification. This module builds exactly that payload.

    POST /api/v2/task/{task_id}/comment
    {
      "comment": [
        {"type": "tag",  "user": {"id": <numeric_user_id>}},
        {"type": "text", "text": " <message>"}
      ],
      "notify_all": false
    }

FOUNDER-SIDE DEPENDENCY (CANNOT be fixed in code — document + tell the founder):
    ClickUp only EMAILS a mention if the mentioned user has email-on-mention ENABLED
    in Settings → Notifications. If that toggle is off, NO code change delivers an
    email. An API 200 is therefore NOT proof of delivery — the only proof that counts
    is the founder actually RECEIVING the email.

CONFIG:
    The founder's ClickUp user id is read from the CLICKUP_FOUNDER_USER_ID env var
    (set it in the gitignored clickup-setup/.env), falling back to the confirmed
    live id 123456789 (Ali) so existing deployments keep working. Never hardcode a
    literal at the call sites — always go through founder_user_id().
"""

import os
import re

# Confirmed live via GET /api/v2/user (Ali, founder@example.com). Kept only as a
# fallback default; the real source of truth is the CLICKUP_FOUNDER_USER_ID env var.
_DEFAULT_FOUNDER_USER_ID = 123456789

# --- Hat attribution prefix (task 869e916fm) -------------------------------------
# All hats + Atlas + the orchestrator now post to ClickUp via the SHARED Hermes bot
# account (task 869e87619), so every comment shows author "Hermes" and the founder
# can't tell which hat did what. Fix: auto-prepend "[<hat>] " to every comment. The
# dispatcher sets HAT_NAME when it launches a hat (or "atlas" for the reviewer); the
# comment paths read it here and prepend. Relying on the model to remember a prefix
# every time is fragile — this guarantees attribution at the tooling layer.
_TAG_RE = re.compile(r"^\s*\[[^\]]+\]")   # already-tagged? (starts with "[something]")


def hat_tag():
    """Return the attribution tag for the current run, e.g. "[quinn]" / "[atlas]".

    Source: the HAT_NAME env var the dispatcher sets per launch. Returns "" when unset
    (a human running the CLI directly) so nothing is prefixed in that case — no bogus
    tag on interactive use, and dispatcher system comments stay clean."""
    name = (os.environ.get("HAT_NAME") or "").strip().lower()
    return f"[{name}]" if name else ""


def apply_hat_tag(text, name=None):
    """Prepend "[<hat>] " to `text` for founder attribution on the shared Hermes account.

    `name` explicitly sets the tag (used by the dispatcher's OWN posts, where HAT_NAME is
    not in its process env and concurrency makes mutating os.environ unsafe). When `name`
    is None, falls back to the HAT_NAME env var (the hat subprocess case).

    No-ops when: no tag resolves (neither `name` nor HAT_NAME), or `text` already starts
    with a "[...]" tag (so we never double-prefix an already-tagged or re-posted comment)."""
    if text is None:
        return text
    if name:
        tag = f"[{str(name).strip().lower()}]"
    else:
        tag = hat_tag()
    if not tag or _TAG_RE.match(text):
        return text
    return f"{tag} {text}"


def founder_user_id():
    """Numeric ClickUp user id for the founder (env-overridable, never hardcoded at
    the call site). Returns int. Falls back to the confirmed default if the env var
    is unset or non-numeric."""
    raw = os.environ.get("CLICKUP_FOUNDER_USER_ID")
    if raw:
        try:
            return int(str(raw).strip())
        except (TypeError, ValueError):
            pass
    return _DEFAULT_FOUNDER_USER_ID


def build_mention_payload(text, user_id=None, notify_all=False):
    """Build the ClickUp v2 structured-comment payload that renders `text` prefixed
    by a REAL @-mention of `user_id` (defaults to the founder). This is the payload
    that triggers ClickUp's notification pipeline (in-app + email) — unlike a plain
    {"comment_text": ...} body, in which an "@name" is inert text.

    Returns a dict ready to pass as the JSON body of
    POST /task/{task_id}/comment.
    """
    uid = int(user_id) if user_id is not None else founder_user_id()
    # Attribute to the posting hat on the shared Hermes account (no-op if HAT_NAME unset
    # or text already tagged), then keep a leading space so it renders "@Ali [hat] <text>".
    text = apply_hat_tag(text)
    body = text if text.startswith(" ") else " " + text
    return {
        "comment": [
            {"type": "tag", "user": {"id": uid}},
            {"type": "text", "text": body},
        ],
        "notify_all": bool(notify_all),
    }


def post_mention(api_base, headers, task_id, text, user_id=None,
                 notify_all=False, request_fn=None):
    """Post a real @-mention comment to a task.

    Reuses the caller's own HTTP layer when given: pass `request_fn` = a callable with
    the signature request_fn(method, url, **kwargs) (e.g. orchestrator.safe_request or
    dispatcher._req) so retry/timeout behaviour stays consistent with the rest of that
    module. Falls back to a plain `requests` POST if no request_fn is supplied.

    Returns the response object (or None on network failure), so callers can check
    status. NOTE: a 200 confirms ClickUp ACCEPTED the mention, not that an email was
    delivered — see the module docstring's founder-side dependency.
    """
    url = f"{api_base}/task/{task_id}/comment"
    payload = build_mention_payload(text, user_id=user_id, notify_all=notify_all)
    if request_fn is not None:
        return request_fn("POST", url, headers=headers, json=payload)
    import requests  # local import: only needed on the standalone fallback path
    try:
        return requests.request("POST", url, headers=headers, json=payload, timeout=15)
    except requests.exceptions.RequestException:
        return None
