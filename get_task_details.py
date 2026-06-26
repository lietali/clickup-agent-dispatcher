import os
import requests
import sys
import json

TOKEN = os.environ.get("CLICKUP_API_TOKEN", "")  # legacy util: export CLICKUP_API_TOKEN or see clickup-setup/.env
API_BASE = "https://api.clickup.com/api/v2"
HEADERS = {"Authorization": TOKEN, "Content-Type": "application/json"}

def get_task_details(task_id):
    url = f"{API_BASE}/task/{task_id}"
    print(f"Fetching task {task_id}...")
    resp = requests.get(url, headers=HEADERS)
    
    if resp.status_code == 200:
        task = resp.json()
        print(f"Title: {task['name']}")
        print(f"Description:\n{task['description']}")
        return task
    else:
        print(f"❌ Error {resp.status_code}: {resp.text}")
        return None

if __name__ == "__main__":
    if len(sys.argv) > 1:
        get_task_details(sys.argv[1])
    else:
        print("Usage: python3 get_task_details.py <task_id>")
