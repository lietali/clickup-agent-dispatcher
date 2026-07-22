#!/usr/bin/env bash
# apply-permissions.sh — FOUNDER runs this to apply the agent-autonomy ALLOW-list to
# the shared INTERACTIVE Claude settings. An AGENT cannot do this itself (the
# self-modification guard blocks an agent from widening its own permission surface —
# that guard is intentional). It writes to:
#   /opt/data/.claude/settings.json        (active for HOME=/opt/data)
#   /opt/data/home/.claude/settings.json   (the other launcher HOME)
#
# SCOPE (important — fixed after Atlas review 869e7bah9):
#   Interactive sessions (founder terminal + hats working normally) are HUMAN-
#   SUPERVISED and must NOT be mechanically blocked. So this ONLY sets a friction-
#   removing allow-list. It carries NO deny[] and NO agent-guard hook. It also
#   ACTIVELY REMOVES any agent-guard PreToolUse hook + irreversible-op deny[] that an
#   earlier version of this script leaked into these files, so re-running self-heals.
#
#   The irreversible-op guard (deny-list + agent-guard.sh) lives ONLY in the HEADLESS
#   path: dispatcher.py launches high-risk hats with `claude -p --settings
#   settings.high-risk.json`. Enforcement applies to dispatcher runs only.
#
# Backs up each file first and validates JSON after. Idempotent.
# Run:  bash apply-permissions.sh          (from clickup-setup/dispatcher/)
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BLOCK="$HERE/settings-permissions.block.json"
GUARD="$HERE/agent-guard.sh"
PY="/opt/data/.claude/venv/bin/python"
[ -x "$PY" ] || PY="python3"
TS="$(date +%Y%m%d-%H%M%S)"

for target in /opt/data/.claude/settings.json /opt/data/home/.claude/settings.json; do
  [ -f "$target" ] || { echo "skip (absent): $target"; continue; }
  cp -a "$target" "$target.bak.$TS"
  GUARD="$GUARD" "$PY" - "$target" "$BLOCK" <<'PYEOF'
import json, os, sys
target, block = sys.argv[1], sys.argv[2]
guard = os.environ["GUARD"]
d = json.load(open(target))
b = json.load(open(block))

# 1. Interactive gets ONLY the allow-list (no deny — human-supervised).
d["permissions"] = b["permissions"]          # allow-only block; replace wholesale

# 2. Self-heal: strip any agent-guard PreToolUse hook a prior run leaked here.
removed = 0
hooks = d.get("hooks", {})
pt = hooks.get("PreToolUse", [])
new_pt = []
for grp in pt:
    kept = [h for h in grp.get("hooks", []) if guard not in h.get("command", "")]
    removed += len(grp.get("hooks", [])) - len(kept)
    if kept:
        grp = dict(grp); grp["hooks"] = kept
        new_pt.append(grp)
if new_pt:
    hooks["PreToolUse"] = new_pt
else:
    hooks.pop("PreToolUse", None)
if hooks:
    d["hooks"] = hooks
else:
    d.pop("hooks", None)

json.dump(d, open(target, "w"), indent=2)
json.load(open(target))                        # validate round-trip
print(f"✓ {target}: allow={len(d['permissions']['allow'])} "
      f"deny={len(d['permissions'].get('deny',[]))} "
      f"agent-guard-hooks-removed={removed}")
PYEOF
  echo "  backup: $target.bak.$TS"
done
echo ""
echo "Done. Interactive Bash is unblocked (allow-list only; no deny, no guard hook)."
echo "Restart any running hat session for the change to take effect."
echo ""
echo "Headless enforcement is unchanged: the dispatcher launches high-risk hats with"
echo "  claude -p --settings $HERE/settings.high-risk.json"
echo "so the deny-list + agent-guard hook apply to dispatcher runs only."
echo "To EXECUTE a greenlit irreversible prod op interactively, launch that ONE step with:"
echo "  claude --settings $HERE/settings.prod-exec.json ..."
