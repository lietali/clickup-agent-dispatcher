import os
#!/usr/bin/env python3
"""Debug script to see all tasks and their statuses."""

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

list_names = ["ScepterIQ App", "WS-Bridge Server", "Bugs", "Feature Requests"]

print("\n" + "="*80)
print("ALL TASKS IN SCEPTERIQ PROJECT")
print("="*80 + "\n")

for list_name in list_names:
    list_id = get_list_id(list_name)
    if list_id:
        print(f"\n{'='*80}")
        print(f"List: {list_name}")
        print(f"{'='*80}")
        
        resp = requests.get(
            f"{API_BASE}/list/{list_id}/task",
            headers=HEADERS,
            params={"archived": "false"}
        )
        
        if resp.status_code == 200:
            all_tasks = resp.json().get('tasks', [])
            print(f"Total tasks: {len(all_tasks)}\n")
            
            for task in all_tasks:
                status = task.get('status', {})
                status_name = status.get('status', 'N/A')
                status_type = status.get('type', 'N/A')
                
                tags = [tag['name'] for tag in task.get('tags', [])]
                tags_str = f"[{', '.join(tags)}]" if tags else "[]"
                
                print(f"ID: {task['id']}")
                print(f"  Name: {task['name']}")
                print(f"  Status: {status_name} (type: {status_type})")
                print(f"  Tags: {tags_str}")
                print(f"  URL: {task['url']}")
                print()
        else:
            print(f"Error fetching tasks: {resp.status_code}\n")

print("\n" + "="*80)
