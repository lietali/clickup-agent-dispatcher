import os
#!/usr/bin/env python3
"""
Achil - Code Quality & Project Governance Agent for ScepterIQ
Reviews all completed tasks before closing them.
"""

import requests
import json
import sys
import subprocess
from datetime import datetime
from typing import List, Dict, Optional, Tuple

# ==================== CONFIGURATION ====================
TOKEN = os.environ.get("CLICKUP_API_TOKEN", "")  # legacy util: export CLICKUP_API_TOKEN or see clickup-setup/.env
API_BASE = "https://api.clickup.com/api/v2"
SPACE_ID = "90125989620"
HEADERS = {"Authorization": TOKEN, "Content-Type": "application/json"}

# Repositories
REPO_PATHS = {
    "scepterIQ": "/home/kobid/Documents/scepterIQ",
    "ws-bridge": "/home/kobid/Documents/ws-brigde",  # Note: typo in directory name
    "landing": "/home/kobid/Documents/scepteriq-landing"
}

# Review categories and their severity
CRITICAL_ISSUES = []
WARNINGS = []
SUGGESTIONS = []

# ==================== HELPER FUNCTIONS ====================

def get_list_id(list_name):
    """Fetch list ID by name."""
    resp = requests.get(f"{API_BASE}/space/{SPACE_ID}/list", headers=HEADERS)
    if resp.status_code == 200:
        for l in resp.json().get('lists', []):
            if l['name'].lower() == list_name.lower():
                return l['id']
    return None

def get_all_statuses(list_id):
    """Get all available statuses for a list."""
    resp = requests.get(f"{API_BASE}/list/{list_id}", headers=HEADERS)
    if resp.status_code == 200:
        data = resp.json()
        statuses = data.get('statuses', [])
        return [s['status'] for s in statuses]
    return []

def ensure_in_progress_status_exists(list_id):
    """Ensure 'in progress' status exists in the list for rework."""
    statuses = get_all_statuses(list_id)
    status_lower = [s.lower() for s in statuses]
    
    if 'in progress' not in status_lower:
        print("⚠️  'in progress' status not found. Attempting to create it...")
        # Try to add a new status (this may not work with ClickUp API limitations)
        # For now, we'll just note this and use "to do" as fallback
        print("ℹ️  Will use 'to do' status for tasks requiring rework")
        return False
    return True

def get_completed_tasks():
    """Fetch all tasks with 'review' status across all lists.
    
    Workflow:
    1. Tasks marked 'review' are pending Achil's code quality review
    2. If approved → moved to 'complete' (final status)
    3. If rejected → moved back to 'to do' for rework
    """
    completed_tasks = []
    list_names = ["ScepterIQ Backlog", "ScepterIQ App", "WS-Bridge Server", "Bugs", "Feature Requests"]
    
    print("📊 Scanning lists for tasks to review...\n")
    
    for list_name in list_names:
        list_id = get_list_id(list_name)
        if not list_id:
            continue
        
        print(f"  Checking '{list_name}'...", end=" ")
        
        # Check if in progress status exists
        ensure_in_progress_status_exists(list_id)
        
        # Fetch tasks with 'review' status - use same query pattern as orchestrator.py
        resp = requests.get(
            f"{API_BASE}/list/{list_id}/task?statuses[]=review",
            headers=HEADERS
        )
        
        if resp.status_code == 200:
            review_tasks = resp.json().get('tasks', [])
            
            print(f"Found {len(review_tasks)} task(s) in 'review' status")
            
            for task in review_tasks:
                task['list_name'] = list_name
                task['list_id'] = list_id
                completed_tasks.append(task)
        else:
            print(f"Error: {resp.status_code}")
    
    return completed_tasks

def get_task_comments(task_id):
    """Fetch comments for a task."""
    resp = requests.get(f"{API_BASE}/task/{task_id}/comment", headers=HEADERS)
    if resp.status_code == 200:
        return resp.json().get('comments', [])
    return []

def extract_git_commits(comments):
    """Extract Git commit references from task comments."""
    commits = []
    for comment in comments:
        text = comment.get('comment_text', '')
        # Look for commit hashes (7+ hex chars)
        import re
        commit_pattern = r'\b([0-9a-f]{7,40})\b'
        found = re.findall(commit_pattern, text.lower())
        commits.extend(found)
    return commits

