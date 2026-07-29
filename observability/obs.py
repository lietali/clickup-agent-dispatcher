#!/usr/bin/env python3
"""
obs.py — READ-ONLY observability CLI for ScepterIQ hats.

One entry point that gives hats direct, read-only access to live product/ops
signals (supports the incident-reflex playbook). Credentials load from the
gitignored observability.env (see observability.env.example). This tool NEVER
writes — every call is a GET/read query.

Tool -> hat mapping (enforced by convention + the per-hat launcher wrapper, see
observability/README.md):
  sentry   (errors/incidents)      -> Leo (app), Vera (server), Quinn (ops)
  posthog  (product analytics)     -> Leo (app), Marcus (copy), Sarah (seo)
  grafana  (ops metrics/alerts)    -> Quinn (ops)              [uses gcx, see README]
  ga4      (traffic)               -> Sarah (seo), Marcus (copy)
  gsc      (search performance)    -> Sarah (seo), Marcus (copy)

Usage:
  obs.py sentry issues [--project P] [--days N] [--json]
  obs.py posthog events [--days N]
  obs.py posthog query "<HogQL>"
  obs.py ga4 sessions [--property app|landing] [--days N]
  obs.py gsc queries  [--property domain|url]  [--days N]
  obs.py check                 # verify every configured tool read-only, one line each

Deps: requests + google-auth (pinned in ../requirements.txt). Runs from the shared
/opt/data/.claude/venv. No secret is printed; only aggregate/non-secret output.
"""
import argparse
import datetime
import json
import os
import sys
import urllib.parse

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
CLICKUP_SETUP = os.path.dirname(HERE)
ENV_FILE = os.path.join(CLICKUP_SETUP, "observability.env")


def _load_env(path=ENV_FILE):
    if not os.path.exists(path):
        return
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


_load_env()


def _need(*keys):
    missing = [k for k in keys if not os.environ.get(k)]
    if missing:
        print(f"❌ missing {', '.join(missing)} in observability.env", file=sys.stderr)
        sys.exit(2)


# --------------------------------------------------------------------------- Sentry
def _sentry_stats_period(days):
    """Map a day count onto a statsPeriod the Sentry API actually accepts.

    The project-issues endpoint only allows '', '24h' and '14d'. Any other
    value — including the '7d' you get from `--days 7` — is rejected with
    HTTP 400 "Invalid stats_period". Snap to the nearest supported window
    rather than building an invalid one.
    """
    return "24h" if days is not None and days <= 1 else "14d"


def sentry_issues(project=None, days=14, limit=10, as_json=False):
    _need("SENTRY_AUTH_TOKEN", "SENTRY_ORG")
    tok = os.environ["SENTRY_AUTH_TOKEN"]
    org = os.environ["SENTRY_ORG"]
    base = os.environ.get("SENTRY_REGION_URL", "https://sentry.io").rstrip("/")
    projects = [project] if project else [p.strip() for p in os.environ.get("SENTRY_PROJECTS", "").split(",") if p.strip()]
    H = {"Authorization": f"Bearer {tok}"}
    period = _sentry_stats_period(days)
    collected = []
    for proj in projects:
        q = urllib.parse.urlencode({"query": "is:unresolved", "statsPeriod": period, "limit": limit})
        r = requests.get(f"{base}/api/0/projects/{org}/{proj}/issues/?{q}", headers=H, timeout=25)
        if r.status_code != 200:
            # In --json mode keep stdout pure JSON so machine callers can parse
            # it; per-project diagnostics go to stderr instead.
            print(f"[{proj}] ❌ HTTP {r.status_code}: {r.text[:120]}",
                  file=sys.stderr if as_json else sys.stdout)
            continue
        issues = r.json()
        if as_json:
            # Stamp the project slug on each issue: consumers route on it, and
            # the per-project grouping is lost once the lists are merged.
            for i in issues:
                if not i.get("project"):
                    i["project"] = {"slug": proj}
            collected.extend(issues)
            continue
        print(f"\n[{proj}] {len(issues)} unresolved, last {period}:")
        for i in issues:
            print(f"  • [{i.get('count','?')}x] {i.get('title','')[:90]}  (last {i.get('lastSeen','?')[:10]})")
        if not issues:
            print("  (clean)")
    if as_json:
        print(json.dumps(collected))


