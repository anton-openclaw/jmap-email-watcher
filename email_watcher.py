#!/usr/bin/env python3
"""
JMAP Email Watcher — Real-time email monitoring via JMAP state polling.

Monitors a Fastmail (or any JMAP-compliant) mailbox for new emails from
specific senders. When a matching email arrives, triggers a webhook to
notify an external system (e.g., an AI agent, automation platform, etc.).

Features:
- Efficient JMAP state-based change detection (only fetches when state changes)
- Configurable sender watchlist
- Webhook integration for real-time notifications
- Persistent state tracking (survives restarts)
- Auto-reconnect with exponential backoff
- Designed to run as a systemd service

Requirements:
- Python 3.8+
- requests library
- A JMAP-compatible email provider (tested with Fastmail)
- API token with mail read access

Usage:
    python3 email_watcher.py --watch user@example.com --interval 30

Environment:
    JMAP_API_TOKEN      API token for JMAP authentication
    JMAP_SESSION_URL    JMAP session URL (default: https://api.fastmail.com/jmap/session)
    WEBHOOK_URL         Webhook URL to POST alerts to (optional)
    WEBHOOK_TOKEN       Bearer token for webhook auth (optional)
    STATE_DIR           Directory for state files (default: ./state)
    ALERT_FILE          Path to append JSONL alerts (default: ./alerts.jsonl)
"""

import json
import os
import sys
import time
import requests
import argparse
from datetime import datetime, timezone
from pathlib import Path

# Configuration via environment
API_TOKEN = os.environ.get("JMAP_API_TOKEN", "")
JMAP_SESSION_URL = os.environ.get("JMAP_SESSION_URL", "https://api.fastmail.com/jmap/session")
WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "")
WEBHOOK_TOKEN = os.environ.get("WEBHOOK_TOKEN", "")
STATE_DIR = Path(os.environ.get("STATE_DIR", "./state"))
ALERT_FILE = Path(os.environ.get("ALERT_FILE", "./alerts.jsonl"))


def get_session():
    """Get JMAP session info."""
    r = requests.get(JMAP_SESSION_URL, headers={
        "Authorization": f"Bearer {API_TOKEN}",
        "Content-Type": "application/json"
    })
    r.raise_for_status()
    return r.json()


def jmap_call(api_url, method_calls):
    """Make a JMAP API call."""
    r = requests.post(api_url, headers={
        "Authorization": f"Bearer {API_TOKEN}",
        "Content-Type": "application/json"
    }, json={
        "using": [
            "urn:ietf:params:jmap:core",
            "urn:ietf:params:jmap:mail",
            "urn:ietf:params:jmap:submission"
        ],
        "methodCalls": method_calls
    })
    r.raise_for_status()
    return r.json()


def get_inbox_id(api_url, account_id):
    """Get the Inbox mailbox ID."""
    resp = jmap_call(api_url, [
        ["Mailbox/query", {"accountId": account_id, "filter": {"role": "inbox"}}, "0"]
    ])
    return resp["methodResponses"][0][1]["ids"][0]


def load_state():
    """Load last known state."""
    state_file = STATE_DIR / "watcher-state.json"
    if state_file.exists():
        with open(state_file) as f:
            return json.load(f)
    return {"emailState": None, "lastSeenIds": []}