def get_repo_for_task(task):
    """Determine which repository this task belongs to."""
    list_name = task.get('list_name', '')
    tags = [tag['name'].lower() for tag in task.get('tags', [])]
    
    if 'server' in tags or 'ws-bridge' in list_name.lower():
        return 'ws-bridge'
    elif 'landing' in tags:
        return 'landing'
    else:
        return 'scepterIQ'

def analyze_git_changes(repo_name, commits):
    """Analyze Git changes for a list of commits."""
    repo_path = REPO_PATHS.get(repo_name)
    if not repo_path:
        return None
    
    try:
        # Get diff for commits
        if commits:
            cmd = ['git', '-C', repo_path, 'show', '--stat', commits[0]]
        else:
            # Get recent commits
            cmd = ['git', '-C', repo_path, 'log', '-n', '5', '--oneline', '--stat']
        
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        return result.stdout
    except Exception as e:
        return f"Error analyzing commits: {str(e)}"

# ==================== CODE REVIEW LOGIC ====================

def review_correctness(task, code_changes):
    """Review: Does the code fulfill acceptance criteria?"""
    issues = []
    
    description = task.get('description', '').lower()
    
    # Check if acceptance criteria mentioned
    if 'acceptance' not in description and 'criteria' not in description:
        issues.append("⚠️  No explicit acceptance criteria found in task description")
    
    # Check for test mentions
    if code_changes:
        if '.test.' not in code_changes and 'test' not in code_changes.lower():
            issues.append("⚠️  No test files modified - are there tests for this change?")
    
    return issues

def review_performance(task, code_changes, repo_name):
    """Review: Performance concerns."""
    issues = []
    
    if not code_changes:
        return issues
    
    # Check for blocking operations
    blocking_patterns = [
        ('blocking', 'Potential blocking operation detected'),
        ('while true', 'Infinite loop detected'),
        ('sync.wait', 'Synchronous wait operation'),
        ('thread.sleep', 'Thread sleep in hot path')
    ]
    
    for pattern, msg in blocking_patterns:
        if pattern in code_changes.lower():
            issues.append(f"⚠️  {msg}")
    
    # WebSocket specific
    if repo_name == 'ws-bridge':
        if 'buffer' in code_changes.lower() and 'limit' not in code_changes.lower():
            issues.append("⚠️  Unbounded buffer usage in WebSocket code")
    
    return issues

def review_security(task, code_changes):
    """Review: Security risks."""
    issues = []
    
    if not code_changes:
        return issues
    
    security_patterns = [
        ('eval(', 'CRITICAL: eval() usage detected'),
        ('exec(', 'CRITICAL: exec() usage detected'),
        ('.raw(', 'SQL injection risk with raw queries'),
        ('password', 'Check: Is password being logged or exposed?'),
        ('api_key', 'Check: Is API key hardcoded or logged?'),
        ('secret', 'Check: Are secrets properly handled?'),
    ]
    
    for pattern, msg in security_patterns:
        if pattern in code_changes.lower():
            issues.append(f"🚨 {msg}")
    
    return issues

def review_reliability(task, code_changes):
    """Review: Error handling and resilience."""
    issues = []
    
    if not code_changes:
        return issues
    
    # Check for error handling
    if 'try' not in code_changes.lower() and 'catch' not in code_changes.lower():
        if any(word in code_changes.lower() for word in ['fetch', 'request', 'api', 'http']):
            issues.append("⚠️  No error handling detected for API/network operations")
    
    # Check for timeout/retry logic
    if 'timeout' not in code_changes.lower():
        if any(word in code_changes.lower() for word in ['fetch', 'request', 'websocket']):
            issues.append("⚠️  No timeout configuration for network operations")
    
    return issues

def review_maintainability(task, code_changes):
    """Review: Code quality and maintainability."""
    issues = []
    
    if not code_changes:
        return issues
    
    # Check for large changes
    if code_changes.count('\n') > 500:
        issues.append("⚠️  Very large change set - consider breaking into smaller tasks")
    
    # Check for commented code
    if '// ' in code_changes or '/* ' in code_changes:
        comment_lines = len([l for l in code_changes.split('\n') if l.strip().startswith('//')])
        if comment_lines > 50:
            issues.append("⚠️  High volume of comments - ensure code is self-documenting")
    
    return issues

