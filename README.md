# JMAP Email Watcher

A lightweight Python daemon that monitors a JMAP-compatible mailbox (e.g., Fastmail) for new emails from specific senders and triggers webhook notifications when they arrive.

## Why?

Most email monitoring solutions either:
- Poll IMAP every N minutes (heavy, slow)
- Require complex OAuth + Pub/Sub setup (Google Workspace)
- Need a full email client library

This uses [JMAP](https://jmap.io/) (RFC 8620) state tracking to efficiently detect new emails with minimal API calls. On each poll cycle, it makes a single lightweight call to check if the mailbox state has changed. Full inbox queries only happen when something actually changed.

## Features

- **Efficient**: Only fetches email details when JMAP state actually changes
- **Sender filtering**: Watch for emails from specific addresses
- **Webhook integration**: POST alerts to any HTTP endpoint when matching emails arrive
- **Persistent state**: Tracks seen emails across restarts (no duplicate alerts)
- **Auto-reconnect**: Exponential backoff on failures
- **JSONL alert log**: Append-only log of all detected emails
- **Systemd-ready**: Runs as a background service

## Requirements

- Python 3.8+
- `requests` library (`pip install requests`)
- A JMAP-compatible email provider (tested with [Fastmail](https://www.fastmail.com/))
- An API token with mail read access

## Quick Start

```bash
# Install dependency
pip install requests

# Set your JMAP API token
export JMAP_API_TOKEN="your-fastmail-api-token"

# Watch for emails from a specific sender
python3 email_watcher.py --watch colleague@example.com

# With webhook notifications
export WEBHOOK_URL="http://localhost:8080/hooks/wake"
export WEBHOOK_TOKEN="your-webhook-secret"
python3 email_watcher.py --watch colleague@example.com --interval 15
```

## Configuration

All configuration is via environment variables and CLI arguments.

### Environment Variables

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `JMAP_API_TOKEN` | Yes | — | API token for JMAP authentication |
| `JMAP_SESSION_URL` | No | `https://api.fastmail.com/jmap/session` | JMAP session endpoint |
| `WEBHOOK_URL` | No | — | URL to POST alerts to |
| `WEBHOOK_TOKEN` | No | — | Bearer token for webhook auth |
| `STATE_DIR` | No | `./state` | Directory for persistent state files |
| `ALERT_FILE` | No | `./alerts.jsonl` | Path for JSONL alert log |

### CLI Arguments

| Argument | Required | Default | Description |
|----------|----------|---------|-------------|
| `--watch` | Yes | — | Email address(es) to watch for (space-separated) |
| `--interval` | No | `30` | Polling interval in seconds |

## How It Works

1. **Connect**: Authenticates with the JMAP server and identifies the Inbox
2. **Baseline**: On first run, records the current email state and inbox contents (no alerts for existing emails)
3. **Poll**: Every `--interval` seconds, checks if the JMAP Email state has changed
4. **Detect**: If state changed, fetches the 10 most recent inbox emails and compares against seen IDs
5. **Alert**: For new emails matching watched senders:
   - Appends to the JSONL alert file
   - POSTs to the webhook URL (if configured)
6. **Persist**: Saves state after each cycle (survives restarts)

### JMAP State Tracking

JMAP assigns a state string to each data type (Email, Mailbox, etc.). This state changes whenever any email is created, updated, or deleted. By comparing the current state to the last known state, we can skip full inbox queries on ~95% of poll cycles — making this very lightweight even at short intervals.

## Systemd Service

To run as a persistent background service:

```ini
# /etc/systemd/user/email-watcher.service
# (or ~/.config/systemd/user/email-watcher.service)

[Unit]
Description=JMAP Email Watcher
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
Environment=PYTHONUNBUFFERED=1
EnvironmentFile=%h/.config/email-watcher.env
ExecStart=/usr/bin/python3 /path/to/email_watcher.py --watch user@example.com
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
```

Create the env file:

```bash
# ~/.config/email-watcher.env
JMAP_API_TOKEN=your-token-here
WEBHOOK_URL=http://localhost:8080/hooks/wake
WEBHOOK_TOKEN=your-webhook-secret
STATE_DIR=/path/to/state
ALERT_FILE=/path/to/alerts.jsonl
```

Enable and start:

```bash
systemctl --user daemon-reload
systemctl --user enable email-watcher.service
systemctl --user start email-watcher.service
```

## Webhook Payload

When a matching email is detected, the webhook receives:

```json
{
  "text": "New email from user@example.com: Subject line here",
  "mode": "now",
  "alerts": [
    {
      "id": "email-id",
      "from": [{"name": "User Name", "email": "user@example.com"}],
      "subject": "Subject line here",
      "preview": "First 256 chars of email body...",
      "receivedAt": "2026-01-15T10:30:00Z",
      "alertedAt": "2026-01-15T10:30:15Z"
    }
  ]
}
```

## JMAP Providers

Tested with:
- [Fastmail](https://www.fastmail.com/) ✅

Should work with any RFC 8620 compliant JMAP server. Set `JMAP_SESSION_URL` to your provider's session endpoint.

## License

MIT
