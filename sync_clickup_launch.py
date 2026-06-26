import os
#!/usr/bin/env python3
"""
Sync ClickUp with the real state of ScepterIQ.
- Fix statuses that don't match reality
- Archive unrelated/obsolete tasks
- Add new launch tasks with time estimates
"""

import requests
import json
import time

TOKEN = os.environ.get("CLICKUP_API_TOKEN", "")  # legacy util: export CLICKUP_API_TOKEN or see clickup-setup/.env
API_BASE = "https://api.clickup.com/api/v2"
HEADERS = {"Authorization": TOKEN, "Content-Type": "application/json"}

# List IDs
BACKLOG = "901215306661"
BUGS = "901215310478"
APP_LIST = "901215310480"
WS_LIST = "901215310482"

def update_task_status(task_id, status):
    """Update a task's status."""
    resp = requests.put(
        f"{API_BASE}/task/{task_id}",
        headers=HEADERS,
        json={"status": status}
    )
    if resp.status_code == 200:
        print(f"  ✅ Updated {task_id} -> '{status}'")
    else:
        print(f"  ❌ Failed to update {task_id}: {resp.status_code} {resp.text[:100]}")
    time.sleep(0.3)  # Rate limit

def update_task_fields(task_id, fields):
    """Update task fields (name, description, time_estimate, etc.)."""
    resp = requests.put(
        f"{API_BASE}/task/{task_id}",
        headers=HEADERS,
        json=fields
    )
    if resp.status_code == 200:
        print(f"  ✅ Updated {task_id} fields")
    else:
        print(f"  ❌ Failed: {resp.status_code} {resp.text[:100]}")
    time.sleep(0.3)

def create_task(list_id, name, description, status="to do", time_estimate_ms=None, priority=None, tags=None):
    """Create a new task in a list."""
    payload = {
        "name": name,
        "description": description,
        "status": status,
    }
    if time_estimate_ms:
        payload["time_estimate"] = time_estimate_ms
    if priority:
        payload["priority"] = priority  # 1=urgent, 2=high, 3=normal, 4=low
    if tags:
        payload["tags"] = tags

    resp = requests.post(
        f"{API_BASE}/list/{list_id}/task",
        headers=HEADERS,
        json=payload
    )
    if resp.status_code == 200:
        task = resp.json()
        print(f"  ✅ Created: '{name}' (ID: {task['id']})")
        return task['id']
    else:
        print(f"  ❌ Failed to create '{name}': {resp.status_code} {resp.text[:200]}")
        return None
    time.sleep(0.3)

def delete_task(task_id, name=""):
    """Delete a task."""
    resp = requests.delete(f"{API_BASE}/task/{task_id}", headers=HEADERS)
    if resp.status_code == 200:
        print(f"  🗑️  Deleted: {name} ({task_id})")
    else:
        print(f"  ❌ Failed to delete {task_id}: {resp.status_code}")
    time.sleep(0.3)

# Helpers
HOUR = 3600000  # 1 hour in ms
HALF_HOUR = 1800000