# --------------------------------------------------------------------------- PostHog
def _posthog_ctx():
    _need("POSTHOG_API_KEY", "POSTHOG_PROJECT_ID")
    return (os.environ["POSTHOG_API_KEY"], os.environ["POSTHOG_PROJECT_ID"],
            os.environ.get("POSTHOG_HOST", "https://us.posthog.com").rstrip("/"))


def posthog_query(hogql):
    key, pid, host = _posthog_ctx()
    H = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    r = requests.post(f"{host}/api/projects/{pid}/query/", headers=H,
                      json={"query": {"kind": "HogQLQuery", "query": hogql}}, timeout=30)
    if r.status_code != 200:
        print(f"❌ HTTP {r.status_code}: {r.text[:200]}"); sys.exit(1)
    data = r.json()
    cols = data.get("columns") or []
    print("  " + " | ".join(str(c) for c in cols))
    for row in data.get("results", []):
        print("  " + " | ".join(str(x) for x in row))


def posthog_events(days=7):
    posthog_query(f"select count() as events, count(distinct distinct_id) as users "
                  f"from events where timestamp > now() - interval {int(days)} day")


# --------------------------------------------------------------------------- Google (GA4 + GSC)
def _google_token(scopes):
    _need("GOOGLE_APPLICATION_CREDENTIALS")
    from google.oauth2 import service_account
    import google.auth.transport.requests as gart
    creds = service_account.Credentials.from_service_account_file(
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"], scopes=scopes)
    creds.refresh(gart.Request())
    return creds.token


def ga4_sessions(which="app", days=7):
    key = f"GA4_PROPERTY_ID_{which.upper()}"
    _need(key)
    pid = os.environ[key]
    tok = _google_token(["https://www.googleapis.com/auth/analytics.readonly"])
    H = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}
    body = {"dateRanges": [{"startDate": f"{int(days)}daysAgo", "endDate": "today"}],
            "metrics": [{"name": "sessions"}, {"name": "activeUsers"}, {"name": "screenPageViews"}]}
    r = requests.post(f"https://analyticsdata.googleapis.com/v1beta/properties/{pid}:runReport",
                      headers=H, json=body, timeout=25)
    if r.status_code != 200:
        print(f"❌ GA4 {which} HTTP {r.status_code}: {r.text[:160]}"); sys.exit(1)
    rows = r.json().get("rows", [])
    if not rows:
        print(f"GA4 {which} ({pid}) — 0 sessions last {days}d"); return
    m = rows[0]["metricValues"]
    print(f"GA4 {which} ({pid}) — {days}d sessions={m[0]['value']} users={m[1]['value']} pageviews={m[2]['value']}")


def gsc_queries(which="domain", days=7, limit=10):
    key = "GSC_PROPERTY_DOMAIN" if which == "domain" else "GSC_PROPERTY_URL"
    _need(key)
    site = os.environ[key]
    tok = _google_token(["https://www.googleapis.com/auth/webmasters.readonly"])
    H = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}
    today = datetime.date.today()
    body = {"startDate": (today - datetime.timedelta(days=int(days))).isoformat(),
            "endDate": today.isoformat(), "dimensions": ["query"], "rowLimit": limit}
    r = requests.post(
        f"https://www.googleapis.com/webmasters/v3/sites/{urllib.parse.quote(site, safe='')}/searchAnalytics/query",
        headers=H, json=body, timeout=25)
    if r.status_code != 200:
        print(f"❌ GSC {which} HTTP {r.status_code}: {r.text[:160]}"); sys.exit(1)
    rows = r.json().get("rows", [])
    print(f"GSC {which} ({site}) — top queries last {days}d:")
    if not rows:
        print("  (no query data)"); return
    for row in rows:
        print(f"  '{row['keys'][0]}'  clicks={row.get('clicks')} impr={row.get('impressions')}")


