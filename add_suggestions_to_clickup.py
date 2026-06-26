import os
#!/usr/bin/env python3
"""
Create ClickUp tasks for code review suggestions (excluding testing)
"""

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

def create_task(list_name, name, description, agent, tags, priority=3):
    list_id = get_list_id(list_name)
    if not list_id:
        print(f"❌ List '{list_name}' not found")
        return None
    
    payload = {
        "name": f"[{agent}] {name}",
        "description": description,
        "tags": tags,
        "status": "to do",
        "priority": priority,
    }
    
    resp = requests.post(f"{API_BASE}/list/{list_id}/task", headers=HEADERS, json=payload)
    if resp.status_code in [200, 201]:
        task = resp.json()
        print(f"✅ Created: [{task['id']}] {name}")
        return task['id']
    else:
        print(f"❌ Failed: {resp.status_code} - {resp.text}")
        return None

# ==================== WS-BRIDGE SUGGESTIONS ====================

ws_bridge_suggestions = [
    {
        "name": "Optimize: Cache Voicemail Context Checks",
        "list": "WS-Bridge Server",
        "agent": "Vera",
        "tags": ["Vera", "server", "optimization", "suggestion"],
        "priority": 4,  # Low priority (optimization)
        "description": """
# 💡 Optimization: Cache Voicemail Context Checks

## Current Situation
**File:** `src/session/deepgram.js` (line 264)

The `isInVoicemailContext()` function runs pattern matching on every check:
```javascript
function isInVoicemailContext() {
    if (this.voicemailDetected) return true;
    
    // Runs pattern matching every time
    const recentUserMsgs = this.getRecentUserMessages(3);
    return recentUserMsgs.some((msg) => looksLikeVoicemailOrIVR(msg));
}
```

## Performance Impact
- **Low** - Current implementation is fine for typical call volumes
- Pattern matching is fast, but called frequently
- Could be more efficient for high-volume scenarios

## Suggested Optimization

```javascript
function isInVoicemailContext() {
    if (this.voicemailDetected) return true;
    
    // Cache the check result for 2 seconds
    if (!this._voicemailContextCheckedAt || Date.now() - this._voicemailContextCheckedAt > 2000) {
        this._voicemailContextCheckedAt = Date.now();
        this._voicemailContextCache = this.getRecentUserMessages(3).some((msg) => looksLikeVoicemailOrIVR(msg));
    }
    
    return this._voicemailContextCache;
}
```

## Benefits
- Reduces repeated pattern matching
- Negligible memory cost
- Still updates frequently enough (every 2 seconds)

## Priority
**LOW** - This is a nice-to-have optimization, not urgent

## Testing
After implementing, verify:
1. Voicemail detection still works correctly
2. No noticeable behavior change
3. Reduced CPU usage (optional - measure if needed)
""",
    },
    {
        "name": "Refactor: Extract Magic Numbers to Constants",
        "list": "WS-Bridge Server",
        "agent": "Vera",
        "tags": ["Vera", "server", "maintainability", "suggestion"],
        "priority": 4,
        "description": """
# 💡 Maintainability: Extract Magic Numbers

## Current Code
**File:** `src/session/patterns.js` (line 99)

```javascript
if (score >= 2) return true;  // What does 2 mean?
```

## Issue
Magic numbers make code less self-documenting and harder to tune.

## Suggested Refactor

```javascript
// At the top of the file
const VOICEMAIL_CONFIDENCE_THRESHOLD = 2;  // Require 2 pattern matches for confidence
const VOICEMAIL_STRONG_MATCH_OVERRIDE = 1; // Single strong match is enough

function looksLikeVoicemailOrIVR(text) {
    const s = (text || '').trim();
    if (!s) return false;

    let score = 0;
    for (const re of VOICEMAIL_IVR_PATTERNS) {
        if (re.test(s)) score += 1;
        if (score >= VOICEMAIL_CONFIDENCE_THRESHOLD) return true;
    }

    // One-match strong override
    if (/\\b(record your message|after the beep|at the tone)\\b/i.test(s)) {
        return true;
    }

    return false;
}
```

## Benefits
- Self-documenting code
- Easy to tune thresholds
- Clear intent

## Priority
**LOW** - Code works fine, this improves readability

## Scope
Could also extract other magic numbers:
- Guard time thresholds (6000ms, 2000ms)
- Turn counts (2, 3, 5)
- Message length limits (50, 10, 140)
""",
    },
    {
        "name": "Enhancement: Add Metrics for Guard Triggers",
        "list": "WS-Bridge Server",
        "agent": "Vera",
        "tags": ["Vera", "server", "observability", "suggestion"],
        "priority": 4,
        "description": """
# 💡 Observability: Add Metrics Tracking

## Current Situation
Guards block end_conversation, but we don't track how often or why.

**Files:** 
- `src/session/deepgram.js` (shouldAllowEndConversation)
- Session stats object

## Suggested Enhancement

### 1. Add stats properties
```javascript
// In session initialization
this.stats.voicemailDetections = 0;
this.stats.endConversationBlocked = 0;
this.stats.endConversationBlockReasons = {};
this.stats.endConversationAllowed = 0;
```

### 2. Track when blocking
```javascript
// In shouldAllowEndConversation()
const check = this.shouldAllowEndConversation(reason);

if (!check.allowed) {
    this.stats.endConversationBlocked++;
    this.stats.endConversationBlockReasons[check.reason] = 
        (this.stats.endConversationBlockReasons[check.reason] || 0) + 1;
    // ... existing logic
} else {
    this.stats.endConversationAllowed++;
}
```

### 3. Track voicemail detection
```javascript
// When detecting voicemail
if (isVoicemail) {
    this.voicemailDetected = true;
    this.remotePartyType = 'voicemail';
    this.stats.voicemailDetections++;  // ✅ ADD THIS
    this.dbg(`[voicemail] detected`);
}
```

## Benefits
- Understand how often guards trigger
- Identify patterns in blocked attempts
- Data-driven threshold tuning
- Better production insights

## Usage
After a call, stats would show:
```json
{
  "voicemailDetections": 1,
  "endConversationBlocked": 3,
  "endConversationBlockReasons": {
    "data_collection_context": 2,
    "call_too_short": 1
  },
  "endConversationAllowed": 1
}
```

## Priority
**LOW** - Add when you need data for tuning
""",
    },
]

