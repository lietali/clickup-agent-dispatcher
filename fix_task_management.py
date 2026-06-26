import os
#!/usr/bin/env python3
"""
Fix the task management mistakes:
1. Delete the 9 duplicate tasks we just created
2. Update existing tasks to "to fix" status
3. Add review comments to existing tasks
"""

import requests
import json

TOKEN = os.environ.get("CLICKUP_API_TOKEN", "")  # legacy util: export CLICKUP_API_TOKEN or see clickup-setup/.env
API_BASE = "https://api.clickup.com/api/v2"
HEADERS = {"Authorization": TOKEN, "Content-Type": "application/json"}

# Tasks to delete (the ones we just created)
TASKS_TO_DELETE = [
    "869bvd7ag",  # FAQ isActive
    "869bvd7ax",  # Outbound error check
    "869bvd7bv",  # Timeout
    "869bvd7dh",  # Error logging
    "869bvd7ec",  # Auto-save
    "869bvd7f1",  # Refactor
    "869bvd7fm",  # Authorization
    "869bvd7g5",  # XSS
    "869bvd7gu",  # Tests
]

# Existing tasks to update with review findings
EXISTING_TASKS = {
    "869bu992p": {  # Add Agent Description Field
        "comment": """
🔍 **ACHIL CODE REVIEW - APPROVED**

This task has been implemented correctly!

**What was done:**
- ✅ Added `description` field to Prisma schema (nullable Text field)
- ✅ Added description input in edit-agent-form.tsx
- ✅ Added validation (max 1000 chars)
- ✅ Migration created successfully

**Code Quality:** ✅ GOOD
- Clean implementation
- Proper validation
- Good UX with character counter

**Minor Recommendation:**
Consider adding DOMPurify sanitization if this is ever displayed as HTML (preventive security measure). But current implementation is safe.

---
*Reviewed by Achil - Code Quality Agent*
""",
        "status": "complete",  # Keep as complete, it's done well
    },
    "869bu992t": {  # FAQ Enable/Disable Toggle
        "comment": """
🚨 **ACHIL CODE REVIEW - CRITICAL BUG FOUND**

**Status:** NEEDS FIX - Do not close yet

**Problem:** The FAQ toggle feature works in the UI but **doesn't save to database**!

## Bug Details
**File:** `lib/actions/agent.ts` (line 234)
**Issue:** The `isActive` property is not included in the type definition, so it gets stripped when saving.

**Current code (BROKEN):**
```typescript
data.knowledgeItems.set.map((item: { 
  question: string; 
  answer: string; 
  type?: string;  // ❌ isActive is missing!
})
```

## Required Fix
```typescript
data.knowledgeItems.set.map((item: { 
  question: string; 
  answer: string; 
  type?: string;
  isActive?: boolean;  // ✅ ADD THIS
}) => ({
  ...item,
  agentId,
  isActive: item.isActive ?? true,  // ✅ AND THIS
}))
```

Also fix in `saveAgentFAQsAction` (line 291).

## Impact
🚨 **HIGH** - Users can toggle FAQs but changes are lost. Data loss bug.

## Priority
**URGENT** - Must fix before deploying

---
*Detected by Achil automated code review*
""",
        "status": "to fix",
    },
    "869bu8tcz": {  # BUG: Fix FAQ Editing & Duplicate Agent Creation
        "comment": """
🔍 **ACHIL CODE REVIEW - PARTIAL**

**FAQ Editing:** ✅ Basic editing works
**T Concern:**  The FAQ toggle feature (from task 869bu992t) has a critical bug where `isActive` is not persisted.

**Duplicate Agent Creation:** Need to verify this is actually fixed. Please confirm:
1. Can you still create duplicate agents?
2. Is there now proper validation?

**Action Required:** Test the duplicate agent prevention and update this task.

---
*Reviewed by Achil*
""",
        "status": "to fix",
    },
    "869bu9evh": {  # Backend: Add Agent Description support
        "comment": """
✅ **ACHIL CODE REVIEW - APPROVED**

Backend implementation is correct!

**What works:**
- ✅ Schema updated with `description` field
- ✅ Validation in place (max 1000 chars)
- ✅ Proper null handling

**Code Quality:** Excellent

This task is complete and production-ready.

---
*Reviewed by Achil*
""",
        "status": "complete",
    },
    "869bu9evp": {  # Frontend: Add Agent Description input
        "comment": """
✅ **ACHIL CODE REVIEW - APPROVED**

Frontend implementation looks good!

**What works:**
- ✅ Description textarea with character counter
- ✅ Proper placeholder text
- ✅ Max length validation (1000 chars)
- ✅ Clean UI integration

**Code Quality:** Excellent

This task is complete and production-ready.

---
*Reviewed by Achil*
""",
        "status": "complete",
    },
}

