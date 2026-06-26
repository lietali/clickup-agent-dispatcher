import os
#!/usr/bin/env python3
"""Find all tasks in ScepterIQ space including archived ones."""

import requests
import json

TOKEN = os.environ.get("CLICKUP_API_TOKEN", "")  # legacy util: export CLICKUP_API_TOKEN or see clickup-setup/.env
API_BASE = "https://api.clickup.com/api/v2"
SPACE_ID = "90125989620"
HEADERS = {"Authorization": TOKEN, "Content-Type": "application/json"}

print("\n" + "="*80)
print("SEARCHING FOR ALL TASKS IN SCEPTERIQ SPACE")
print("="*80 + "\n")

# Get all lists in the space
resp = requests.get(f"{API_BASE}/space/{SPACE_ID}/list", headers=HEADERS)
if resp.status_code == 200:
    lists = resp.json().get('lists', [])
    print(f"Found {len(lists)} list(s) in ScepterIQ space\n")
    
    for list_obj in lists:
        print(f"\n{'='*80}")
        print(f"List: {list_obj['name']} (ID: {list_obj['id']})")
        print(f"{'='*80}")
        
        # Get list details including statuses
        resp_detail = requests.get(f"{API_BASE}/list/{list_obj['id']}", headers=HEADERS)
        if resp_detail.status_code == 200:
            list_detail = resp_detail.json()
            statuses = list_detail.get('statuses', [])
            print("Available statuses:")
            for s in statuses:
                print(f"  - {s['status']} (type: {s['type']}, color: {s.get('color', 'N/A')})")
        
        # Try getting ALL tasks (including archived)
        print("\nFetching ALL tasks (including archived)...")
        resp_tasks = requests.get(
            f"{API_BASE}/list/{list_obj['id']}/task",
            headers=HEADERS,
            params={
                "archived": "true",
                "include_closed": "true"
            }
        )
        
        if resp_tasks.status_code == 200:
            all_tasks = resp_tasks.json().get('tasks', [])
            print(f"Total tasks found: {len(all_tasks)}")
            
            # Group by status
            status_counts = {}
            for task in all_tasks:
                status_name = task['status']['status']
                if status_name not in status_counts:
                    status_counts[status_name] = []
                status_counts[status_name].append(task)
            
            print("\nTasks by status:")
            for status_name, tasks in status_counts.items():
                print(f"\n  [{status_name}]: {len(tasks)} task(s)")
                for task in tasks:
                    print(f"    - [{task['id']}] {task['name']}")
                    print(f"      URL: {task['url']}")
                    print(f"      Archived: {task.get('archived', False)}")
        else:
            print(f"Error fetching tasks: {resp_tasks.status_code} - {resp_tasks.text}")
else:
    print(f"Error: {resp.status_code} - {resp.text}")

print("\n" + "="*80)
