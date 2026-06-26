import os
#!/usr/bin/env python3
"""
Achil Task Manager - Convert code review findings into ClickUp tasks
"""

import requests
import json
from typing import List, Dict, Optional

# ==================== CONFIGURATION ====================
TOKEN = os.environ.get("CLICKUP_API_TOKEN", "")  # legacy util: export CLICKUP_API_TOKEN or see clickup-setup/.env
API_BASE = "https://api.clickup.com/api/v2"
SPACE_ID = "90125989620"
HEADERS = {"Authorization": TOKEN, "Content-Type": "application/json"}

# ==================== ISSUE DEFINITIONS ====================

CRITICAL_ISSUES = [
    {
        "title": "BUG: FAQ isActive Toggle Not Persisted to Database",
        "domain": "app",
        "agent": "Leo",
        "file": "lib/actions/agent.ts",
        "line": 234,
        "severity": "critical",
        "description": """
# 🚨 CRITICAL BUG: FAQ Active/Inactive Toggle Not Saved

## Problem
Users can toggle FAQs between active and inactive in the UI, but the `isActive` property is never persisted to the database. This is a **data loss bug**.

## Location
- **File**: `lib/actions/agent.ts`
- **Line**: 234
- **Function**: `saveAgentAction`

## Root Cause
The type definition for knowledge items doesn't include `isActive`:

```typescript
data.knowledgeItems.set.map((item: { 
  question: string; 
  answer: string; 
  type?: string;  // ❌ isActive is missing!
})
```

## Evidence
1. Frontend (`components/onboarding/faqs-editor.tsx`) correctly sets `isActive`
2. Database schema HAS the `isActive` field
3. But the save action strips it out because it's not in the type

## Impact
- Users toggle FAQs thinking they're disabling them
- Changes appear to work in the UI
- But after refresh, all FAQs are active again
- **Data loss and broken feature**

## Required Fix

### Step 1: Update Type Definition (lib/actions/agent.ts, line 234)
```typescript
data.knowledgeItems.set.map((item: { 
  question: string; 
  answer: string; 
  type?: string;
  isActive?: boolean;  // ✅ ADD THIS
}) => ({
  ...item,
  agentId,
  isActive: item.isActive ?? true,  // ✅ ADD THIS with default
}))
```

### Step 2: Verify in saveAgentFAQsAction (line 291)
Add the same fix there:
```typescript
data: data.faqs.map((faq) => ({
  question: faq.question,
  answer: faq.answer,
  type: faq.type || "faq",
  isActive: faq.isActive ?? true,  // ✅ ADD THIS
  agentId: agent.id,
})),
```

## Testing
1. Edit an agent's FAQs
2. Toggle one FAQ to inactive
3. Click Save
4. Refresh the page
5. ✅ Verify the FAQ is still inactive

## Priority
**URGENT** - This is causing data loss in production
""",
    },
    {
        "title": "BUG: Outbound Call Button Missing Error Check - Crash Risk",
        "domain": "app",
        "agent": "Leo",
        "file": "components/app/outbound-call-button.tsx",
        "line": None,
        "severity": "critical",
        "description": """
# 🚨 CRITICAL: Outbound Call Will Crash on API Error

## Problem
The outbound call button doesn't check `response.ok` before calling `response.json()`. If the API returns an error with non-JSON body, the app will crash.

## Location
- **File**: `components/app/outbound-call-button.tsx`
- **Function**: `initiateCall`

## Current Code (BROKEN)
```typescript
const response = await fetch("/api/calls/outbound", {
  method: "POST",
  headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
  body: JSON.stringify(payload),
})

const data = await response.json()  // ❌ Will crash if response is not JSON!

if (data.success) {
  // ...
}
```

## What Happens When It Fails
1. API returns HTTP 500 with plain text error message
2. `response.json()` tries to parse "Internal Server Error" as JSON
3. Throws exception: `Unexpected token 'I'`
4. Entire component crashes
5. User sees blank screen or error boundary

## Required Fix

```typescript
const initiateCall = async () => {
  setIsInitiating(true)
  try {
    const response = await fetch("/api/calls/outbound", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload),
    })

    // ✅ FIX: Check response.ok BEFORE parsing JSON
    if (!response.ok) {
      const errorText = await response.text()
      throw new Error(errorText || `HTTP ${response.status}`)
    }

    const data = await response.json()  // ✅ Now safe to parse

    if (data.success) {
      toast({ title: "Call initiated", description: `Calling ${callerNumber}...` })
      setOpen(false)
    } else {
      toast({ 
        title: "Failed to initiate call", 
        description: data.error || "Unknown error", 
        variant: "destructive" 
      })
    }
  } catch (error: any) {
    console.error('[OutboundCall] Error:', error)  // ✅ Also add logging
    toast({ 
      title: "Error", 
      description: error.message || "Failed to initiate call", 
      variant: "destructive" 
    })
  } finally {
    setIsInitiating(false)
  }
}
```

## Testing
1. Temporarily make the `/api/calls/outbound` endpoint return 500 error
2. Click "Call Back" button
3. ✅ Verify: Toast shows error message (not crash)
4. ✅ Verify: Component still works after error

## Priority
**URGENT** - Will cause crashes in production
""",
    },
]