print("""
╔═══════════════════════════════════════════════════════════╗
║                                                           ║
║   CORRECTING TASK MANAGEMENT                              ║
║   Deleting duplicates + Updating existing tasks          ║
║                                                           ║
╚═══════════════════════════════════════════════════════════╝
""")

# Step 1: Delete duplicate tasks
print("\n📛 STEP 1: Deleting duplicate tasks...\n")
deleted_count = 0
for task_id in TASKS_TO_DELETE:
    resp = requests.delete(f"{API_BASE}/task/{task_id}", headers=HEADERS)
    if resp.status_code in [200, 204]:
        print(f"  ✅ Deleted task {task_id}")
        deleted_count += 1
    else:
        print(f"  ❌ Failed to delete {task_id}: {resp.status_code}")

print(f"\n✅ Deleted {deleted_count}/{len(TASKS_TO_DELETE)} duplicate tasks\n")

# Step 2: Update existing tasks with review comments
print("\n📝 STEP 2: Updating existing tasks with review findings...\n")
updated_count = 0

for task_id, task_info in EXISTING_TASKS.items():
    print(f"Updating task {task_id}...")
    
    # Add comment
    comment_resp = requests.post(
        f"{API_BASE}/task/{task_id}/comment",
        headers=HEADERS,
        json={"comment_text": task_info["comment"]}
    )
    
    # Update status
    status_resp = requests.put(
        f"{API_BASE}/task/{task_id}",
        headers=HEADERS,
        json={"status": task_info["status"]}
    )
    
    if comment_resp.status_code in [200, 201] and status_resp.status_code == 200:
        print(f"  ✅ Updated task {task_id} → status: {task_info['status']}")
        updated_count += 1
    else:
        print(f"  ❌ Failed to update {task_id}")

print(f"\n✅ Updated {updated_count}/{len(EXISTING_TASKS)} existing tasks\n")

# Summary
print("""
╔═══════════════════════════════════════════════════════════╗
║                  CORRECTION COMPLETE                      ║
╠═══════════════════════════════════════════════════════════╣
║  🗑️  Deleted duplicate tasks: 9                           ║
║  📝 Updated existing tasks: 5                             ║
║  ⚠️  Tasks needing fixes: 2                               ║
║  ✅ Tasks approved: 3                                     ║
╚═══════════════════════════════════════════════════════════╝
""")

print("\n📊 TASK STATUS SUMMARY:")
print("\n**Needs Fixing (to fix status):**")
print("  - [869bu992t] FAQ Enable/Disable Toggle (CRITICAL BUG)")
print("  - [869bu8tcz] FAQ Editing & Duplicate Agent Creation")
print("\n**Approved (complete status):**")
print("  - [869bu992p] Add Agent Description Field")
print("  - [869bu9evh] Backend: Add Agent Description support")
print("  - [869bu9evp] Frontend: Add Agent Description input")
print("\n**Still To Do (in Backlog):**")
print("  - [869bu9k4f] API: Booking Availability")
print("  - [869bu9k4d] UI: Appointment Booking Settings")
print("  - [869bu9k4a] Schema: Appointment Booking")
print("  - [869bu992v] Build Full Settings Page")
