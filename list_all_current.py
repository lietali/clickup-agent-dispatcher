import os
#!/usr/bin/env python3
"""Check all tasks in all statuses to find what we just created and what was there before."""

import requests
import json

TOKEN = os.environ.get("CLICKUP_API_TOKEN", "")  # legacy util: export CLICKUP_API_TOKEN or see clickup-setup/.env
API_BASE = "https://api.clickup.com/api/v2"
SPACE_ID = "90125989620"
HEADERS = {"Authorization": TOKEN, "Content-Type": "application/json"}

def get_list_id(list_name):
    resp = requests.get(f"{API_BASE}/space/{SPACE_ID}/list", headers=HEADERS)
    if resp.status_code == 200:
        for l in resp.json().get('lists', []):
            if l['name'].lower() == list_name.lower():
                return l['id']
    return None

list_names = ["ScepterIQ App", "WS-Bridge Server", "Bugs", "ScepterIQ Backlog"]

print("\n" + "="*80)
print("ALL TASKS (ALL STATUSES)")
print("="*80 + "\n")

for list_name in list_names:
    list_id = get_list_id(list_name)
    if not list_id:
        continue
    
    resp = requests.get(f"{API_BASE}/list/{list_id}/task", headers=HEADERS, params={"archived": "false", "include_closed": "true"})
    
    if resp.status_code == 200:
        all_tasks = resp.json().get('tasks', [])
        if len(all_tasks) > 0:
            print(f"\n{'='*80}")
            print(f"List: {list_name} - {len(all_tasks)} tasks")
            print(f"{'='*80}\n")
            
            for task in all_tasks:
                status = task['status']['status']
                print(f"[{task['id']}] {task['name']}")
                print(f"  Status: {status}")
                print(f"  URL: {task['url']}")
                print()