# --------------------------------------------------------------------------- check
def check_all():
    """One-line read-only health line per configured tool (for smoke/CI)."""
    ok = True
    # Sentry
    if os.environ.get("SENTRY_AUTH_TOKEN"):
        try:
            base = os.environ.get("SENTRY_REGION_URL", "https://sentry.io").rstrip("/")
            r = requests.get(f"{base}/api/0/projects/", headers={"Authorization": f"Bearer {os.environ['SENTRY_AUTH_TOKEN']}"}, timeout=15)
            print(f"sentry:  {'✅' if r.status_code==200 else '❌ '+str(r.status_code)}  ({len(r.json())} projects)" if r.status_code==200 else f"sentry:  ❌ {r.status_code}")
            ok &= r.status_code == 200
        except Exception as e:
            print(f"sentry:  ❌ {e}"); ok = False
    else:
        print("sentry:  – not configured")
    # PostHog
    if os.environ.get("POSTHOG_API_KEY"):
        try:
            key, pid, host = _posthog_ctx()
            r = requests.get(f"{host}/api/projects/{pid}/", headers={"Authorization": f"Bearer {key}"}, timeout=15)
            print(f"posthog: {'✅' if r.status_code==200 else '❌ '+str(r.status_code)}")
            ok &= r.status_code == 200
        except Exception as e:
            print(f"posthog: ❌ {e}"); ok = False
    else:
        print("posthog: – not configured")
    # GA4
    if os.environ.get("GA4_PROPERTY_ID_APP") or os.environ.get("GA4_PROPERTY_ID_LANDING"):
        try:
            tok = _google_token(["https://www.googleapis.com/auth/analytics.readonly"])
            print(f"ga4:     {'✅' if tok else '❌'}  (token minted)")
        except Exception as e:
            print(f"ga4:     ❌ {e}"); ok = False
    else:
        print("ga4:     – not configured")
    # GSC
    if os.environ.get("GSC_PROPERTY_DOMAIN") or os.environ.get("GSC_PROPERTY_URL"):
        try:
            tok = _google_token(["https://www.googleapis.com/auth/webmasters.readonly"])
            print(f"gsc:     {'✅' if tok else '❌'}  (token minted)")
        except Exception as e:
            print(f"gsc:     ❌ {e}"); ok = False
    else:
        print("gsc:     – not configured")
    # Grafana (delegated to gcx — see README)
    print("grafana: → use gcx (see observability/README.md); OAuth, not in observability.env")
    sys.exit(0 if ok else 1)


def main():
    ap = argparse.ArgumentParser(description="Read-only observability CLI for hats.")
    sub = ap.add_subparsers(dest="tool", required=True)

    s = sub.add_parser("sentry"); ss = s.add_subparsers(dest="cmd", required=True)
    si = ss.add_parser("issues"); si.add_argument("--project"); si.add_argument("--days", type=int, default=14)
    si.add_argument("--json", action="store_true", dest="as_json",
                    help="emit raw issue JSON on stdout (for machine consumers, e.g. the inbound watcher)")

    p = sub.add_parser("posthog"); ps = p.add_subparsers(dest="cmd", required=True)
    pe = ps.add_parser("events"); pe.add_argument("--days", type=int, default=7)
    pq = ps.add_parser("query"); pq.add_argument("hogql")

    g = sub.add_parser("ga4"); gs = g.add_subparsers(dest="cmd", required=True)
    gse = gs.add_parser("sessions"); gse.add_argument("--property", choices=["app", "landing"], default="app"); gse.add_argument("--days", type=int, default=7)

    c = sub.add_parser("gsc"); cs = c.add_subparsers(dest="cmd", required=True)
    cq = cs.add_parser("queries"); cq.add_argument("--property", choices=["domain", "url"], default="domain"); cq.add_argument("--days", type=int, default=7)

    sub.add_parser("check")

    a = ap.parse_args()
    if a.tool == "sentry" and a.cmd == "issues":
        sentry_issues(a.project, a.days, as_json=a.as_json)
    elif a.tool == "posthog" and a.cmd == "events":
        posthog_events(a.days)
    elif a.tool == "posthog" and a.cmd == "query":
        posthog_query(a.hogql)
    elif a.tool == "ga4" and a.cmd == "sessions":
        ga4_sessions(a.property, a.days)
    elif a.tool == "gsc" and a.cmd == "queries":
        gsc_queries(a.property, a.days)
    elif a.tool == "check":
        check_all()


if __name__ == "__main__":
    main()
