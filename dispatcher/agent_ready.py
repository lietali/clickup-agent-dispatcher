#!/usr/bin/env python3
"""
agent_ready.py — mark/unmark a ClickUp task as dispatcher-eligible.

The dispatcher only picks tasks carrying the "agent-ready" tag (in addition to being
open + hat-assigned). Merely assigning a task is NOT enough — a human flips this tag
to opt a specific task into autonomous work.

Usage:
  agent_ready.py ready   <task_id>     # add the 'agent-ready' tag
  agent_ready.py unready <task_id>     # remove it
  agent_ready.py list                  # show all tasks currently agent-ready

Reuses clickup-setup/.env for the token (never committed).
"""
import os
import sys

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
CLICKUP_SETUP = os.path.dirname(HERE)


def _load_env(path=os.path.join(CLICKUP_SETUP, ".env")):
    if not os.path.exists(path):
        return
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


_load_env()
TOKEN = os.environ.get("CLICKUP_API_TOKEN")
API_BASE = "https://api.clickup.com/api/v2"
SPACE_ID = os.environ.get("CLICKUP_SPACE_ID", "90125989620")
HEADERS = {"Authorization": TOKEN or "", "Content-Type": "application/json"}
TAG = "agent-ready"


def _die(msg):
    print(f"❌ {msg}", file=sys.stderr)
    sys.exit(1)


def ready(task_id):
    r = requests.post(f"{API_BASE}/task/{task_id}/tag/{TAG}", headers=HEADERS, timeout=15)
    if r.status_code == 200:
        print(f"✅ task {task_id} marked '{TAG}' — dispatcher-eligible.")
    else:
        _die(f"failed to add tag ({r.status_code}): {r.text}")


def unready(task_id):
    r = requests.delete(f"{API_BASE}/task/{task_id}/tag/{TAG}", headers=HEADERS, timeout=15)
    if r.status_code == 200:
        print(f"✅ task {task_id} cleared '{TAG}' — no longer dispatcher-eligible.")
    else:
        _die(f"failed to remove tag ({r.status_code}): {r.text}")


def list_ready():
    r = requests.get(f"{API_BASE}/space/{SPACE_ID}/list", headers=HEADERS, timeout=15)
    if r.status_code != 200:
        _die(f"failed to list lists ({r.status_code})")
    found = 0
    for l in r.json().get("lists", []):
        tr = requests.get(f"{API_BASE}/list/{l['id']}/task?include_closed=false",
                          headers=HEADERS, timeout=15)
        if tr.status_code != 200:
            continue
        for t in tr.json().get("tasks", []):
            if TAG in {tag.get("name", "").lower() for tag in t.get("tags", [])}:
                found += 1
                st = t.get("status", {}).get("status", "?")
                print(f"[{t['id']}] ({st}) {t['name']}")
    if not found:
        print(f"(no tasks currently tagged '{TAG}')")


def main():
    if not TOKEN:
        _die("CLICKUP_API_TOKEN missing (clickup-setup/.env).")
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    cmd = sys.argv[1]
    if cmd == "ready" and len(sys.argv) == 3:
        ready(sys.argv[2])
    elif cmd == "unready" and len(sys.argv) == 3:
        unready(sys.argv[2])
    elif cmd == "list":
        list_ready()
    else:
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    main()
