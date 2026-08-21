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
import tempfile
import threading
import time

from google.auth.exceptions import RefreshError, TransportError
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
    return token_state(key) == "ok"


def token_state(key):
    """Why the write token cannot be used, in one word.

    "ok", "missing", "unreadable" or "under-scoped". Three different
    problems used to come back as one False and therefore one message —
    "no write token, or it predates sending" — which sent someone off to
    re-authorise a token that was present and correctly scoped. An
    unreadable file in particular is usually a token being rewritten at
    that exact moment, not a token that needs consent again.
    """
    path = write_token_path(key)
    if not os.path.exists(path):
        return "missing"
    try:
        with open(path, encoding="utf-8") as handle:
            granted = set((json.load(handle).get("scopes") or []))
    except (OSError, ValueError):
        return "unreadable"
    if not set(WRITE_SCOPES).issubset(granted):
        return "under-scoped"
    return "ok"


# One refresh at a time. serve.py answers on a thread per request, so a
# burst of "mark read" from the page used to have several threads refresh
# the same token and rewrite the same file at once — one of them reading it
# mid-write and reporting a perfectly good token as missing.
_REFRESH_LOCK = threading.Lock()

# Transient transport failures. A dropped connection to Google says nothing
# about whether the grant is still good, so it is worth one retry before
# telling anyone anything.
_TRANSIENT = (ConnectionError, TimeoutError, TransportError)


def refresh(creds, attempts=2):
    """Refresh, retrying once on a transport failure.

    RefreshError is not retried: Google answered, and the answer was no.
    """
    with _REFRESH_LOCK:
        for attempt in range(attempts):
            try:
                creds.refresh(Request())
                return
            except RefreshError:
                raise
            except _TRANSIENT:
                if attempt == attempts - 1:
                    raise
                time.sleep(0.5)


def write_token(path, creds):
    """Replace the token file atomically.

    open(path, "w") truncates before it writes, so a reader arriving in
    that window sees an empty or half-written file and concludes there is
    no token. Writing beside it and renaming means every reader sees one
    complete version or the other, never a partial one.
    """
    handle = tempfile.NamedTemporaryFile(
        "w", delete=False, dir=os.path.dirname(path) or ".",
        prefix=".token-", suffix=".part")
    try:
        with handle:
            handle.write(creds.to_json())
        os.chmod(handle.name, 0o600)
        os.replace(handle.name, path)
    except BaseException:
        try:
            os.unlink(handle.name)
        except OSError:
            pass
        raise


def _service(account, interactive=False):
    path = write_token_path(account["key"])

    # Check the scopes BEFORE touching the token. Refreshing a token that
    # was minted for fewer scopes than we now ask for fails at Google with
    # `invalid_scope`, and that error is not a MarkError, so it escapes
    # every caller and kills the request. The fix is to never make the
    # doomed call: an under-scoped token needs consent, not a refresh.
    state = token_state(account["key"])
    if state != "ok" and not interactive:
        if state == "unreadable":
            # Almost always this file being rewritten as we read it. Saying
            # "grant it again" here is wrong and wastes a consent round.
            raise MarkError(
                f"{account['key']}: the write token could not be read. If "
                f"another mark-read was running it has just been rewritten "
                f"— try again. If it keeps happening, re-grant with\n"
                f"  ./venv/bin/python authorise_write.py --only "
                f"{account['key']}")
        why = ("no write token" if state == "missing"
               else "the write token predates sending")
        raise MarkError(
            f"{account['key']}: {why}. Grant it with\n"
            f"  ./venv/bin/python authorise_write.py --only {account['key']}")

    creds = None
    if os.path.exists(path) and has_write_token(account["key"]):
        creds = Credentials.from_authorized_user_file(path, WRITE_SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                refresh(creds)
            except RefreshError as exc:
                # Google looked at the grant and rejected it. This is the
                # only case that actually needs consent again.
                raise MarkError(
                    f"{account['key']}: the saved permission is no longer "
                    f"valid ({exc}). Grant it again with\n"
                    f"  ./venv/bin/python authorise_write.py --only "
                    f"{account['key']}")
            except Exception as exc:
                # Everything else is the network, not the permission. It
                # used to be reported as a revoked grant, which sent
                # someone off to re-authorise over a dropped connection.
                raise MarkError(
                    f"{account['key']}: could not reach Google to refresh "
                    f"the token ({type(exc).__name__}: {exc}). The "
                    f"permission is probably fine — try again.")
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
        write_token(path, creds)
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