def review_observability(task, code_changes):
    """Review: Logging and monitoring."""
    issues = []
    
    if not code_changes:
        return issues
    
    # Check for logging
    has_logging = any(word in code_changes.lower() for word in ['console.log', 'logger', 'log.', 'print('])
    
    description = task.get('description', '').lower()
    is_feature = 'feature' in description or 'new' in description
    
    if is_feature and not has_logging:
        issues.append("⚠️  New feature without logging - debugging production issues will be difficult")
    
    return issues

def perform_comprehensive_review(task):
    """Perform a complete code quality review."""
    print(f"\n{'='*80}")
    print(f"📋 REVIEWING: [{task['id']}] {task['name']}")
    print(f"   List: {task['list_name']}")
    print(f"   URL: {task['url']}")
    print(f"{'='*80}\n")
    
    # Reset issue trackers
    global CRITICAL_ISSUES, WARNINGS, SUGGESTIONS
    CRITICAL_ISSUES = []
    WARNINGS = []
    SUGGESTIONS = []
    
    # Get task metadata
    comments = get_task_comments(task['id'])
    commits = extract_git_commits(comments)
    repo_name = get_repo_for_task(task)
    
    print(f"🔍 Repository: {repo_name}")
    print(f"🔍 Found {len(commits)} commit reference(s)")
    
    # Analyze code changes
    code_changes = analyze_git_changes(repo_name, commits) if commits else None
    
    if code_changes:
        print(f"📊 Code changes analyzed:")
        print(code_changes[:500] + "..." if len(code_changes) > 500 else code_changes)
    else:
        print("⚠️  No code changes found - manual verification required")
    
    # Perform reviews
    print(f"\n🔬 PERFORMING QUALITY REVIEWS:\n")
    
    correctness = review_correctness(task, code_changes)
    performance = review_performance(task, code_changes, repo_name)
    security = review_security(task, code_changes)
    reliability = review_reliability(task, code_changes)
    maintainability = review_maintainability(task, code_changes)
    observability = review_observability(task, code_changes)
    
    all_issues = correctness + performance + security + reliability + maintainability + observability
    
    # Categorize issues
    for issue in all_issues:
        if '🚨' in issue or 'CRITICAL' in issue:
            CRITICAL_ISSUES.append(issue)
        elif '⚠️' in issue:
            WARNINGS.append(issue)
        else:
            SUGGESTIONS.append(issue)
    
    # Print results
    print(f"\n📊 REVIEW RESULTS:")
    print(f"   🚨 Critical Issues: {len(CRITICAL_ISSUES)}")
    print(f"   ⚠️  Warnings: {len(WARNINGS)}")
    print(f"   💡 Suggestions: {len(SUGGESTIONS)}")
    
    if CRITICAL_ISSUES:
        print(f"\n🚨 CRITICAL ISSUES:")
        for issue in CRITICAL_ISSUES:
            print(f"   {issue}")
    
    if WARNINGS:
        print(f"\n⚠️  WARNINGS:")
        for issue in WARNINGS:
            print(f"   {issue}")
    
    if SUGGESTIONS:
        print(f"\n💡 SUGGESTIONS:")
        for issue in SUGGESTIONS:
            print(f"   {issue}")
    
    # Decide: Approve or Reject
    return decide_approval(task)

def decide_approval(task):
    """Decide whether to approve or reject the task."""
    
    # Block if critical issues found
    if CRITICAL_ISSUES:
        return False, "REJECTED - Critical issues must be resolved"
    
    # Block if too many warnings
    if len(WARNINGS) >= 5:
        return False, "REJECTED - Too many warnings, needs revision"
    
    # Approve with conditions
    if WARNINGS:
        return True, "APPROVED - Minor warnings noted, acceptable for production"
    
    # Full approval
    return True, "APPROVED - No issues found, production ready"