# ==================== SCEPTERIQ SUGGESTIONS ====================

scepteriq_suggestions = [
    {
        "name": "Optimization: Single-Pass FAQ Filtering",
        "list": "ScepterIQ App",
        "agent": "Leo",
        "tags": ["Leo", "app", "optimization", "suggestion"],
        "priority": 4,
        "description": """
# 💡 Optimization: Single-Pass FAQ Filtering

## Current Code
**File:** `components/onboarding/faqs-editor.tsx`

```typescript
const activeFaqs = value.filter((faq) => faq.isActive !== false)
const inactiveFaqs = value.filter((faq) => faq.isActive === false)
```

## Issue
- Two separate filter passes over the same array
- For small FAQ lists (< 100), this is fine
- Could be more efficient

## Suggested Optimization

```typescript
const [activeFaqs, inactiveFaqs] = value.reduce<[typeof value, typeof value]>(
  ([active, inactive], faq) => 
    faq.isActive !== false 
      ? [[...active, faq], inactive]
      : [active, [...inactive, faq]],
  [[], []]
)
```

## Performance Impact
- **Current:** O(2n) - two passes
- **Optimized:** O(n) - single pass
- For typical FAQ counts (< 20), the difference is negligible

## Decision
- **Not urgent** - current code is readable and performant enough
- Consider if FAQ lists grow large (> 100 items)

## Priority
**VERY LOW** - Only optimize if you see performance issues
""",
    },
]

# ==================== CREATE TASKS ====================

print("""
╔═══════════════════════════════════════════════════════════╗
║                                                           ║
║   Creating ClickUp Tasks for Code Review Suggestions     ║
║   (Excluding testing recommendations)                    ║
║                                                           ║
╚═══════════════════════════════════════════════════════════╝
""")

print("\n📋 WS-BRIDGE SUGGESTIONS\n")
ws_count = 0
for task in ws_bridge_suggestions:
    if create_task(task['list'], task['name'], task['description'], task['agent'], task['tags'], task['priority']):
        ws_count += 1

print("\n📋 SCEPTERIQ SUGGESTIONS\n")
app_count = 0
for task in scepteriq_suggestions:
    if create_task(task['list'], task['name'], task['description'], task['agent'], task['tags'], task['priority']):
        app_count += 1

print(f"""
╔═══════════════════════════════════════════════════════════╗
║                  SUGGESTIONS ADDED TO CLICKUP             ║
╠═══════════════════════════════════════════════════════════╣
║  WS-Bridge Suggestions: {ws_count}                                  ║
║  ScepterIQ App Suggestions: {app_count}                              ║
║  Total: {ws_count + app_count}                                              ║
╚═══════════════════════════════════════════════════════════╝

All suggestions have been tagged appropriately:
  - Agent tags: Vera (server), Leo (app)
  - Type tags: optimization, maintainability, observability
  - Priority: 4 (Low - nice to have)

These are non-urgent improvements that can be done when time permits.
""")