WARNINGS = [
    {
        "title": "Missing Timeout on Outbound Call API Request",
        "domain": "app",
        "agent": "Leo",
        "file": "components/app/outbound-call-button.tsx",
        "severity": "warning",
        "description": """
# ⚠️ No Timeout on Fetch - User Will Wait Forever

## Problem
The outbound call fetch has no timeout. If the API hangs, the user will wait indefinitely with a spinning loader.

## Required Fix
```typescript
const initiateCall = async () => {
  setIsInitiating(true)
  
  // ✅ ADD: Create abort controller with timeout
  const controller = new AbortController()
  const timeoutId = setTimeout(() => controller.abort(), 30000) // 30 sec

  try {
    const response = await fetch("/api/calls/outbound", {
      method: "POST",
      signal: controller.signal,  // ✅ ADD THIS
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload),
    })
    
    clearTimeout(timeoutId)  // ✅ ADD: Clear timeout on success
    
    // ... rest of logic
  } catch (error: any) {
    clearTimeout(timeoutId)  // ✅ ADD: Clear on error too
    
    // ✅ ADD: Handle timeout specifically
    if (error.name === 'AbortError') {
      toast({ 
        title: "Request timeout", 
        description: "Call initiation took too long. Please try again.", 
        variant: "destructive" 
      })
      return
    }
    
    // ... existing error handling
  } finally {
    setIsInitiating(false)
  }
}
```

## Testing
1. Add a delay in the API endpoint: `await new Promise(r => setTimeout(r, 35000))`
2. Click "Call Back"
3. ✅ After 30 seconds, should show timeout error
4. ✅ Button should be clickable again
""",
    },
    {
        "title": "Add Error Logging to Outbound Call Button",
        "domain": "app",
        "agent": "Leo",
        "file": "components/app/outbound-call-button.tsx",
        "severity": "warning",
        "description": """
# ⚠️ Missing Error Logging - Can't Debug Production Issues

## Problem
When outbound call fails, we show toast to user but don't log the error. Makes debugging production issues impossible.

## Required Fix
```typescript
catch (error: any) {
  // ✅ ADD: Console log for debugging
  console.error('[OutboundCall] Failed to initiate call:', {
    error: error.message,
    stack: error.stack,
    callerNumber,
    agentId: selectedAgent,
    timestamp: new Date().toISOString()
  })
  
  // ✅ OPTIONAL: If Sentry is set up
  // Sentry.captureException(error, {
  //   extra: { callerNumber, agentId: selectedAgent, context }
  // })
  
  toast({ 
    title: "Error", 
    description: error.message || "Failed to initiate call", 
    variant: "destructive" 
  })
}
```

## Why This Matters
- User reports "call button doesn't work"
- Without logs, we have no idea what failed
- Could be network issue, auth problem, API error, etc.
- Logging gives us the data to fix it
""",
    },
    {
        "title": "Add Auto-Save for FAQ Edits",
        "domain": "app",
        "agent": "Leo",
        "file": "components/onboarding/faqs-editor.tsx",
        "severity": "warning",
        "description": """
# ⚠️ FAQ Changes Lost on Navigation - Add Auto-Save

## Problem
User edits FAQs or toggles active/inactive. If they navigate away before clicking Save, all changes are lost. Poor UX.

## Solution
Add debounced auto-save:

```typescript
import { useEffect, useRef } from 'react'

export function FAQsEditor({ value, onChange, agentId }: FAQsEditorProps) {
  const saveTimeoutRef = useRef<NodeJS.Timeout>()
  
  // ✅ ADD: Auto-save effect
  useEffect(() => {
    // Clear previous timeout
    if (saveTimeoutRef.current) {
      clearTimeout(saveTimeoutRef.current)
    }
    
    // Set new timeout for auto-save
    saveTimeoutRef.current = setTimeout(async () => {
      if (!agentId || value.length === 0) return
      
      try {
        // Call the save action
        await saveAgentAction({
          agentId,
          knowledgeItems: {
            set: value.map(faq => ({
              question: faq.question,
              answer: faq.answer,
              type: 'faq',
              isActive: faq.isActive ?? true,
            }))
          }
        })
        console.log('[FAQs] Auto-saved')
      } catch (err) {
        console.error('[FAQs] Auto-save failed:', err)
      }
    }, 2000) // Save after 2 seconds of inactivity
    
    // Cleanup
    return () => {
      if (saveTimeoutRef.current) {
        clearTimeout(saveTimeoutRef.current)
      }
    }
  }, [value, agentId])
  
  // ... rest of component
}
```

## Benefits
- No more lost changes
- Better UX (feels instant)
- Users don't need to remember to save

## Note
Keep the manual Save button for now - some users like the explicit control.
""",
    },
    {
        "title": "Refactor: Split Large edit-agent-form.tsx Component",
        "domain": "app",
        "agent": "Leo",
        "file": "components/app/agent/edit-agent-form.tsx",
        "severity": "warning",
        "description": """
# ⚠️ Component Too Large - 1308 Lines!

## Problem
`edit-agent-form.tsx` is 1308 lines long. This makes it:
- Hard to understand
- Difficult to test
- Slow to load in IDE
- Prone to performance issues

## Recommended Refactor

### Step 1: Extract Voice Selection
Create `components/app/agent/voice-selection-section.tsx`:
```typescript
export function VoiceSelectionSection({
  voices,
  selectedVoice,
  onSelectVoice,
  selectedTone,
  onToneChange,
  playingVoiceId,
  onPlayVoice,
  planVoiceTier,
}: VoiceSelectionProps) {
  // Move all voice tier accordion logic here
  // All the voice selection UI
  // Keep under 200 lines
}
```

### Step 2: Extract FAQ Section
Already separate in `faqs-editor.tsx` ✅

### Step 3: Extract Advanced Settings
Create `components/app/agent/advanced-settings-section.tsx`:
```typescript
export function AdvancedSettingsSection({
  transferEnabled,
  onTransferEnabledChange,
  transferNumber,
  onTransferNumberChange,
  transferPolicy,
  onTransferPolicyChange,
  language,
  onLanguageChange,
  modelProvider,
  modelName,
  onModelChange,
}: AdvancedSettingsProps) {
  // Move all advanced settings here
}
```

### Step 4: Main Component becomes Orchestrator
The main `EditAgentForm` should just:
- Manage state
- Coordinate between sections
- Handle save logic
- **Target: < 400 lines**

## Benefits
- Each component is focused and testable
- Easier to understand
- Better performance (only re-render what changed)
- Easier to add new features

## Priority
Medium - Not urgent but important for maintainability
""",
    },
]

