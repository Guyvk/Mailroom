"""Read-only Gmail export.

Fetches the last 2000 sent messages and every inbox message from the past 14
days, writing each set to a local JSON file. Uses the gmail.readonly scope, so
the OAuth token itself cannot draft, send, label, or delete anything.
"""

import base64
import json
import os
import sys
from datetime import datetime, timedelta, timezone

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
HERE = os.path.dirname(os.path.abspath(__file__))
CREDENTIALS_FILE = os.path.join(HERE, "credentials.json")
TOKEN_FILE = os.path.join(HERE, "token.json")
SENT_FILE = os.path.join(HERE, "sent_messages.json")
INBOX_FILE = os.path.join(HERE, "inbox_messages.json")

SENT_LIMIT = 2000
INBOX_DAYS = 14

HEADERS_WANTED = {
    "from", "to", "cc", "bcc", "subject", "date",
    "message-id", "in-reply-to", "references",
}


def get_service():
    creds = None
    if os.path.exists(TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_FILE, "w") as f:
            f.write(creds.to_json())
        os.chmod(TOKEN_FILE, 0o600)
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def list_message_ids(service, query, limit=None):
    """Page through messages.list, collecting ids up to limit."""
    ids = []
    page_token = None
    while True:
        req = service.users().messages().list(
            userId="me",
            q=query,
            maxResults=500,
            pageToken=page_token,
        )
        resp = req.execute()
        for m in resp.get("messages", []):
            ids.append(m["id"])
            if limit and len(ids) >= limit:
                return ids
        page_token = resp.get("nextPageToken")
        if not page_token:
            return ids


def decode_body(data):
    if not data:
        return ""
    return base64.urlsafe_b64decode(data.encode("ascii")).decode("utf-8", "replace")


def extract_bodies(payload):
    """Walk the MIME tree, returning (text_plain, text_html)."""
    plain, html = [], []

    def walk(part):
        mime = part.get("mimeType", "")
        body = part.get("body", {})
        if part.get("parts"):
            for sub in part["parts"]:
                walk(sub)
        elif mime == "text/plain":
            plain.append(decode_body(body.get("data")))
        elif mime == "text/html":
            html.append(decode_body(body.get("data")))

    walk(payload)
    return "\n".join(plain).strip(), "\n".join(html).strip()


def simplify(msg):
    payload = msg.get("payload", {})
    headers = {
        h["name"].lower(): h["value"]
        for h in payload.get("headers", [])
        if h["name"].lower() in HEADERS_WANTED
    }
    plain, html = extract_bodies(payload)
    internal = msg.get("internalDate")
    return {
        "id": msg.get("id"),
        "threadId": msg.get("threadId"),
        "labelIds": msg.get("labelIds", []),
        "snippet": msg.get("snippet", ""),
        "internalDate": internal,
        "date_iso": (
            datetime.fromtimestamp(int(internal) / 1000, timezone.utc).isoformat()
            if internal else None
        ),
        "headers": headers,
        "body_text": plain,
        "body_html": html,
    }


def fetch_messages(service, ids, label):
    """Fetch full messages one by one, tolerating individual failures."""
    out, failed = [], []
    total = len(ids)
    for i, mid in enumerate(ids, 1):
        try:
            msg = service.users().messages().get(
                userId="me", id=mid, format="full"
            ).execute()
            out.append(simplify(msg))
        except HttpError as e:
            failed.append({"id": mid, "error": str(e)})
        if i % 100 == 0 or i == total:
            print(f"  {label}: {i}/{total} fetched", flush=True)
    return out, failed


def main():
    if not os.path.exists(CREDENTIALS_FILE):
        sys.exit(f"credentials.json not found at {CREDENTIALS_FILE}")

    service = get_service()
    profile = service.users().getProfile(userId="me").execute()
    address = profile.get("emailAddress")
    print(f"Authenticated as {address} (read-only)\n")

    cutoff = datetime.now(timezone.utc) - timedelta(days=INBOX_DAYS)
    inbox_query = f"in:inbox after:{cutoff.strftime('%Y/%m/%d')}"

    print(f"Listing sent messages (up to {SENT_LIMIT})...", flush=True)
    sent_ids = list_message_ids(service, "in:sent", limit=SENT_LIMIT)
    print(f"  {len(sent_ids)} ids")

    print(f"Listing inbox messages ({inbox_query})...", flush=True)
    inbox_ids = list_message_ids(service, inbox_query)
    print(f"  {len(inbox_ids)} ids\n")

    sent, sent_failed = fetch_messages(service, sent_ids, "sent")
    inbox, inbox_failed = fetch_messages(service, inbox_ids, "inbox")

    now = datetime.now(timezone.utc).isoformat()
    with open(SENT_FILE, "w") as f:
        json.dump({
            "account": address,
            "query": "in:sent",
            "fetched_at": now,
            "count": len(sent),
            "failed": sent_failed,
            "messages": sent,
        }, f, indent=2, ensure_ascii=False)
    with open(INBOX_FILE, "w") as f:
        json.dump({
            "account": address,
            "query": inbox_query,
            "fetched_at": now,
            "count": len(inbox),
            "failed": inbox_failed,
            "messages": inbox,
        }, f, indent=2, ensure_ascii=False)

    def date_range(msgs):
        dates = sorted(m["date_iso"] for m in msgs if m["date_iso"])
        return f"{dates[0][:10]} to {dates[-1][:10]}" if dates else "n/a"

    print("\n=== Summary ===")
    print(f"Account:      {address}")
    print(f"Sent:         {len(sent)} messages ({date_range(sent)})")
    print(f"              -> {SENT_FILE} "
          f"({os.path.getsize(SENT_FILE) / 1e6:.1f} MB)")
    print(f"Inbox ({INBOX_DAYS}d):  {len(inbox)} messages ({date_range(inbox)})")
    print(f"              -> {INBOX_FILE} "
          f"({os.path.getsize(INBOX_FILE) / 1e6:.1f} MB)")
    if sent_failed or inbox_failed:
        print(f"Failed:       {len(sent_failed)} sent, {len(inbox_failed)} inbox "
              "(details in the JSON files)")
    print("No messages were created, modified, or deleted.")


if __name__ == "__main__":
    main()
