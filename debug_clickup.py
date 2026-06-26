import os
import requests
import json

TOKEN = os.environ.get("CLICKUP_API_TOKEN", "")  # legacy util: export CLICKUP_API_TOKEN or see clickup-setup/.env
API_BASE = "https://api.clickup.com/api/v2"
HEADERS = {"Authorization": TOKEN, "Content-Type": "application/json"}

def get_teams():
    resp = requests.get(f"{API_BASE}/team", headers=HEADERS)
    if resp.status_code != 200:
        print(f"Error getting teams: {resp.text}")
        return []
    return resp.json().get("teams", [])

def get_spaces(team_id):
    resp = requests.get(f"{API_BASE}/team/{team_id}/space", headers=HEADERS)
    if resp.status_code != 200:
        print(f"Error getting spaces: {resp.text}")
        return []
    return resp.json().get("spaces", [])

def get_folders(space_id):
    resp = requests.get(f"{API_BASE}/space/{space_id}/folder", headers=HEADERS)
    if resp.status_code != 200:
        print(f"Error getting folders: {resp.text}")
        return []
    return resp.json().get("folders", [])

def get_lists_in_folder(folder_id):
    resp = requests.get(f"{API_BASE}/folder/{folder_id}/list", headers=HEADERS)
    if resp.status_code != 200:
        print(f"Error getting folder lists: {resp.text}")
        return []
    return resp.json().get("lists", [])

def get_lists_in_space(space_id):
    resp = requests.get(f"{API_BASE}/space/{space_id}/list", headers=HEADERS)
    if resp.status_code != 200:
        print(f"Error getting space lists: {resp.text}")
        return []
    return resp.json().get("lists", [])

def main():
    teams = get_teams()
    print(f"Teams found: {len(teams)}")
    for team in teams:
        print(f"\nTeam: {team['name']} ({team['id']})")
        spaces = get_spaces(team['id'])
        for space in spaces:
            print(f"  Space: {space['name']} ({space['id']})")
            
            # Lists directly in Space
            lists = get_lists_in_space(space['id'])
            for l in lists:
                print(f"    - List: {l['name']} ({l['id']})")
            
            # Folders
            folders = get_folders(space['id'])
            for f in folders:
                print(f"    Folder: {f['name']} ({f['id']})")
                f_lists = get_lists_in_folder(f['id'])
                for fl in f_lists:
                     print(f"      - List: {fl['name']} ({fl['id']})")

if __name__ == "__main__":
    main()
