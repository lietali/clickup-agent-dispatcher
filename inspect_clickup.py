import os
import requests
import json

TOKEN = os.environ.get("CLICKUP_API_TOKEN", "")  # legacy util: export CLICKUP_API_TOKEN or see clickup-setup/.env
API_BASE = "https://api.clickup.com/api/v2"
SPACE_ID = "90125989620"
HEADERS = {"Authorization": TOKEN, "Content-Type": "application/json"}

def get_all_lists():
    resp = requests.get(f"{API_BASE}/space/{SPACE_ID}/list", headers=HEADERS)
    if resp.status_code == 200:
        return resp.json().get('lists', [])
    return []

def main():
    print("🔎 Inspecting ALL Lists in Space...")
    lists = get_all_lists()
    print(f"Found {len(lists)} lists.")
    
    for l in lists:
        print(f"\n📁 List: {l['name']} (ID: {l['id']})")
        
        # Get tasks with NO filter (include archived just in case)
        resp = requests.get(f"{API_BASE}/list/{l['id']}/task?include_closed=true", headers=HEADERS)
        if resp.status_code == 200:
            tasks = resp.json().get('tasks', [])
            print(f"   Found {len(tasks)} tasks.")
            for t in tasks:
                tags = [tag['name'] for tag in t['tags']]
                status = t['status']['status']
                assignees = [u['username'] for u in t['assignees']]
                print(f"   - [{t['id']}] {t['name']}")
                print(f"     Status: '{status}' | Tags: {tags} | Assigned: {assignees}")
        else:
            print(f"❌ Error getting tasks: {resp.text}")

if __name__ == "__main__":
    main()