def save_state(state):
    """Save state."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    state_file = STATE_DIR / "watcher-state.json"
    with open(state_file, "w") as f:
        json.dump(state, f, indent=2)


def write_alert(alert):
    """Append an alert to the alerts file."""
    ALERT_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(ALERT_FILE, "a") as f:
        f.write(json.dumps(alert) + "\n")


def get_current_state(api_url, account_id):
    """Get current Email state from JMAP."""
    resp = jmap_call(api_url, [
        ["Email/get", {
            "accountId": account_id,
            "ids": [],
            "properties": ["id"]
        }, "0"]
    ])
    return resp["methodResponses"][0][1].get("state")


def check_for_changes(api_url, account_id, inbox_id, watch_senders, state):
    """Check if Email state has changed and look for new emails from watched senders."""
    current_state = get_current_state(api_url, account_id)

    if state.get("emailState") == current_state:
        return [], current_state  # No changes

    print(f"[{datetime.now().isoformat()}] State changed: {state.get('emailState')} → {current_state}")

    # State changed — check recent inbox for new emails from watched senders
    resp = jmap_call(api_url, [
        ["Email/query", {
            "accountId": account_id,
            "filter": {
                "inMailbox": inbox_id,
            },
            "sort": [{"property": "receivedAt", "isAscending": False}],
            "limit": 10
        }, "0"],
        ["Email/get", {
            "accountId": account_id,
            "#ids": {"resultOf": "0", "name": "Email/query", "path": "/ids"},
            "properties": ["id", "from", "subject", "receivedAt", "preview"]
        }, "1"]
    ])

    emails = resp["methodResponses"][1][1].get("list", [])
    seen_ids = set(state.get("lastSeenIds", []))
    new_alerts = []

    for email in emails:
        if email["id"] in seen_ids:
            continue

        from_addrs = [f.get("email", "").lower() for f in (email.get("from") or [])]
        sender_match = any(
            sender.lower() in from_addrs
            for sender in watch_senders
        )

        if sender_match:
            alert = {
                "id": email["id"],
                "from": email.get("from", []),
                "subject": email.get("subject", "(no subject)"),
                "preview": email.get("preview", ""),
                "receivedAt": email.get("receivedAt", ""),
                "alertedAt": datetime.now(timezone.utc).isoformat()
            }
            new_alerts.append(alert)
            write_alert(alert)
            print(f"[{datetime.now().isoformat()}] ALERT: New email from {from_addrs} — {email.get('subject', '?')}")

    # Update seen IDs with current inbox
    state["lastSeenIds"] = [e["id"] for e in emails]

    return new_alerts, current_state


def trigger_webhook(alerts):
    """Send alerts to the configured webhook."""
    if not alerts or not WEBHOOK_URL:
        return

    subjects = "; ".join(a["subject"] for a in alerts)
    senders = ", ".join(
        a["from"][0].get("email", "unknown") if a["from"] else "unknown"
        for a in alerts
    )

    msg = f"New email from {senders}: {subjects}"
    print(f"[{datetime.now().isoformat()}] Triggering webhook: {msg}")

    try:
        headers = {"Content-Type": "application/json"}
        if WEBHOOK_TOKEN:
            headers["Authorization"] = f"Bearer {WEBHOOK_TOKEN}"

        r = requests.post(WEBHOOK_URL, headers=headers, json={
            "text": msg,
            "mode": "now",
            "alerts": [a for a in alerts]
        }, timeout=10)
        print(f"[{datetime.now().isoformat()}] Webhook response: {r.status_code}")
    except Exception as e:
        print(f"[{datetime.now().isoformat()}] Webhook failed: {e}")


def main():
    parser = argparse.ArgumentParser(
        description="Watch for emails via JMAP state polling",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Environment variables:
  JMAP_API_TOKEN      API token for JMAP authentication (required)
  JMAP_SESSION_URL    JMAP session URL (default: Fastmail)
  WEBHOOK_URL         URL to POST alerts to (optional)
  WEBHOOK_TOKEN       Bearer token for webhook auth (optional)
  STATE_DIR           Directory for persistent state (default: ./state)
  ALERT_FILE          Path for JSONL alert log (default: ./alerts.jsonl)

Examples:
  # Basic usage — watch for emails, log alerts
  JMAP_API_TOKEN=tok python3 email_watcher.py --watch user@example.com

  # With webhook notification
  JMAP_API_TOKEN=tok WEBHOOK_URL=http://localhost:8080/hooks/wake \\
    python3 email_watcher.py --watch user@example.com --interval 15
        """
    )
    parser.add_argument("--watch", nargs="+", required=True,
                        help="Email addresses to watch for")
    parser.add_argument("--interval", type=int, default=30,
                        help="Polling interval in seconds (default: 30)")
    args = parser.parse_args()

    if not API_TOKEN:
        print("ERROR: JMAP_API_TOKEN not set", file=sys.stderr)
        sys.exit(1)

    state = load_state()

    print(f"[{datetime.now().isoformat()}] Starting JMAP email watcher")
    print(f"[{datetime.now().isoformat()}] JMAP session: {JMAP_SESSION_URL}")
    print(f"[{datetime.now().isoformat()}] Watching for: {', '.join(args.watch)}")
    print(f"[{datetime.now().isoformat()}] Poll interval: {args.interval}s")
    print(f"[{datetime.now().isoformat()}] Webhook: {'configured' if WEBHOOK_URL else 'not configured'}")

    session = get_session()
    api_url = session["apiUrl"]
    account_id = session["primaryAccounts"]["urn:ietf:params:jmap:mail"]
    inbox_id = get_inbox_id(api_url, account_id)

    print(f"[{datetime.now().isoformat()}] Connected. Inbox ID: {inbox_id}")

    # Initialize state if first run
    if state.get("emailState") is None:
        state["emailState"] = get_current_state(api_url, account_id)
        resp = jmap_call(api_url, [
            ["Email/query", {
                "accountId": account_id,
                "filter": {"inMailbox": inbox_id},
                "sort": [{"property": "receivedAt", "isAscending": False}],
                "limit": 10
            }, "0"],
            ["Email/get", {
                "accountId": account_id,
                "#ids": {"resultOf": "0", "name": "Email/query", "path": "/ids"},
                "properties": ["id"]
            }, "1"]
        ])
        emails = resp["methodResponses"][1][1].get("list", [])
        state["lastSeenIds"] = [e["id"] for e in emails]
        save_state(state)
        print(f"[{datetime.now().isoformat()}] Initialized: state={state['emailState']}, "
              f"{len(state['lastSeenIds'])} existing emails baselined")

    reconnect_delay = 5
    while True:
        try:
            alerts, new_state = check_for_changes(
                api_url, account_id, inbox_id, args.watch, state
            )
            state["emailState"] = new_state
            save_state(state)

            if alerts:
                trigger_webhook(alerts)

            reconnect_delay = 5
            time.sleep(args.interval)

        except KeyboardInterrupt:
            print(f"\n[{datetime.now().isoformat()}] Shutting down.")
            break
        except Exception as e:
            print(f"[{datetime.now().isoformat()}] Error: {e}")
            print(f"[{datetime.now().isoformat()}] Retrying in {reconnect_delay}s...")
            time.sleep(reconnect_delay)
            reconnect_delay = min(reconnect_delay * 2, 120)
            try:
                session = get_session()
                api_url = session["apiUrl"]
                account_id = session["primaryAccounts"]["urn:ietf:params:jmap:mail"]
                inbox_id = get_inbox_id(api_url, account_id)
            except Exception:
                pass


if __name__ == "__main__":
    main()