# More warnings to match the review...
WARNINGS.extend([
    {
        "title": "Verify Authorization in Outbound Call API",
        "domain": "app",
        "agent": "Leo",
        "file": "app/api/calls/outbound/route.ts",
        "severity": "warning",
        "description": """
# ⚠️ Security: Verify Outbound Call Authorization

## Problem
The new `/api/calls/outbound` route was created but not visible in the diff. Need to verify proper authorization checks.

## Required Checks

```typescript
// In app/api/calls/outbound/route.ts

export async function POST(request: Request) {
  // ✅ 1. Verify user is authenticated
  const { userId } = auth()
  if (!userId) {
    return NextResponse.json({ error: 'Unauthorized' }, { status: 401 })
  }
  
  const body = await request.json()
  const { callerNumber, agentId, context } = body
  
  // ✅ 2. Verify agent belongs to user's organization
  const agent = await prisma.agent.findFirst({
    where: {
      id: agentId,
      organization: {
        users: { some: { clerkId: userId } }
      }
    },
    include: { organization: true }
  })
  
  if (!agent) {
    return NextResponse.json({ error: 'Agent not found' }, { status: 404 })
  }
  
  // ✅ 3. Check billing/rate limits
  if (agent.organization.minutesUsedThisMonth >= agent.organization.monthlyMinutesLimit) {
    return NextResponse.json({ error: 'Monthly limit exceeded' }, { status: 429 })
  }
  
  // ✅ 4. Validate phone number format
  if (!/^\+[1-9]\d{1,14}$/.test(callerNumber)) {
    return NextResponse.json({ error: 'Invalid phone number' }, { status: 400 })
  }
  
  // ✅ 5. Rate limiting per user
  // TODO: Add Redis-based rate limiting (max 10 calls/minute per user)
  
  // ... rest of logic
}
```

## Action Required
1. Review the actual `app/api/calls/outbound/route.ts` file
2. Ensure all 5 checks are present
3. Add tests for authorization failures
""",
    },
    {
        "title": "Add XSS Protection for Agent Description",
        "domain": "app",
        "agent": "Leo",
        "file": "lib/actions/agent.ts",
        "severity": "warning",
        "description": """
# ⚠️ Potential XSS if Description Displayed as HTML

## Current Status
- ✅ SQL injection protected (using Prisma)
- ✅ Length validation (max 1000 chars)
- ❌ No HTML sanitization

## Risk Level
**Low** - Description appears to be displayed as text only in forms. But if we ever render it as HTML, could allow XSS.

## Preventive Fix

### Option 1: Sanitize on Save (Recommended)
```typescript
import DOMPurify from 'isomorphic-dompurify'

// In lib/actions/agent.ts
if (data.description !== undefined) {
  updateData.description = data.description 
    ? DOMPurify.sanitize(data.description, { ALLOWED_TAGS: [] })  // Strip all HTML
    : null
}
```

### Option 2: Sanitize on Display
```typescript
// When displaying description
<p>{DOMPurify.sanitize(agent.description)}</p>
```

## Why This Matters
Prevents future developers from accidentally introducing XSS:
```typescript
// ❌ Dangerous if description has <script> tags
<div dangerouslySetInnerHTML={{ __html: agent.description }} />

// ✅ Safe if we sanitize on save
<div dangerouslySetInnerHTML={{ __html: DOMPurify.sanitize(agent.description) }} />
```

## Installation
```bash
npm install isomorphic-dompurify
```
""",
    },
    {
        "title": "Add Tests for Agent Edit Features",
        "domain": "app",
        "agent": "Leo",
        "file": "components/app/agent/edit-agent-form.tsx",
        "severity": "warning",
        "description": """
# ⚠️ Missing Tests for New Features

## Problem
None of the new features have automated tests:
- ❌ Agent description field
- ❌ FAQ active/inactive toggle
- ❌ Outbound call button
- ❌ Enhanced voice selection

## Required Tests

### 1. Unit Test: FAQ Toggle
```typescript
// faqs-editor.test.tsx
import { render, fireEvent } from '@testing-library/react'
import { FAQsEditor } from './faqs-editor'

describe('FAQsEditor', () => {
  it('should toggle FAQ active state', () => {
    const mockOnChange = jest.fn()
    const mockFAQs = [
      { id: '1', question: 'Q1', answer: 'A1', isActive: true }
    ]
    
    const { getByRole } = render(
      <FAQsEditor value={mockFAQs} onChange={mockOnChange} />
    )
    
    const toggleButton = getByRole('switch')
    fireEvent.click(toggleButton)
    
    expect(mockOnChange).toHaveBeenCalledWith([
      expect.objectContaining({ isActive: false })
    ])
  })
  
  it('should persist isActive on save', async () => {
    // Test the actual save action
    const result = await saveAgentAction({
      agentId: 'test-id',
      knowledgeItems: {
        set: [{ question: 'Q', answer: 'A', type: 'faq', isActive: false }]
      }
    })
    
    const saved = await prisma.knowledgeItem.findFirst({
      where: { agentId: 'test-id' }
    })
    
    expect(saved?.isActive).toBe(false)
  })
})
```

### 2. Integration Test: Agent Description
```typescript
// edit-agent-form.test.tsx
it('should save and load agent description', async () => {
  const { getByLabelText, getByRole } = render(<EditAgentForm agent={mockAgent} />)
  
  const descField = getByLabelText(/description/i)
  fireEvent.change(descField, { target: { value: 'My test description' } })
  
  const saveButton = getByRole('button', { name: /save/i })
  fireEvent.click(saveButton)
  
  await waitFor(() => {
    expect(mockSaveAction).toHaveBeenCalledWith(
      expect.objectContaining({ description: 'My test description' })
    )
  })
})
```

### 3. E2E Test: Outbound Call Flow
```typescript
// e2e/outbound-call.spec.ts
test('should initiate outbound call', async ({ page }) => {
  await page.goto('/calls/abc123')
  await page.click('button:has-text("Call Back")')
  
  await page.fill('textarea[placeholder*="context"]', 'Follow up call')
  await page.click('button:has-text("Initiate Call")')
  
  await expect(page.locator('text=Call initiated')).toBeVisible()
})
```

## Setup Testing Environment
```bash
npm install --save-dev @testing-library/react @testing-library/jest-dom jest
npm install --save-dev @playwright/test  # For E2E
```

## Priority
High - Tests prevent regressions and build confidence
""",
    },
])

