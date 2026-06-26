import os
#!/usr/bin/env python3
"""Quick script to check what statuses exist in ClickUp lists."""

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

def get_list_details(list_id):
    resp = requests.get(f"{API_BASE}/list/{list_id}", headers=HEADERS)
    if resp.status_code == 200:
        return resp.json()
    return None

list_names = ["ScepterIQ App", "WS-Bridge Server", "Bugs", "Feature Requests"]

for list_name in list_names:
    list_id = get_list_id(list_name)
    if list_id:
        print(f"\n{'='*60}")
        print(f"List: {list_name} (ID: {list_id})")
        print(f"{'='*60}")
        
        details = get_list_details(list_id)
        if details:
            statuses = details.get('statuses', [])
            print(f"\nAvailable Statuses:")
            for status in statuses:
                print(f"  - {status['status']} (type: {status['type']}, color: {status.get('color', 'N/A')})")
