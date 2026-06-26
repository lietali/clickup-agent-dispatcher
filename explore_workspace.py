import os
#!/usr/bin/env python3
"""Script to explore all spaces, folders, and lists in the ClickUp workspace."""

import requests
import json

TOKEN = os.environ.get("CLICKUP_API_TOKEN", "")  # legacy util: export CLICKUP_API_TOKEN or see clickup-setup/.env
API_BASE = "https://api.clickup.com/api/v2"
HEADERS = {"Authorization": TOKEN, "Content-Type": "application/json"}

print("\n" + "="*80)
print("EXPLORING CLICKUP WORKSPACE")
print("="*80 + "\n")

# Get teams
print("Fetching teams...")
resp = requests.get(f"{API_BASE}/team", headers=HEADERS)
if resp.status_code == 200:
    teams = resp.json().get('teams', [])
    for team in teams:
        print(f"\nTeam: {team['name']} (ID: {team['id']})")
        
        # Get spaces for this team
        resp_spaces = requests.get(f"{API_BASE}/team/{team['id']}/space", headers=HEADERS)
        if resp_spaces.status_code == 200:
            spaces = resp_spaces.json().get('spaces', [])
            for space in spaces:
                print(f"  Space: {space['name']} (ID: {space['id']})")
                
                # Get folders
                resp_folders = requests.get(f"{API_BASE}/space/{space['id']}/folder", headers=HEADERS)
                if resp_folders.status_code == 200:
                    folders = resp_folders.json().get('folders', [])
                    for folder in folders:
                        print(f"    Folder: {folder['name']} (ID: {folder['id']})")
                        
                        # Get lists in folder
                        for list_obj in folder.get('lists', []):
                            print(f"      List: {list_obj['name']} (ID: {list_obj['id']})")
                
                # Get folderless lists
                resp_lists = requests.get(f"{API_BASE}/space/{space['id']}/list", headers=HEADERS)
                if resp_lists.status_code == 200:
                    lists = resp_lists.json().get('lists', [])
                    for list_obj in lists:
                        if not list_obj.get('folder'):
                            print(f"    List (no folder): {list_obj['name']} (ID: {list_obj['id']})")
                            
                            # Show statuses
                            resp_list_detail = requests.get(f"{API_BASE}/list/{list_obj['id']}", headers=HEADERS)
                            if resp_list_detail.status_code == 200:
                                list_detail = resp_list_detail.json()
                                statuses = list_detail.get('statuses', [])
                                status_names = [s['status'] for s in statuses]
                                print(f"        Statuses: {', '.join(status_names)}")
                                
                                # Count tasks
                                resp_tasks = requests.get(f"{API_BASE}/list/{list_obj['id']}/task", headers=HEADERS)
                                if resp_tasks.status_code == 200:
                                    task_count = len(resp_tasks.json().get('tasks', []))
                                    print(f"        Tasks: {task_count}")
                                    
                                    if task_count > 0:
                                        print("\n        === TASKS IN THIS LIST ===")
                                        for task in resp_tasks.json().get('tasks', []):
                                            print(f"        - [{task['id']}] {task['name']}")
                                            print(f"          Status: {task['status']['status']}")
                                            print(f"          URL: {task['url']}")
else:
    print(f"Error: {resp.status_code}")

print("\n" + "="*80)