def post_review_comment(task_id, approved, reason):
    """Post review comment to ClickUp."""
    
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    
    if approved:
        emoji = "✅"
        comment = f"""
{emoji} **ACHIL CODE REVIEW - APPROVED**

**Reviewed:** {timestamp}
**Decision:** {reason}

"""
        if WARNINGS:
            comment += "**Warnings Noted:**\n"
            for w in WARNINGS:
                comment += f"- {w}\n"
            comment += "\n"
        
        if SUGGESTIONS:
            comment += "**Suggestions for Future:**\n"
            for s in SUGGESTIONS:
                comment += f"- {s}\n"
            comment += "\n"
        
        comment += """
**Conclusion:** This task meets production standards and is approved for closure.

---
*Reviewed by Achil - Code Quality & Project Governance Agent*
"""
    else:
        emoji = "❌"
        comment = f"""
{emoji} **ACHIL CODE REVIEW - CHANGES REQUIRED**

**Reviewed:** {timestamp}
**Decision:** {reason}

"""
        if CRITICAL_ISSUES:
            comment += "**🚨 CRITICAL ISSUES (Must Fix):**\n"
            for issue in CRITICAL_ISSUES:
                comment += f"- {issue}\n"
            comment += "\n"
        
        if WARNINGS:
            comment += "**⚠️  WARNINGS:**\n"
            for w in WARNINGS:
                comment += f"- {w}\n"
            comment += "\n"
        
        comment += """
**Required Actions:**
Please address the issues above and ensure:
1. All critical issues are resolved
2. Edge cases are properly handled
3. Error handling is comprehensive
4. Changes are tested

Once fixed, move back to 'Complete' for re-review.

---
*Reviewed by Achil - Code Quality & Project Governance Agent*
"""
    
    payload = {"comment_text": comment}
    resp = requests.post(f"{API_BASE}/task/{task_id}/comment", headers=HEADERS, json=payload)
    
    return resp.status_code in [200, 201]

def approve_task(task_id):
    """Task is approved - move from 'review' to 'complete' status."""
    payload = {"status": "complete"}
    resp = requests.put(f"{API_BASE}/task/{task_id}", headers=HEADERS, json=payload)
    if resp.status_code == 200:
        print("  ✅ Task approved - moved to 'complete' status")
        return True
    else:
        print(f"  ❌ Failed to approve task: {resp.text}")
        return False

def reject_task(task_id):
    """Move task back to 'to do' status for rework."""
    payload = {"status": "to do"}
    resp = requests.put(f"{API_BASE}/task/{task_id}", headers=HEADERS, json=payload)
    if resp.status_code == 200:
        print("  🔄 Task moved back to 'to do' for rework")
        return True
    else:
        print(f"  ❌ Failed to move task: {resp.text}")
        return False

# ==================== MAIN EXECUTION ====================

def main():
    print("""
    ╔═══════════════════════════════════════════════════════════╗
    ║                                                           ║
    ║   ACHIL - Code Quality & Project Governance Agent        ║
    ║   ScepterIQ Final Review Layer                           ║
    ║                                                           ║
    ╚═══════════════════════════════════════════════════════════╝
    """)
    
    print("🔍 Fetching all completed tasks...\n")
    completed_tasks = get_completed_tasks()
    
    if not completed_tasks:
        print("✅ No completed tasks found. All clear!")
        return
    
    print(f"📊 Found {len(completed_tasks)} task(s) in 'Complete' status\n")
    
    approved_count = 0
    rejected_count = 0
    
    for task in completed_tasks:
        approved, reason = perform_comprehensive_review(task)
        
        print(f"\n{'='*80}")
        print(f"📝 DECISION: {reason}")
        print(f"{'='*80}\n")
        
        # Post review comment
        comment_posted = post_review_comment(task['id'], approved, reason)
        
        if approved:
            # Move from 'review' to 'complete'
            if approve_task(task['id']):
                print(f"✅ Task {task['id']} APPROVED and moved to 'complete' status")
                approved_count += 1
            else:
                print(f"❌ Error approving task {task['id']}")
        else:
            # Move back to 'to do' for rework
            if reject_task(task['id']):
                print(f"❌ Task {task['id']} REJECTED and moved to 'to do' - changes required")
                rejected_count += 1
            else:
                print(f"❌ Error rejecting task {task['id']}")
        
        print("\n" + "="*80 + "\n")
    
    # Summary
    print(f"""
    ╔═══════════════════════════════════════════════════════════╗
    ║                  REVIEW SESSION COMPLETE                  ║
    ╠═══════════════════════════════════════════════════════════╣
    ║  ✅ Approved (moved to 'complete'): {approved_count:3d}                ║
    ║  ❌ Rejected (moved to 'to do'): {rejected_count:3d}                   ║
    ║  📋 Total Reviewed: {len(completed_tasks):3d}                            ║
    ╚═══════════════════════════════════════════════════════════╝
    """)

if __name__ == "__main__":
    main()