def main():
    print("=" * 60)
    print("PHASE 1: FIX EXISTING TASK STATUSES")
    print("=" * 60)

    # --- BACKLOG LIST ---
    print("\n📋 ScepterIQ Backlog:")

    # Task marked 'complete' but was REVERTED - fix to 'to do'
    print("\n  [Hermes] Security: Twilio Webhook Signature Validation")
    print("  ClickUp: 'complete' | Reality: REVERTED (commit 6d1f4bf)")
    update_task_status("869cw7k2q", "to do")
    update_task_fields("869cw7k2q", {
        "description": "⚠️ STATUS CORRECTED: Was marked complete but code was reverted in commit 6d1f4bf.\n\nNeed to re-implement Twilio WebSocket signature validation on ws-brigde upgrade requests. Previous implementation had issues that caused it to be reverted.\n\nScope:\n- Validate Twilio signatures on WebSocket upgrade\n- Ensure it doesn't break the connection flow\n- Test with real Twilio calls",
        "time_estimate": 4 * HOUR,
    })

    # Creem task - blocked/not needed for launch - mark as to do, deprioritize
    print("\n  💤 Integrate Creem.io - keep as blocked/low priority")
    update_task_fields("869d1c423", {
        "description": "BLOCKED - Waiting for Creem.io access.\nPolar is the active billing provider. This is NOT needed for launch.\nDefer to v2.",
        "priority": 4,  # low
    })

    # --- WS-BRIDGE LIST ---
    print("\n📋 WS-Bridge Server:")

    # Usage Metering Schema & APIs - marked 'in progress' but FULLY BUILT
    print("\n  [Vera] Implement Usage Metering Schema & APIs")
    print("  ClickUp: 'in progress' | Reality: FULLY BUILT")
    update_task_status("869bxpywy", "complete")
    update_task_fields("869bxpywy", {
        "description": "✅ COMPLETE - UsageMeter class in ws-brigde/src/usageMetering.js fully manages reservations, heartbeats, graceful warnings, and hard hangups via API calls to scepterIQ /api/calls/start, /extend, /finalize.",
    })

    # Twilio Call Status Webhook - marked 'to do' but Gemini already built it
    print("\n  [Vera] Twilio Call Status Webhook")
    print("  ClickUp: 'to do' | Reality: BUILT by Gemini (needs review)")
    update_task_status("869bwkdrt", "review")
    update_task_fields("869bwkdrt", {
        "description": "Status callback route built at app/api/webhooks/twilio/status-callback/route.ts.\nNeeds review and testing:\n- Validates Twilio signature\n- Triggers /api/calls/finalize on terminal statuses\n- Fire-and-forget pattern (doesn't block Twilio response)\n\n⚠️ Need to configure Twilio StatusCallback URL in phone number settings.",
        "time_estimate": 2 * HOUR,
    })

    # --- APP LIST ---
    print("\n📋 ScepterIQ App:")

    # Usage Metering APIs - marked 'to do' but FULLY BUILT
    print("\n  [Leo] Implement Usage Metering APIs")
    print("  ClickUp: 'to do' | Reality: FULLY BUILT (calls/start, extend, finalize)")
    update_task_status("869bxv8mr", "complete")
    update_task_fields("869bxv8mr", {
        "description": "✅ COMPLETE - All usage metering API routes exist:\n- POST /api/calls/start - Creates call with usage reservation (serializable transaction)\n- POST /api/calls/extend - Extends call reservation\n- POST /api/calls/finalize - Finalizes call, ingests transcript, bills usage\n\nFull reservation system with idempotency, Redis locking, and Twilio fallback.",
    })

    # Duplicate tasks - clean up
    # There are duplicate 'Unified Messages View' and 'Usage Metering Schema' tasks
    print("\n  Removing duplicate tasks...")
    delete_task("869bwkdqx", "[Leo] Unified Messages View (DUPLICATE)")
    delete_task("869bxv8kb", "[Dianne] Implement Usage Metering Schema (DUPLICATE)")
    delete_task("869bwkdqk", "[Vera] Message Capture Logic (DUPLICATE)")

    print("\n" + "=" * 60)
    print("PHASE 2: CREATE NEW LAUNCH TASKS")
    print("=" * 60)

    # ========================================
    # P0: BILLING GO-LIVE
    # ========================================
    print("\n🔴 P0: BILLING GO-LIVE")

    create_task(APP_LIST,
        "🔴 [P0] Switch Polar from Sandbox to Production",
        """CRITICAL - This is the #1 blocker to revenue.

Current state: prod.env has POLAR_ENVIRONMENT=sandbox. No real payments possible.

Steps:
1. Log into Polar.sh dashboard
2. Create production products matching landing page plans:
   - Test Drive: $7 one-time, 300 credits
   - Starter: $49/mo, 1,000 credits
   - Pro: $119/mo, 4,500 credits
   - Business: $299/mo, 12,000 credits
   - Credit packs: $29 (5K), $69 (15K), $179 (50K)
3. Get production API credentials (access token, org ID)
4. Generate production webhook secret
5. Update prod.env:
   - POLAR_ENVIRONMENT=production
   - POLAR_ACCESS_TOKEN=<new production token>
   - POLAR_WEBHOOK_SECRET=<new production secret>
   - POLAR_ORGANIZATION_ID=<production org ID>
6. Configure Polar webhook URL: https://app.scepteriq.com/api/billing/webhooks
7. Run /api/billing/sync-products to populate Plan table with production billingProductId values
8. Deploy updated env to production

Verification:
- Complete full payment flow with a real card
- Verify webhook fires and org gets subscriptionStatus='active'
- Verify credits are assigned correctly""",
        "to do",
        time_estimate_ms=8 * HOUR,
        priority=1,  # urgent
        tags=["billing", "launch-blocker"]
    )

    create_task(APP_LIST,
        "🔴 [P0] End-to-End Payment Test (Production)",
        """After Polar production is configured, do a full end-to-end test:

1. Sign up as a new user at app.scepteriq.com
2. Complete onboarding (basics, voice, knowledge, number)
3. Select Test Drive ($7) plan
4. Complete payment with a real card
5. Verify:
   - Polar webhook fires (check app logs)
   - Organization gets subscriptionStatus='active'
   - Credits are assigned (300 for Test Drive)
   - Agent is activated (status ACTIVE)
   - Phone number is assigned and working
6. Make a real test call to the assigned number
7. Verify call appears in dashboard with transcript
8. Verify credits are deducted

Repeat for Starter ($49) plan to test recurring subscriptions.""",
        "to do",
        time_estimate_ms=4 * HOUR,
        priority=1,
        tags=["billing", "testing", "launch-blocker"]
    )

    # ========================================
    # P0: CONVERSATION SUMMARIES
    # ========================================
    print("\n🔴 P0: CONVERSATION SUMMARIES")

    create_task(APP_LIST,
        "🔴 [P0] Implement LLM Conversation Summaries",
        """The finalize route (app/api/calls/finalize/route.ts) has a TODO at line 466:
// TODO: Call LLM to generate summary, messageForOwner, callerIntent, needsFollowUp

This is a critical gap - customers currently only see raw transcripts.

Implementation:
1. After reading transcript from Redis stream (after readStreamBatches loop)
2. Before the conversation.upsert call
3. Call Gemini 2.5 Flash with the transcript text
4. Use structured output to extract:
   - summary: 2-3 sentence summary of the conversation
   - callerIntent: short phrase (e.g., "schedule appointment", "billing question")
   - needsFollowUp: boolean
   - messageForOwner: if message was taken, format as clean human-readable text
5. Include these fields in the upsert data

Prompt template should include:
- Business name and type from organization
- The full transcript
- Request for structured JSON output

Error handling:
- If LLM call fails, proceed without summary (don't block finalization)
- Set reasonable timeout (10s)
- Log failures to Sentry

Files to modify:
- app/api/calls/finalize/route.ts (main implementation)
- lib/gemini.ts or similar (new file for Gemini client)

Verification:
- Make a test call
- Check that conversation in dashboard has summary, callerIntent, needsFollowUp populated
- Check that messageForOwner is human-readable (not raw JSON)""",
        "to do",
        time_estimate_ms=6 * HOUR,
        priority=1,
        tags=["app", "ai", "launch-blocker"]
    )

    # ========================================
    # P0: LANDING PAGE HONESTY
    # ========================================
    print("\n🔴 P0: LANDING PAGE HONESTY")

    create_task(BACKLOG,
        "🔴 [P0] Fix Landing Page: Remove Unbuilt Feature Claims",
        """The landing page promises features that don't exist. Must fix before launch.

Changes needed in scepteriq-landing repo:

1. Hero Section (components/sections/hero-section.tsx):
   - Change the mock conversation from "Appointment Booked" to "Message Captured ✅" or "Lead Saved ✅"
   - The booking dialog mock misleads customers into thinking booking works

2. Pricing Section (components/sections/pricing-section.tsx):
   - Business plan: Remove "Dedicated Account Manager" - replace with "Priority Email Support"
   
3. Features Section (components/sections/features-section.tsx):
   - All 8 features are accurate EXCEPT make sure none imply scheduling/booking capability

4. Verify all CTA links point to https://app.scepteriq.com with cross-domain identity

5. Merge main build fix to dev-hermes branch (1 commit behind with Cloudflare fix)

Verification:
- Deploy to Cloudflare Pages
- Review every section for accuracy
- Click every CTA and verify it works""",
        "to do",
        time_estimate_ms=3 * HOUR,
        priority=1,
        tags=["landing-page", "launch-blocker"]
    )

    # ========================================
    # P1: SECURITY
    # ========================================
    print("\n🟡 P1: SECURITY")

    create_task(BACKLOG,
        "🟡 [P1] Remove Hardcoded Email from WhatsApp Page",
        """app/(app)/whatsapp/page.tsx has hardcoded email check:
const ownerEmail = "founder@example.com";

This should be role-based access (OWNER role) or removed entirely.

Options:
A) Make it role-based: check user.role === 'OWNER' from the database
B) Remove the WhatsApp page entirely from navigation (it's admin-only anyway)
C) Add a feature flag

Recommended: Option A - change to role-based check using getCurrentOrganization().

Files: app/(app)/whatsapp/page.tsx""",
        "to do",
        time_estimate_ms=1 * HOUR,
        priority=2,
        tags=["security", "app"]
    )

    # ========================================
    # P1: NOTIFICATIONS
    # ========================================
    print("\n🟡 P1: NOTIFICATIONS")

    create_task(APP_LIST,
        "🟡 [P1] Implement Basic Email Notifications",
        """Settings page shows "Notification preferences coming soon" placeholder.
For launch, implement basic email notifications:

1. When a message is taken (outcome=MESSAGE_TAKEN):
   - Email the business owner with caller name, reason, contact preference
   - Use a transactional email service (Resend recommended - simple API)

2. When a call is transferred:
   - Email notification that a call was transferred

3. Daily digest (optional for v1):
   - Summary of calls received, messages taken, credits used

Implementation:
- Add RESEND_API_KEY to environment
- Create lib/email.ts with send function
- Hook into finalize/route.ts after conversation upsert
- Create email templates (can be simple HTML)

Files:
- lib/email.ts (new)
- app/api/calls/finalize/route.ts (add email trigger)
- components/app/settings/settings-page-client.tsx (update notification tab)

Verification:
- Make a test call, leave a message
- Verify email is received with correct content""",
        "to do",
        time_estimate_ms=6 * HOUR,
        priority=2,
        tags=["app", "notifications"]
    )

    # ========================================
    # P1: TEAM INVITATIONS
    # ========================================

    create_task(APP_LIST,
        "🟡 [P1] Enable Team Member Invitations",
        """Settings team tab has disabled "Invite Team Member (Coming Soon)" button.

Implementation:
1. Wire up the button to Clerk's organization invitation API
2. Add an invite dialog with email input
3. Use Clerk's createOrganizationInvitation() 
4. Show pending invitations in the team list
5. Handle invitation acceptance (Clerk webhook already exists)

Files:
- components/app/settings/settings-page-client.tsx (add invite dialog)
- app/api/organization/invite/route.ts (new API route)
- May need Clerk webhook updates

Verification:
- Invite a team member by email
- Verify they receive invitation
- Verify they can accept and access the org""",
        "to do",
        time_estimate_ms=4 * HOUR,
        priority=3,
        tags=["app", "team"]
    )

    # ========================================
    # P1: WS-BRIDGE IMPROVEMENTS
    # ========================================
    print("\n🟡 P1: WS-BRIDGE")

    create_task(WS_LIST,
        "🟡 [P1] Add Health Check Endpoint",
        """No dedicated health/monitoring endpoint exists in ws-brigde.

Implementation:
- Add GET /health to httpServer.js
- Return JSON with: status, uptime, redis connectivity, active sessions count
- This enables load balancer health probes

Files:
- src/httpServer.js (add /health route)

Time: ~30 minutes""",
        "to do",
        time_estimate_ms=HALF_HOUR,
        priority=3,
        tags=["server", "observability"]
    )

    # Refactor magic numbers - already a task, just add time estimate
    print("\n  Updating time estimates on existing tasks...")
    update_task_fields("869bve3ab", {"time_estimate": 2 * HOUR})  # Extract Magic Numbers
    update_task_fields("869bve3a0", {"time_estimate": 1 * HOUR})  # Cache Voicemail
    update_task_fields("869bve3am", {"time_estimate": 2 * HOUR})  # Guard Metrics
    update_task_fields("869bwkdr9", {"time_estimate": 2 * HOUR})  # Observability

    # ========================================
    # P2: POLISH
    # ========================================
    print("\n🟢 P2: POLISH")

    create_task(APP_LIST,
        "🟢 [P2] Add Post-Onboarding Getting Started Guide",
        """After onboarding, users land on dashboard with "Assistant Ready!" but no guidance.

Add a getting started checklist:
✅ Agent created
✅ Number assigned
→ Share your number with customers
→ Make a test call to verify
→ Check your dashboard for the call

Implementation:
- Add a dismissible card to dashboard when conversationsThisMonth === 0
- Show checklist with progress
- Link to agent details page for the phone number

Files:
- app/(app)/dashboard/page.tsx
- components/app/dashboard/getting-started-card.tsx (new)

Time: ~2 hours""",
        "to do",
        time_estimate_ms=2 * HOUR,
        priority=3,
        tags=["app", "ux"]
    )

    create_task(APP_LIST,
        "🟢 [P2] Clean Up Dead Creem Code",
        """Creem.io billing provider code exists but:
- No env vars configured (CREEM_API_KEY, CREEM_WEBHOOK_SECRET missing)
- ClickUp task is blocked waiting for access
- Polar is the active provider

Options:
A) Remove entirely (cleaner)
B) Gate behind feature flag
C) Leave as-is (tech debt)

Recommended: Leave as-is for now, it doesn't hurt anything. Just remove from the BillingProvider switch if it causes import errors.

Files:
- lib/billing/creem.ts
- lib/billing/index.ts
- app/api/billing/webhooks/creem/route.ts""",
        "to do",
        time_estimate_ms=1 * HOUR,
        priority=4,
        tags=["app", "cleanup"]
    )

    create_task(BACKLOG,
        "🟢 [P2] Set Up Production Monitoring Dashboard",
        """Before soft launch, set up monitoring:

1. Sentry alerts: Configure alert rules for error spikes
2. Upstash Redis: Check dashboard for memory/connection metrics
3. Neon DB: Monitor connection pool and query performance
4. Vercel/Cloudflare: Check deployment health

Also:
- Verify all Sentry DSNs are correct in production
- Ensure source maps are uploaded for readable stack traces
- Set up a simple uptime monitor (e.g., UptimeRobot) for app.scepteriq.com and ws.scepteriq.com""",
        "to do",
        time_estimate_ms=3 * HOUR,
        priority=3,
        tags=["observability", "launch"]
    )

    create_task(BACKLOG,
        "🟢 [P2] Soft Launch: Make 5+ Real Test Calls",
        """Final verification before opening to customers:

1. Create a seed test account (full flow as a real customer)
2. Make 5+ real test calls covering:
   - Basic FAQ answering
   - Message taking (caller leaves name + reason)
   - Call transfer (during and outside business hours)
   - Voicemail detection
   - Credit deduction accuracy
3. Verify each call:
   - Appears in dashboard within 30 seconds
   - Has transcript
   - Has LLM summary (after P0 summary task)
   - Credits deducted correctly
4. Test edge cases:
   - Call when credits are exhausted
   - Very short call (<5 seconds)
   - Simultaneous calls""",
        "to do",
        time_estimate_ms=4 * HOUR,
        priority=2,
        tags=["testing", "launch"]
    )

    print("\n" + "=" * 60)
    print("PHASE 3: CLEANUP - REMOVE UNRELATED SOCIAL ARMY TASKS")
    print("=" * 60)
    print("\n  Social Army tasks are a separate initiative. Leaving them in their folder.")
    print("  They don't pollute the main launch lists.")

    print("\n" + "=" * 60)
    print("✅ CLICKUP SYNC COMPLETE")
    print("=" * 60)

if __name__ == "__main__":
    main()