# ==================== HELPER FUNCTIONS ====================

def get_list_id(list_name):
    """Get list ID by name."""
    resp = requests.get(f"{API_BASE}/space/{SPACE_ID}/list", headers=HEADERS)
    if resp.status_code == 200:
        for l in resp.json().get('lists', []):
            if l['name'].lower() == list_name.lower():
                return l['id']
    return None

def get_all_tasks():
    """Fetch all tasks from all lists."""
    all_tasks = []
    list_names = ["ScepterIQ Backlog", "ScepterIQ App", "WS-Bridge Server", "Bugs"]
    
    for list_name in list_names:
        list_id = get_list_id(list_name)
        if not list_id:
            continue
        
        resp = requests.get(f"{API_BASE}/list/{list_id}/task", headers=HEADERS)
        if resp.status_code == 200:
            tasks = resp.json().get('tasks', [])
            for task in tasks:
                task['list_name'] = list_name
                task['list_id'] = list_id
                all_tasks.append(task)
    
    return all_tasks

def find_matching_task(issue: Dict, existing_tasks: List[Dict]) -> Optional[Dict]:
    """Find if an existing task matches this issue."""
    issue_keywords = issue['title'].lower().split()
    
    for task in existing_tasks:
        task_name = task['name'].lower()
        # Check if task name contains key words from issue
        if any(keyword in task_name for keyword in ['faq', 'outbound', 'description', 'error', 'logging']):
            # More specific matching
            if 'faq' in issue['title'].lower() and 'faq' in task_name:
                return task
            if 'outbound' in issue['title'].lower() and 'outbound' in task_name:
                return task
            if 'description' in issue['title'].lower() and 'description' in task_name:
                return task
    
    return None

