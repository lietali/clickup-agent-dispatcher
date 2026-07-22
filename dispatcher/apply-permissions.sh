#!/usr/bin/env bash
# apply-permissions.sh — FOUNDER runs this to merge the agent-autonomy permissions
# block into the shared Claude settings. An AGENT cannot do this itself (the
# self-modification guard blocks an agent from widening its own permission surface —
# that guard is intentional). This script merges settings-permissions.block.json's
# `permissions` AND `hooks` (the PreToolUse agent-guard backstop) into:
#   /opt/data/.claude/settings.json        (active for HOME=/opt/data)
#   /opt/data/home/.claude/settings.json   (the other launcher HOME)
# It backs up each file first and validates JSON after. Idempotent (re-running just
# re-applies the same block).
#
# Run:  bash apply-permissions.sh          (from clickup-setup/dispatcher/)
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BLOCK="$HERE/settings-permissions.block.json"
PY="/opt/data/.claude/venv/bin/python"
[ -x "$PY" ] || PY="python3"
TS="$(date +%Y%m%d-%H%M%S)"

for target in /opt/data/.claude/settings.json /opt/data/home/.claude/settings.json; do
  [ -f "$target" ] || { echo "skip (absent): $target"; continue; }
  cp -a "$target" "$target.bak.$TS"
  "$PY" - "$target" "$BLOCK" <<'PYEOF'
import json, sys
target, block = sys.argv[1], sys.argv[2]
d = json.load(open(target))
b = json.load(open(block))
perms = b["permissions"]
d["permissions"] = perms          # replace wholesale (idempotent)
if "hooks" in b:                  # PreToolUse agent-guard backstop (catches raw-command phrasings globs miss)
    d["hooks"] = b["hooks"]
json.dump(d, open(target, "w"), indent=2)
json.load(open(target))           # validate round-trip
nhooks = len(b.get("hooks", {}).get("PreToolUse", []))
print(f"✓ applied to {target}: allow={len(perms['allow'])} deny={len(perms['deny'])} hookgroups={nhooks}")
PYEOF
  echo "  backup: $target.bak.$TS"
done
echo ""
echo "Done. Restart any running hat session for the new permissions to take effect."
echo "To EXECUTE a greenlit irreversible prod op, launch that one step with:"
echo "  claude --settings $HERE/settings.prod-exec.json ..."
