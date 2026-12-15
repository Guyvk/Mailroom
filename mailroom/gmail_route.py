"""Gmail API route — strictly read-only.

Scope is gmail.readonly, so the minted token is structurally incapable of
sending, drafting, labelling or deleting. Only list/get/getProfile are called.
"""

import os
from datetime import datetime, timedelta, timezone

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from . import cache, normalize
from .config import ROOT, NotAuthorised, token_path

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
CREDENTIALS_FILE = os.path.join(ROOT, "credentials.json")


def _service(account, interactive=True):
    path = token_path(account["key"])
    creds = None
    # Held before anything can replace it: "there is no token file" is what
    # separates a mailbox nobody has signed into yet from one whose access
    # has gone. The first is unfinished setup, the second is a failure.
    never_authorised = not os.path.exists(path)
    if not never_authorised:
        creds = Credentials.from_authorized_user_file(path, SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except RefreshError as exc:
                # Google looked at the grant and said no. Two things cause
                # it: the access was revoked, or the refresh token expired
                # because the OAuth app is still in "Testing", where Google
                # caps them at seven days. Either way, refreshing again will
                # never work — it needs consent.
                #
                # Dropping the credentials here is what makes that
                # recoverable. A revoked token is still an expired token
                # with a refresh token on it, so the branch above was taken
                # every single time and the interactive flow below could
                # never be reached: the only way out was to delete the file
                # by hand, which nobody knew to do. The fetch just kept
                # failing with a raw "Token has been expired or revoked".
                if not interactive:
                    raise RuntimeError(
                        f"the saved authorisation for {account['address']} "
                        f"is no longer valid ({exc}). Sign in again with\n"
                        f"  ./venv/bin/python fetch_mail.py --only "
                        f"{account['key']}"
                    ) from exc
                print(f"\n  {account['key']}: the saved authorisation is no "
                      f"longer valid — signing in again.")
                creds = None
        if not creds or not creds.valid:
            if not interactive:
                if never_authorised:
                    raise NotAuthorised(
                        f"{account['key']}: {account['address']} has not been "
                        f"authorised yet. Sign in once with\n"
                        f"  ./venv/bin/python fetch_mail.py --only "
                        f"{account['key']}"
                    )
                raise RuntimeError(
                    f"{account['key']}: no valid token and --no-auth was set; "
                    f"run without it to authorise {account['address']}"
                )
            if not os.path.exists(CREDENTIALS_FILE):
                raise RuntimeError(f"credentials.json not found at {CREDENTIALS_FILE}")
            print(f"\n  Authorising {account['address']} — "
                  "sign in as THAT account in the browser window.")
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(path, "w") as f:
            f.write(creds.to_json())
        os.chmod(path, 0o600)
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def _list_ids(service, query, limit=None):
    ids, page_token = [], None
    while True:
        resp = service.users().messages().list(
            userId="me", q=query, maxResults=500, pageToken=page_token
        ).execute()
        for m in resp.get("messages", []):
            ids.append(m["id"])
            if limit and len(ids) >= limit:
                return ids
        page_token = resp.get("nextPageToken")
        if not page_token:
            return ids


def _to_record(account, direction, msg):
    payload = msg.get("payload", {})
    headers = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}

    plain, html = _walk_gmail_payload(payload)
    labels = msg.get("labelIds", [])
    mid = normalize.clean_message_id(headers.get("message-id")) or f"gmail:{msg['id']}"
    return normalize.build_record(
        account=account,
        direction=direction,
        message_id=mid,
        thread_id=msg.get("threadId") or normalize.thread_root(
            mid, headers.get("in-reply-to"), headers.get("references")),
        headers=headers,
        body_text_raw=plain,
        body_html=html,
        unread="UNREAD" in labels,
        source_id=msg.get("id"),
        labels=labels,
        snippet=msg.get("snippet", ""),
    )


def _walk_gmail_payload(payload):
    """Collect (plain, html) from Gmail's JSON MIME tree."""
    import base64
    plain, html = [], []

    def decode(data):
        if not data:
            return ""
        return base64.urlsafe_b64decode(data.encode("ascii")).decode("utf-8", "replace")

    def walk(part):
        disposition = part.get("filename")
        mime = part.get("mimeType", "")
        if part.get("parts"):
            for sub in part["parts"]:
                walk(sub)
        elif disposition:
            return  # attachment
        elif mime == "text/plain":
            plain.append(decode(part.get("body", {}).get("data")))
        elif mime == "text/html":
            html.append(decode(part.get("body", {}).get("data")))

    walk(payload)
    return "\n".join(plain).strip(), "\n".join(html).strip()


def fetch(account, interactive=True, progress=print, known=None):
    """Fetch sent + recent inbox for one Gmail account. Returns (records, meta).

    `known` is the fingerprint of the last good fetch. When the mailbox
    still matches it, records is None: nothing changed, nothing was loaded.
    """
    service = _service(account, interactive=interactive)
    profile = service.users().getProfile(userId="me").execute()
    address = profile.get("emailAddress", "").lower()

    meta = {"resolved_address": address, "warnings": [], "sent_folder": "in:sent"}
    if address != account["address"].lower():
        meta["warnings"].append(
            f"token belongs to {address}, roster says {account['address']} — "
            f"delete token_{account['key']}.json and re-authorise"
        )

    cutoff = datetime.now(timezone.utc) - timedelta(days=account["inbox_days"])
    queries = {
        "sent": ("in:sent", account["sent_limit"]),
        "inbox": (f"in:inbox after:{cutoff.strftime('%Y/%m/%d')}", None),
    }

    listed = {direction: _list_ids(service, query, limit=limit)
              for direction, (query, limit) in queries.items()}
    unread_now = set(_list_ids(service, f"{queries['inbox'][0]} is:unread"))
    meta["fingerprint"] = cache.fingerprint(
        account, listed["sent"], listed["inbox"], unread_now)
    if (known and known == meta["fingerprint"] and not meta["warnings"]):
        progress(f"  {account['key']}: nothing new")
        return None, meta

    records, failures = [], []
    for direction, ids in listed.items():
        cached = cache.load(account["key"], direction)
        fresh = [i for i in ids if i not in cached]

        # A flag is not part of the message the way the body is. The cache
        # exists so a body is downloaded once — bodies do not change — but
        # it was storing UNREAD alongside, so a cached record kept whatever
        # was true the first time it was seen. Mail read since, in any
        # client or by Handled, stayed unread here for ever: the digest
        # went on showing it unread and the archive disagreed with the
        # mailbox. One extra list call (above) asks what is unread *now*.
        progress(f"  {account['key']}/{direction}: {len(ids)} ids "
                 f"({len(ids) - len(fresh)} cached, {len(fresh)} to fetch)")

        for n, mid in enumerate(fresh, 1):
            try:
                msg = service.users().messages().get(
                    userId="me", id=mid, format="full").execute()
                cached[mid] = _to_record(account, direction, msg)
            except HttpError as e:
                failures.append({"id": mid, "error": str(e)})
            if n % 200 == 0:
                progress(f"    {n}/{len(fresh)}")

        if direction == "inbox":
            for mid in ids:
                if mid in cached:
                    cached[mid]["unread"] = mid in unread_now

        # Only for a new body. The flags are restamped on every fetch, so
        # rewriting 150 MB to store them buys nothing.
        if fresh:
            cache.save(account["key"], direction, cached)
        records.extend(cached[i] for i in ids if i in cached)

    meta["failures"] = failures
    meta["query"] = queries
    return records, meta
