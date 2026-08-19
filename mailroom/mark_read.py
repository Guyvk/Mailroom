"""Mark messages read.

One of two modules that write to a mailbox; send_mail.py is the other.
Everything else — every fetch, every route, every other script — is
read-only and must stay that way.

What it does, and nothing else:

  Gmail   removes the UNREAD label, via users().messages().batchModify.
  IMAP    sets \\Seen, via UID STORE +FLAGS.

It cannot send, draft, delete, trash, archive, move or label. Sending
lives in send_mail.py and nothing here reaches it. Neither module can
delete anything, on any route.

Two guarantees kept from the read-only design:

1. The fetcher still cannot write. It authenticates with gmail.readonly and
   a token minted for that scope is structurally incapable of modifying
   anything. The write path uses a SEPARATE token file,
   token_write_<key>.json, minted with gmail.modify + gmail.send. Two
   tokens rather than one widened scope, so the archiver's guarantee
   survives intact and deleting one file removes every write capability
   without touching the archive.

2. IMAP finds the message by Message-ID before it writes, rather than
   trusting the UID recorded at fetch time. UIDs are only meaningful within
   one UIDVALIDITY, and a stale UID would set \\Seen on whatever message
   now holds that number. Searching first costs a round trip and removes
   the entire class of "marked the wrong message read".

gmail.modify is broader than this module needs — it also permits trashing
and labelling — but Google publishes no narrower scope that can clear
UNREAD. gmail.labels manages label definitions, not their application to
messages. The narrowness has to come from these two files, so it does:
between them they clear UNREAD, set \\Seen, and send. Nothing else.
"""

import imaplib
import json
import os

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from .config import ROOT

# Two scopes, for two capabilities that are granted together because they
# are granted in one consent screen, and separated nowhere else: modify to
# clear UNREAD, send to send a reply. Neither permits permanent deletion.
WRITE_SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.send",
]
CREDENTIALS_FILE = os.path.join(ROOT, "credentials.json")

# Gmail accepts up to 1000 ids per batchModify; stay well under it.
BATCH = 200


class MarkError(RuntimeError):
    """Something the caller should show the reader, verbatim."""


def write_token_path(key):
    """Deliberately not token_<key>.json.

    Keeping the write credential in its own file means the read path cannot
    pick it up by accident, and deleting it revokes this module's ability to
    write without disturbing the archiver at all.
    """
    return os.path.join(ROOT, f"token_write_{key}.json")


def has_write_token(key):
    """A token that exists AND covers everything WRITE_SCOPES asks for.

    Checked rather than assumed: a token minted before send was added
    carries only gmail.modify, and loading it happily succeeds — the
    failure arrives later as a 403 at the moment someone presses send on a
    real reply. Better to notice here and ask for consent again.
    """
    path = write_token_path(key)
    if not os.path.exists(path):
        return False
    try:
        with open(path, encoding="utf-8") as handle:
            granted = set((json.load(handle).get("scopes") or []))
    except (OSError, ValueError):
        return False
    return set(WRITE_SCOPES).issubset(granted)


def _service(account, interactive=False):
    path = write_token_path(account["key"])

    # Check the scopes BEFORE touching the token. Refreshing a token that
    # was minted for fewer scopes than we now ask for fails at Google with
    # `invalid_scope`, and that error is not a MarkError, so it escapes
    # every caller and kills the request. The fix is to never make the
    # doomed call: an under-scoped token needs consent, not a refresh.
    if not has_write_token(account["key"]) and not interactive:
        raise MarkError(
            f"{account['key']}: no write token, or it predates sending. "
            f"Grant it with\n"
            f"  ./venv/bin/python authorise_write.py --only {account['key']}")

    creds = None
    if os.path.exists(path) and has_write_token(account["key"]):
        creds = Credentials.from_authorized_user_file(path, WRITE_SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception as exc:            # RefreshError and friends
                raise MarkError(
                    f"{account['key']}: the saved permission is no longer "
                    f"valid ({exc}). Grant it again with\n"
                    f"  ./venv/bin/python authorise_write.py --only "
                    f"{account['key']}")
        elif interactive:
            if not os.path.exists(CREDENTIALS_FILE):
                raise MarkError(f"credentials.json not found at "
                                f"{CREDENTIALS_FILE}")
            print(f"\n  Authorising WRITE access for {account['address']}.")
            print("  This grants permission to mark messages read AND to "
                  "send mail.")
            print("  Sign in as THAT account.")
            flow = InstalledAppFlow.from_client_secrets_file(
                CREDENTIALS_FILE, WRITE_SCOPES)
            creds = flow.run_local_server(port=0)
        else:
            raise MarkError(
                f"{account['key']}: no write token. Grant it once with\n"
                f"  ./venv/bin/python authorise_write.py --only "
                f"{account['key']}")
        with open(path, "w") as handle:
            handle.write(creds.to_json())
        os.chmod(path, 0o600)
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def mark_gmail(account, source_ids, interactive=False):
    """Remove UNREAD from these Gmail message ids. Returns how many."""
    ids = [i for i in dict.fromkeys(source_ids) if i]
    if not ids:
        return 0
    service = _service(account, interactive=interactive)
    done = 0
    for start in range(0, len(ids), BATCH):
        chunk = ids[start:start + BATCH]
        try:
            service.users().messages().batchModify(
                userId="me",
                body={"ids": chunk, "removeLabelIds": ["UNREAD"]},
            ).execute()
        except HttpError as exc:
            raise MarkError(f"{account['key']}: Gmail refused the change: "
                            f"{exc}")
        done += len(chunk)
    return done


def mark_imap(account, creds, message_ids):
    """Set \\Seen on these Message-IDs in INBOX. Returns how many.

    Opens the mailbox read-write, which is the one place in this repo that
    does. Every other SELECT is an EXAMINE.
    """
    wanted = [m for m in dict.fromkeys(message_ids) if m]
    if not wanted:
        return 0

    from .imap_route import ImapError, _connect

    try:
        conn = _connect(creds)
    except ImapError as exc:
        raise MarkError(str(exc))

    done = 0
    try:
        typ, _ = conn.select('"INBOX"', readonly=False)
        if typ != "OK":
            raise MarkError(f"{account['key']}: cannot open INBOX for writing")
        for message_id in wanted:
            uid = _uid_for(conn, message_id)
            if not uid:
                continue          # already gone, or moved out of INBOX
            typ, _ = conn.uid("STORE", uid, "+FLAGS", r"(\Seen)")
            if typ == "OK":
                done += 1
    finally:
        try:
            conn.logout()
        except (imaplib.IMAP4.error, OSError):
            pass
    return done


def _uid_for(conn, message_id):
    """The current UID of a Message-ID, or None.

    Resolved fresh rather than reusing the UID captured at fetch time — see
    the module docstring. A Message-ID is stable and globally unique; a UID
    is neither.
    """
    bare = message_id.strip()
    if not bare.startswith("<"):
        bare = f"<{bare}>"
    try:
        typ, data = conn.uid("SEARCH", None, "HEADER", "Message-ID", bare)
    except imaplib.IMAP4.error:
        return None
    if typ != "OK" or not data or not data[0]:
        return None
    uids = data[0].split()
    if len(uids) != 1:
        # Zero means it is not here. More than one means two messages claim
        # the same Message-ID, and guessing which to touch is exactly the
        # kind of coin-flip this module should not make.
        return None
    return uids[0].decode()