def create_task(issue: Dict, list_name: str) -> Optional[str]:
    """Create a new task for the issue."""
    list_id = get_list_id(list_name)
    if not list_id:
        print(f"❌ List '{list_name}' not found")
        return None
    
    priority = 1 if issue['severity'] == 'critical' else 2 if issue['severity'] == 'warning' else 3
    
    payload = {
        "name": f"[{issue['agent']}] {issue['title']}",
        "description": issue['description'],
        "tags": [issue['agent'], issue['domain'], issue['severity']],
        "status": "to do",
        "priority": priority,
    }
    
    resp = requests.post(f"{API_BASE}/list/{list_id}/task", headers=HEADERS, json=payload)
    if resp.status_code in [200, 201]:
        task = resp.json()
        print(f"✅ Created task: {task['id']} - {issue['title']}")
        return task['id']
    else:
        print(f"❌ Failed to create task: {resp.status_code} - {resp.text}")
        return None

def update_task_status(task_id: str, status: str = "to do"):
    """Update task status."""
    payload = {"status": status}
    resp = requests.put(f"{API_BASE}/task/{task_id}", headers=HEADERS, json=payload)
    return resp.status_code == 200

def move_task_to_list(task_id: str, list_name: str):
    """Move task to a different list."""
    list_id = get_list_id(list_name)
    if not list_id:
        return False
    
    payload = {"list": list_id}
    resp = requests.put(f"{API_BASE}/task/{task_id}", headers=HEADERS, json=payload)
    return resp.status_code == 200

def add_comment_to_task(task_id: str, comment: str):
    """Add a detailed comment to task."""
    payload = {"comment_text": comment}
    resp = requests.post(f"{API_BASE}/task/{task_id}/comment", headers=HEADERS, json=payload)
    return resp.status_code in [200, 201]

def determine_target_list(issue: Dict) -> str:
    """Determine which list the task should go to."""
    if issue['domain'] == 'app':
        return "ScepterIQ App"
    elif issue['domain'] == 'server':
        return "WS-Bridge Server"
    else:
        return "Bugs"

# ==================== MAIN EXECUTION ====================

def main():
    print("""
    ╔═══════════════════════════════════════════════════════════╗
    ║                                                           ║
    ║   ACHIL - Task Manager                                    ║
    ║   Converting Code Review Findings to ClickUp Tasks       ║
    ║                                                           ║
    ╚═══════════════════════════════════════════════════════════╝
    """)
    
    # Fetch all existing tasks
    print("\n📊 Fetching existing tasks...")
    existing_tasks = get_all_tasks()
    print(f"Found {len(existing_tasks)} existing tasks\n")
    
    # Process all issues
    all_issues = CRITICAL_ISSUES + WARNINGS
    created_count = 0
    updated_count = 0
    
    for issue in all_issues:
        print(f"\n{'='*80}")
        print(f"Processing: {issue['title']}")
        print(f"{'='*80}")
        
        # Try to find matching task
        matching_task = find_matching_task(issue, existing_tasks)
        
        if matching_task:
            print(f"📌 Found matching task: [{matching_task['id']}] {matching_task['name']}")
            task_id = matching_task['id']
            
            # Update status to "to do"
            if update_task_status(task_id, "to do"):
                print(f"  ✅ Updated status to 'to do'")
            
            # Move to appropriate list if in backlog
            target_list = determine_target_list(issue)
            if matching_task['list_name'] == 'ScepterIQ Backlog' and target_list != 'ScepterIQ Backlog':
                if move_task_to_list(task_id, target_list):
                    print(f"  ✅ Moved from Backlog to {target_list}")
            
            # Add detailed comment
            comment = f"""
🔍 **ACHIL CODE REVIEW FINDING**

**Severity:** {issue['severity'].upper()}
**File:** `{issue.get('file', 'N/A')}`
{f"**Line:** {issue['line']}" if issue.get('line') else ""}

{issue['description']}

---
*Detected by Achil automated code review - {requests.get('http://worldtimeapi.org/api/timezone/Europe/Paris').json()['datetime'][:10]}*
"""
            if add_comment_to_task(task_id, comment):
                print(f"  ✅ Added detailed review comment")
            
            updated_count += 1
        else:
            print(f"🆕 No matching task found - creating new task")
            
            # Create new task
            target_list = determine_target_list(issue)
            task_id = create_task(issue, target_list)
            
            if task_id:
                created_count += 1
        
        print()
    
    # Summary
    print(f"""
    ╔═══════════════════════════════════════════════════════════╗
    ║                  TASK MANAGEMENT COMPLETE                 ║
    ╠═══════════════════════════════════════════════════════════╣
    ║  🆕 New Tasks Created: {created_count:3d}                             ║
    ║  🔄 Existing Tasks Updated: {updated_count:3d}                        ║
    ║  📋 Total Issues Processed: {len(all_issues):3d}                        ║
    ╚═══════════════════════════════════════════════════════════╝
    """)

if __name__ == "__main__":
    main()
