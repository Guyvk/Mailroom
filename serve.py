#!/usr/bin/env python3
"""Localhost-only endpoints for the Mailroom page.

    GET /

    200  the app itself, rebuilt first if anything it is built from has
         changed since the last build
    500  the rebuild failed — the error is the page, and ?stale=1 serves
         the last good build instead

    The page is generated, so "am I looking at what the code says?" used
    to be something you had to remember to check. Here it is the server's
    job and a reload is the whole ritual. Opening mailroom.html as a file
    still works and is still never rebuilt for you.

    GET /crm/lookup?email=<address>

    200  {"found": true,  "record": {...}}
    200  {"found": false, "record": null}      no match
    400  bad or missing email parameter
    404  any other path
    503  contacts.json / crm_matches.json missing or unreadable

    GET /crm/import-chats

    200  {"ok": true,  "steps": [...]}         re-imported and rebuilt
    500  {"ok": false, "steps": [...]}         a step failed, output included

    POST /mail/send          {"message_id": "<id>", "body": "...",
                              "cc": ["a@b.com"], "html": true,
                              "confirm": true}

    200  {"ok": true, "sent_id": ..., "to": [...], "account": ...}
    400  bad JSON, missing body, or confirm not set
    404  no such message in the archive
    424  no send credential — run authorise_write.py, or set SMTP in .env
    500  the mail server refused it

    The only route that puts mail into the world. Recipients are taken from
    the archived original, never from the request: a caller can choose what
    to say and which message to answer, and cannot choose who receives it.
    `cc` is a *subset* of the original's own Cc header and is checked
    against it — an address that is not already on the message is a 400,
    so keeping people on a reply cannot become a way to add them.
    `confirm` must be exactly true, so a malformed or half-built request
    cannot send by falling through a default.

    POST /mail/calendar      {"id": "<message-id>", "fields": {...}}

    200  {"ok": true, "fields": {...}, "ics": "BEGIN:VCALENDAR...",
          "filename": "..."}
    400  the fields given do not make an event (no date, or a bad one)
    404  no message with that id

    Reads one archived event mail and proposes calendar fields. With
    `fields` it builds the .ics from those instead — the page shows what
    was guessed, you correct it, and the corrected version is what is
    built. Writes nothing, to any calendar or any file: the answer is text
    the page saves.

    The notes are redacted. A calendar entry is not local — Calendar syncs
    to iCloud, and to Google for anyone with that account attached — so
    the body going into it takes the same pass as the two outbound routes.

    POST /mail/calendar/skip {"scope": "sender", "match": "a@b.com",
                              "subject": "...", "clear": false}

    200  {"ok": true, "skips": [...]}
    400  unknown scope, or an empty match
    503  the store could not be opened

    "This is not an invitation." Stops the Calendar button being offered
    for that message, sender or domain. A stored fact, like a bucket
    correction and for the same reasons — it can be read, said back in a
    line and undone. `clear: true` undoes one.

    GET /mail/calendar/state

    200  {"ok": true, "calendars": [...], "added": {"<message-id>": {...}}}

    Which calendars exist, and which messages have already been put in one
    — so the button can say so and a second press is a decision rather
    than an accident.

    POST /mail/calendar/add  {"id": ..., "fields": {...},
                              "calendar": "Personal"}

    200  {"ok": true, "uid": "...", "at": "..."}
    400  the fields do not make an event
    403  macOS has not granted access to Calendar
    404  no message with that id
    500  Calendar refused it

    Creates one event, through mailroom/calendar_app.py, which is the only
    module that writes a calendar. What is written is what the dialog
    showed, so nothing reaches Calendar unseen.

    POST /mail/remind        {"id": "<message-id>", "date": "2026-09-10",
                              "subject": "...", "sender": "...",
                              "clear": false}

    200  {"ok": true, "reminders": [...]}
    400  no message id, or a date that is not YYYY-MM-DD
    503  the store could not be opened

    "Not now — bring it back on the 10th." Takes one message out of the
    digest until the morning of the day it names. `clear: true` brings it
    back immediately. Writes nothing to any mailbox: what is stored is a
    date and a message id, and the message itself is untouched.

    GET /mail/reminders

    200  {"ok": true, "reminders": [...], "now": "<local ISO>"}

    Every reminder, soonest first, with the server's own clock beside them
    so the page and the store agree on what "not yet" means.

    GET /mail/sent

    200  {"ok": true, "sent": [{"id", "subject", "from", "to", "at"}, ...],
          "days": 7}

    What has actually left in the last week, newest first, read out of
    data/outbox.json. Only `sent` rows appear: a queued reply has not gone
    yet, and a cancelled or failed one never did. Rows hidden with the
    route below are left out.

    POST /mail/sent/hide     {"id": "<queued_id>", "hidden": true}

    200  {"ok": true, "id": ..., "hidden": true}
    400  no id, or `hidden` that is not a boolean
    404  no send with that id
    500  the journal could not be written

    The x on a line in the Sent list. It sets a flag and **deletes
    nothing** — the journal is the only record that mail left this
    machine, and it is what makes undo real rather than a re-created row.

    POST /mail/send-now      {"queued_id": "<id>"}

    200  {"ok": true}
    404  nothing is waiting under that id — it has gone, or was pulled back

    Skips the rest of the undo window for a reply already queued and
    already confirmed. It cannot start a send: the only thing it can do is
    stop waiting, and the message, the recipients and the account were all
    settled when /mail/send accepted it.

    POST /mail/mark-read     {"message_ids": ["<id>", ...]}

    200  {"ok": true, "marked": 3, "accounts": {...}, "skipped": [...]}
    400  bad JSON, or message_ids missing
    424  write access has not been granted — run authorise_write.py
    500  a mailbox refused the change

    The one route that writes to a mailbox, and the only one in this file
    that changes anything outside this repo. It removes UNREAD (Gmail) or
    sets \Seen (IMAP) for the given Message-IDs and does nothing else —
    see mailroom/mark_read.py, which holds the only write credential.

    GET /mail/unmarked

    200  {"ok": true, "unmarked": ["<message-id>", ...]}
    503  the archive or the store could not be read

    Messages marked handled whose mailbox still says unread — a mark that
    did not take. Only counts one handled BEFORE the fetch that produced
    the current archive: `unread` is only as fresh as that fetch, so a
    message handled since is expected to still read unread and is not a
    failure. Writes nothing; the page passes the ids to /mail/mark-read.

    POST /crm/save           {"changes": [{"kind": ..., "key": ...,
                                            "payload": ...}]}

    200  {"ok": true, "saved": 3}
    400  unknown kind, missing key, or an unreadable body
    503  the store could not be opened

    Called by the CRM tab on every change, debounced. `kind` is one of
    edit, added, deleted, merge or handled. `clear: true` instead of a
    payload removes that key.

    GET /crm/pending

    200  {"ok": true, "pending": {"edits": {...}, "added": [...], ...}}

    Shaped exactly like a downloaded mailroom-edits.json, so apply_edits.py
    reads the two through one code path.

    POST /mail/reclassify    {"scope": "sender", "match": "a@b.com",
                              "bucket": "money"}

    200  {"ok": true, "corrections": [...]}
    400  unknown scope, unknown bucket, or an empty match
    503  the store could not be opened

    "That landed in the wrong pile." The correction is stored and replayed
    by mailroom/classify.py above every rule on the next build, which is
    the whole of the learning: a fact you stated, not a model that inferred
    something. `scope` is message, sender or domain, narrowest wins, and
    `clear: true` undoes one.

    Touches no mailbox and proposes nothing against contacts.json. It lives
    in its own table precisely so apply_edits.py never clears it.

    GET /mail/corrections

    200  {"ok": true, "corrections": [...]}

    GET /settings/credentials

    200  {"ok": true, "accounts": [...], "shared": [...]}

    What .env has and what it is missing, per account, derived from
    accounts.yaml. **No secret is ever in the answer** — a password reports
    as set plus a length, never as a value. Hosts and ports carry their
    values, because the page has to let you edit them.

    POST /settings/credentials   {"values": {"MAILROOM_IMAP_X_HOST": "..."}}

    200  {"ok": true, "saved": ["MAILROOM_IMAP_X_HOST"]}
    400  a key outside the roster, or a value with a newline in it
    500  .env could not be written

    Writes .env, and only the keys the roster says exist — an allowlist,
    not a pattern, so this cannot become a way to set arbitrary environment
    variables. os.environ is updated too, so the test button below uses
    what was just typed rather than what the process started with.

    POST /settings/accounts   {"address": ..., "route": "imap"|"gmail",
                               "key": ..., "label": ...}

    200  {"ok": true, "account": {...}, "next_step": "..."}
    400  a key that is not usable, a duplicate, or a credential in the body
    500  the roster could not be written

    Appends an entry to accounts.yaml so a fifth mailbox is a form rather
    than a file edit. Deliberately does not take a password: accounts.yaml
    must never hold one, and the credential boxes this creates are filled
    in separately through /settings/credentials. See mailroom/roster.py —
    the file is edited rather than regenerated, so its comments survive,
    and the result is re-parsed and rolled back if it will not load.

    POST /settings/authorise   {"account": "personal", "kind": "read"}

    200  {"ok": true, "granted": [...], "detail": "..."}
    400  not a Gmail mailbox, or an unknown kind
    404  no such account
    409  another consent flow is already open
    424  credentials.json is missing
    504  the browser window was not completed in time

    Runs Google's consent flow and opens the window, so authorising a
    mailbox is a button rather than a terminal command. `kind` is read
    (gmail.readonly -> token_<key>.json) or write (gmail.modify +
    gmail.send -> token_write_<key>.json), and they stay separate files
    for the reason mark_read.write_token_path() gives.

    Minting a credential from a route is not a hole: the credential is
    minted by Google, after a human signs in and approves on Google's own
    screen. Reaching this route only opens that screen. It answers with
    the scopes actually granted, because a consent screen can hand back
    fewer than were asked for and a write token missing gmail.send fails
    later, at the moment someone presses send on a real reply.

    POST /settings/test-credentials   {"account": "business",
                                       "values": {...}}      (optional)

    200  {"ok": true|false, "detail": "...", "unsaved": [...]}
    400  a value that is not one of this account's settings
    404  no such account in the roster

    `values` is what is typed in the form and not saved yet. It is laid
    over .env for this one login and written nowhere — not to .env, not
    to this process's environment — so Test works before Save does.

    An IMAP login and an immediate logout — nothing is fetched, nothing is
    marked, no mailbox is opened. Wrong credentials are a 200 with
    ok:false: the request worked and the answer is "these are wrong".
    A Gmail account has no password, so it reports its two tokens instead
    and makes no network call at all.

    POST /crm/apply-edits    {"preview": true}
                             {"confirm": true | "delete"}

    200  {"ok": true, "counts": {...}, "backup": "...", "rebuilt": true}
    400  no confirmation, or a removal without the word "delete"
    409  apply_edits.py refused it
    500  it did not answer with JSON

    Folds the pending set into contacts.json by running apply_edits.py —
    the same script, its diff, its timestamped backup, its refusal to
    remove anything without an explicit yes. This route cannot write a
    contact itself; it can only ask that script to.

    `preview` returns the diff as data (apply_edits.py --json), so the
    page renders it rather than scraping a printed layout. Removals need
    `confirm` to be the literal string "delete" — the same word the
    terminal asks for, because a page that turned an irreversible removal
    into one ordinary click would be the one real loss in moving this off
    the command line.

    build_app.py runs afterwards: the page is generated from contacts.json
    and leaving it stale would show the contacts you just changed,
    unchanged.

    POST /crm/link-chat      {"file": ..., "contact": ..., "record": {...}}

    200  {"ok": true, "steps": [...], "review": [...], "created": [...]}
    400  bad JSON, or file/contact missing
    404  no indexed chat with that filename
    500  a step of the re-import failed

    POST, not GET, because a contact id is derived from a person's name and
    query strings end up in logs and browser history. `record` is optional
    and only read when the contact is not in contacts.json yet: a contact
    added in the CRM tab lives in localStorage until the edits are
    exported, so without it a chat assigned to a just-added person can
    never attach. Creating it goes through apply_edits.py like every other
    write, so the backup and the field validation still happen.

    POST /crm/drop-chat      {"contact": ..., "filename": ...,
                              "zip_base64": ..., "record": {...}}

    200  {"ok": true, "steps": [...], "dropped": {...}, "created": [...]}
    400  bad JSON, contact missing, or the body is not valid base64
    413  the .zip is over the size limit
    422  a readable file that is not a WhatsApp chat export
    500  a step of the re-import failed

    A chat export dragged onto a contact in the CRM panel. The .zip is
    filed in the exports folder, the assignment is written to
    whatsapp_links.json, and the same import/merge/build chain runs — the
    file simply arrives over the wire rather than being copied into the
    folder by hand.

    Refused before anything is written unless the archive actually parses
    as a chat export with messages in it, since the destination is a
    synced folder. `dropped` reports what was read — participants, message
    count, span, and whether the dates were unambiguous — so a drop on the
    wrong contact is visible at once.

    GET /crm/summarise?contact=<id>

    200  {"ok": true, "profile": {...}}        model output, verbatim
    400  missing contact parameter
    404  no indexed WhatsApp chat for that contact
    424  no API key, or the anthropic package is missing
    502  the model returned something that was not JSON
    503  whatsapp.json missing — run import_whatsapp.py

Scope, deliberately narrow:

- Binds 127.0.0.1 only. Never 0.0.0.0 — contact data must not leave this
  machine, and a bind to all interfaces would expose the CRM to the network.
- No directory listing and no static files. GET reads; POST writes only to
  the places listed below.
- The only store this file writes to directly is the `pending` table, via
  /crm/save. That table holds proposals — the same ones localStorage used
  to hold — and nothing reads it as fact. Folding a proposal into
  contacts.json is still apply_edits.py's job, with its diff and its typed
  confirmation.
- /crm/lookup and /crm/pending read. /crm/summarise reads one chat export
  and returns what the model said. /crm/import-chats does change files, but
  only by running import_whatsapp.py, merge_whatsapp.py and build_app.py —
  each with its own safeguards, including a backup of contacts.json before
  the merge.
- /crm/drop-chat is the one route that writes a file outside this repo: a
  .zip into the WhatsApp exports folder, which is inside Dropbox and
  therefore syncs. It creates files there and never modifies or deletes
  one — a name already taken gets a " 2" suffix rather than an overwrite,
  and identical bytes are recognised as the same export and dropped. The
  name is rebuilt from scratch rather than trusted, so a path in it cannot
  escape that folder, and nothing is written at all until the archive has
  parsed as a chat export. Nothing is ever extracted from the zip to disk.
- /settings/credentials is the one route that writes .env. It writes only
  the keys accounts.yaml implies, never reads a secret back out, and does
  not widen what any credential can do — a password typed here is the same
  password typed into the file by hand. Nothing else in the project reads
  .env differently because of it.
- /settings/accounts writes accounts.yaml, and only ever an account entry:
  no field it accepts is a credential, and mailroom/roster.py refuses the
  write if one appears. The two files stay apart, which is what keeps
  config.load_roster()'s rejection rule meaningful.
- /mail/reclassify writes one row to `bucket_corrections`, which nothing
  treats as a fact about a contact and nothing sends anywhere.
- The two mailbox writes are unchanged and unaffected: /mail/mark-read and
  /mail/send, each confined to its own module. Nothing added here touches a
  mailbox, and /crm/save cannot reach one.

One exception to "nothing leaves this machine", and it is opt-in per
request: /crm/summarise sends one redacted chat transcript to the Anthropic
API. It is the same code path as summarise_chat.py, including the redaction
pass. Nothing is sent unless this endpoint is called for a named contact.

CORS: the page is normally opened as a file://, whose Origin is the literal
string "null". That value and loopback origins (127.0.0.1, localhost, ::1 on
any port) are echoed back; any other origin gets no CORS headers and the
browser blocks the read. A remote site cannot present a loopback origin, so
this stays a guard against the case it was written for. Credentials are
never allowed.
"""

import argparse
import base64
import binascii
import html
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import uuid
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from datetime import datetime, timedelta, timezone

import import_whatsapp
import socket
import draft_reply
import summarise_chat

from google_auth_oauthlib.flow import InstalledAppFlow
from mailroom import (calendar_app, calendar_event, classify, config,
                      contacts_app, contacts_sync, crm_lookup,
                      envfile, gmail_route, intake,
                      imap_route, mark_read, redact, roster, send_mail, store,
                      welcome, whatsapp)

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
ROUTE = "/crm/lookup"
SUMMARISE_ROUTE = "/crm/summarise"
IMPORT_ROUTE = "/crm/import-chats"
LINK_ROUTE = "/crm/link-chat"
DROP_ROUTE = "/crm/drop-chat"
SAVE_ROUTE = "/crm/save"
APPLY_ROUTE = "/crm/apply-edits"
PENDING_ROUTE = "/crm/pending"
INTAKE_ROUTE = "/crm/intake"
DRAFT_ROUTE = "/mail/draft-reply"
OPENINGS_ROUTE = "/mail/openings"
MARK_ROUTE = "/mail/mark-read"
RECLASSIFY_ROUTE = "/mail/reclassify"
CORRECTIONS_ROUTE = "/mail/corrections"
CREDENTIALS_ROUTE = "/settings/credentials"
ACCOUNTS_ROUTE = "/settings/accounts"
AUTHORISE_ROUTE = "/settings/authorise"

# A consent flow holds a request open while someone reads a Google screen,
# finds the right account and clicks through an unverified-app warning.
# Long enough to do that unhurried; short enough that a window closed and
# forgotten frees the endpoint rather than pinning a thread until restart.
AUTH_TIMEOUT = 300

# One at a time. Two flows would race for the same token file and, worse,
# put two consent windows on screen with nothing saying which is which.
_AUTH_LOCK = threading.Lock()
_INTAKE_LOCK = threading.Lock()
TEST_CREDENTIALS_ROUTE = "/settings/test-credentials"
SEND_ROUTE = "/mail/send"
CANCEL_ROUTE = "/mail/cancel-send"
SEND_NOW_ROUTE = "/mail/send-now"
WRITE_ROUTE = "/mail/write"
SEND_DELAY = 30          # seconds you have to change your mind
OUTBOX_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "data", "outbox.json")
UNMARKED_ROUTE = "/mail/unmarked"
CALENDAR_ROUTE = "/mail/calendar"
CALENDAR_ADD_ROUTE = "/mail/calendar/add"
CALENDAR_SKIP_ROUTE = "/mail/calendar/skip"
CALENDAR_STATE_ROUTE = "/mail/calendar/state"
CALENDAR_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "data", "calendar.json")
REMIND_ROUTE = "/mail/remind"
REMINDERS_ROUTE = "/mail/reminders"
PIPELINE_ROUTE = "/pipeline"
PIPELINE_SAVE_ROUTE = "/pipeline/save"
PIPELINE_ORDER_ROUTE = "/pipeline/order"
PIPELINE_ATTACH_ROUTE = "/pipeline/attach"
PIPELINE_DETACH_ROUTE = "/pipeline/detach"
PIPELINE_DELETE_ROUTE = "/pipeline/delete"
PIPELINE_RESTORE_ROUTE = "/pipeline/restore"
PIPELINE_ARCHIVE_ROUTE = "/pipeline/archive"
PIPELINE_UNARCHIVE_ROUTE = "/pipeline/unarchive"
PIPELINE_FILE_ROUTE = "/pipeline/file"
DISCIPLINES_ROUTE = "/settings/disciplines"
DISCIPLINE_RENAME_ROUTE = "/settings/disciplines/rename"
# The welcome mail to people who fill in the intake form (welcome.py).
WELCOME_ROUTE = "/settings/welcome"
WELCOME_TEST_ROUTE = "/settings/welcome/test"
SENT_ROUTE = "/mail/sent"
# Mailroom's contacts in Contacts.app, and so on the iPhone (2026-09-29).
CONTACTS_SYNC_ROUTE = "/contacts/sync"
CONTACTS_DECIDE_ROUTE = "/contacts/decide"
SENT_HIDE_ROUTE = "/mail/sent/hide"
# How far back the Sent list in Settings looks. A window on the journal,
# not a retention policy: nothing prunes outbox.json, because it is the
# only record that mail left this machine.
SENT_WINDOW_DAYS = 7
REFRESH_ROUTE = "/mail/refresh"
# When the archive was last fetched. The page asks when its tab comes back,
# to know whether what it is showing has been superseded.
FETCHED_ROUTE = "/mail/fetched"
MESSAGES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "data", "messages.json")
LINKS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "whatsapp_links.json")
ROOT = os.path.dirname(os.path.abspath(__file__))

PAGE_ROUTE = "/"
PAGE_FILE = os.path.join(ROOT, "mailroom.html")
BUILD_SCRIPT = os.path.join(ROOT, "build_app.py")
# Dev only, and 404 otherwise. The page polls it while you are working so
# that saving a file reloads the browser by itself; nothing in the app
# uses it, and a built page only asks for it when it was built in dev.
DEV_VERSION_ROUTE = "/__dev/version"

# One rebuild at a time. Two tabs reloading together should wait on one
# build rather than start two; build_app.py writes by rename, so the cost
# of losing this race would be the work, not the file.
_PAGE_LOCK = threading.Lock()

# Where a dropped export is filed. The same folder import_whatsapp.py
# scans, because the export must stay the only durable copy of the
# messages — a second copy somewhere else is a second place to delete.
EXPORT_DIR = import_whatsapp.DEFAULT_DIR

# The cap is on the decoded zip, so a mistaken drop of the wrong file is
# refused rather than filling the disk. Defined in mailroom.whatsapp so the
# page can warn with the same number this refuses on.
MAX_DROP_BYTES = whatsapp.MAX_EXPORT_BYTES

# file:// documents send Origin: null. Loopback origins are allowed too:
# opening the page through a local static server is a normal thing to do,
# and the threat this list guards against is a *remote* site reaching the
# CRM — which cannot present a loopback origin. Without this the page
# fails with "nothing is listening" when the server is in fact running and
# the browser is quietly blocking the response, which is a bad hour spent.
ALLOWED_ORIGINS = {"null"}
LOOPBACK_ORIGIN_RE = re.compile(
    r"^http://(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?$")


def origin_allowed(origin):
    return origin in ALLOWED_ORIGINS or bool(
        origin and LOOPBACK_ORIGIN_RE.match(origin))

_QUERY_RE = re.compile(r"\?\S*")
_ADDR_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def _scrub(text):
    """Strip query strings and bare addresses out of anything logged."""
    return _ADDR_RE.sub("[address]", _QUERY_RE.sub("?[redacted]", text))


# Replies waiting out their undo window. In memory on purpose: if this
# process dies during the window the reply is NOT sent, and that is the
# safe direction to fail — nothing goes out that someone might have pulled
# back. The journal on disk records what happened either way, so a send
# that never left is visible rather than silent.
_PENDING = {}
_PENDING_LOCK = threading.Lock()


# The archive is 56 MB and json.load of it costs well over a second. That
# was being paid on **every send and every Handled press**, before the
# reply was queued and therefore before the page could show anything — so
# pressing Send looked for several seconds like nothing had happened.
#
# Only headers are needed off those paths. The bodies are all of the size,
# so they are left out and what remains is a few MB, built once and reused.
# body_text and snippet are in here and body_html and body_raw are not,
# which is the whole reason this stays small: of the 56 MB, body_html is
# 36.6 and body_raw 9.4, while body_text is 2.0. The calendar route reads
# a body, so it gets the cheap one and shares this cache rather than
# reparsing the file on every press.
_ARCHIVE_FIELDS = ("message_id", "message_id_raw", "direction",
                   "account_key", "seen_in", "from", "reply_to", "cc",
                   "subject", "references", "unread", "date",
                   "body_text", "snippet")
_ARCHIVE_LOCK = threading.Lock()
_ARCHIVE = {"stamp": None, "by_id": {}, "messages": [], "fetched_at": None}


def _archive_stamp():
    """What makes a cached archive stale: the file changing at all."""
    try:
        info = os.stat(MESSAGES_FILE)
    except OSError:
        return None
    return (info.st_mtime_ns, info.st_size)


def fetched_at(path=None):
    """When data/messages.json was fetched, from its first bytes, or None.

    Not through archive_headers(): this is asked every time a tab comes
    back, and parsing 170 MB to read one date at the top is not worth it.
    """
    try:
        with open(path or MESSAGES_FILE, encoding="utf-8",
                  errors="replace") as handle:
            found = re.match(r'\{\s*"fetched_at":\s*"([^"]+)"',
                             handle.read(200))
    except OSError:
        return None
    return found.group(1) if found else None


def checked_at():
    """When a fetch last looked, which with nothing new writes no archive."""
    try:
        with open(os.path.join(ROOT, "data", "fetch_checked.json"),
                  encoding="utf-8") as handle:
            return json.load(handle).get("checked_at")
    except (OSError, ValueError, AttributeError):
        return None


def archive_headers():
    """(by_id, messages, fetched_at) from data/messages.json, cached.

    Keyed on the file's mtime and size rather than on a clock, so a fetch
    landing invalidates it at that moment and nothing here can answer with
    mail that has been superseded. The lock is held across the parse on
    purpose: two requests arriving together should wait on one parse
    rather than start two.

    Headers only — no body_text, no body_html. Every caller here is
    deciding who a reply goes to or which mailbox to mark, and none of
    them reads a body. Redaction is unaffected: nothing on this path was
    ever going to leave the machine.
    """
    stamp = _archive_stamp()
    with _ARCHIVE_LOCK:
        if stamp is not None and _ARCHIVE["stamp"] == stamp:
            return (_ARCHIVE["by_id"], _ARCHIVE["messages"],
                    _ARCHIVE["fetched_at"])
        try:
            with open(MESSAGES_FILE, encoding="utf-8") as handle:
                archive = json.load(handle)
        except (OSError, ValueError) as exc:
            raise mark_read.MarkError(f"cannot read the archive: {exc}")

        messages = [{key: message[key] for key in _ARCHIVE_FIELDS
                     if key in message}
                    for message in archive.get("messages") or []]
        by_id = {}
        for message in messages:
            # An id can appear twice, inbox and sent. The inbox copy is the
            # one a reply answers, so it wins; find_original re-checks.
            key = message.get("message_id")
            if key and (key not in by_id
                        or message.get("direction") == "inbox"):
                by_id[key] = message
        _ARCHIVE.update(stamp=stamp, by_id=by_id, messages=messages,
                        fetched_at=archive.get("fetched_at"))
        return by_id, messages, _ARCHIVE["fetched_at"]


# What has been put in a calendar, so the button can say so and a second
# press is a decision rather than an accident. Same shape and the same
# discipline as the outbox journal: what happened, never what was said.
_CALENDAR_LOCK = threading.Lock()


def read_calendar_log():
    try:
        with open(CALENDAR_FILE, encoding="utf-8") as handle:
            log = json.load(handle)
    except (OSError, ValueError):
        return []
    return log if isinstance(log, list) else []


def calendar_added():
    """message_id -> the last time it was added, for the page to show."""
    added = {}
    for entry in read_calendar_log():
        key = entry.get("message_id")
        if key:
            added[key] = entry
    return added


def journal_calendar(entry):
    try:
        with _CALENDAR_LOCK:
            log = read_calendar_log()
            log.append(entry)
            os.makedirs(os.path.dirname(CALENDAR_FILE), exist_ok=True)
            with open(CALENDAR_FILE, "w", encoding="utf-8") as handle:
                json.dump(log[-500:], handle, indent=2, ensure_ascii=False)
            os.chmod(CALENDAR_FILE, 0o600)
    except OSError:
        pass       # a journal that cannot be written must not lose the event


# --- the Contacts.app sync ---------------------------------------------------
#
# A pass reads the whole book (~17 s) and may write a few hundred cards, so
# it never runs on a request thread. One at a time — contacts_sync holds a
# file lock too, for refresh.py's sake — and a save schedules one a little
# later rather than one per keystroke.

CONTACTS_DELAY = 20            # seconds after the last save
_CONTACTS_TIMER = None
_CONTACTS_LOCK = threading.Lock()
_CONTACTS_STATE = {"running": False}


def run_contacts_sync(force=False):
    """One pass in the background, if the sync is switched on (or forced,
    which is Start syncing). The outcome goes into `meta` for Settings."""
    with _CONTACTS_LOCK:
        if _CONTACTS_STATE["running"]:
            return False
        _CONTACTS_STATE["running"] = True

    def work():
        db = None
        try:
            db = store.open_db()
            conf = contacts_sync.settings(db)
            if not (force or conf.get("enabled")):
                return
            started = store.now()
            try:
                summary = contacts_sync.run(db, contacts_app)
                last = {"at": started, "ok": True,
                        "counts": {k: len(v) for k, v in summary.items()
                                   if isinstance(v, list)},
                        "pulled": summary["pulled"][:50],
                        "errors": summary["errors"][:20]}
            except contacts_sync.Busy:
                return
            except Exception as exc:          # noqa: BLE001 — shown in Settings
                last = {"at": started, "ok": False,
                        "error": f"{type(exc).__name__}: {exc}"[:400]}
            conf = contacts_sync.settings(db)
            conf["last"] = last
            contacts_sync.save_settings(db, conf)
        except Exception:                     # noqa: BLE001 — the store itself
            pass
        finally:
            if db is not None:
                db.close()
            with _CONTACTS_LOCK:
                _CONTACTS_STATE["running"] = False

    threading.Thread(target=work, daemon=True).start()
    return True


def schedule_contacts_sync():
    """A save happened: sync a little later, once, however many followed."""
    global _CONTACTS_TIMER
    with _CONTACTS_LOCK:
        if _CONTACTS_TIMER is not None:
            _CONTACTS_TIMER.cancel()
        _CONTACTS_TIMER = threading.Timer(CONTACTS_DELAY, run_contacts_sync)
        _CONTACTS_TIMER.daemon = True
        _CONTACTS_TIMER.start()


def warm_archive():
    """Parse the archive off the request path, so no send waits for it.

    Called at startup and after a rebuild — a rebuild is what happens
    after a fetch lands, which is the one moment the index goes stale. The
    page is asked for far more often than mail is sent, so by the time
    Send is pressed this has almost always already run.

    Best-effort and silent on purpose: it is a cache being primed. If it
    fails, the next real caller parses the file itself exactly as before,
    and nothing about the answer changes.
    """
    def run():
        try:
            archive_headers()
        except Exception:            # noqa: BLE001 — priming must not raise
            pass
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def preflight(account):
    """Raise if this account could not send, before anything is queued."""
    if account.get("route") == "gmail":
        if not mark_read.has_write_token(account["key"]):
            raise send_mail.SendError(
                f"{account['key']}: no write token, or it predates sending. "
                f"Grant it with\n"
                f"  ./venv/bin/python authorise_write.py --only "
                f"{account['key']}")
    else:
        config.imap_credentials(account)
        send_mail.smtp_settings(account, os.environ)


# The journal is read-modify-written whole, and it now has three writers:
# a send firing, a cancel, and the x in the Sent list. One lock over all of
# them, because two that interleave lose whichever wrote first.
_OUTBOX_LOCK = threading.Lock()


def read_journal():
    """Everything in the journal, oldest first. [] if it cannot be read."""
    try:
        with open(OUTBOX_FILE, encoding="utf-8") as handle:
            log = json.load(handle)
    except (OSError, ValueError):
        return []
    return log if isinstance(log, list) else []


def _write_journal(log):
    os.makedirs(os.path.dirname(OUTBOX_FILE), exist_ok=True)
    with open(OUTBOX_FILE, "w", encoding="utf-8") as handle:
        json.dump(log[-500:], handle, indent=2, ensure_ascii=False)
    os.chmod(OUTBOX_FILE, 0o600)


def journal(entry):
    """Append one line of what happened. No message body is written here.

    The archive already holds mail; a second copy of outgoing text on disk
    would be a new place to leak from for no benefit. Recipient, subject
    and status are enough to answer 'did that go?'.
    """
    try:
        with _OUTBOX_LOCK:
            log = read_journal()
            log.append(entry)
            _write_journal(log)
    except OSError:
        pass          # a journal that cannot be written must not block a send


def _stamp(text):
    """One journal timestamp as an aware datetime, or None."""
    try:
        moment = datetime.fromisoformat(str(text))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def sent_last_week(now=None):
    """The last SENT_WINDOW_DAYS of sends, newest first, minus hidden ones.

    `from` is resolved out of the roster for rows written before the
    address was journalled, so a line from an older send still names the
    mailbox it left from rather than a bare account key.
    """
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(
        days=SENT_WINDOW_DAYS)
    try:
        addresses = {a["key"]: a.get("address") for a in config.load_roster()}
    except Exception:                           # noqa: BLE001
        addresses = {}    # a roster that will not load must not empty this

    # "sent" and "failed" both, because a send that failed was written to
    # the journal and then filtered out of the one screen that shows it —
    # the single durable record of a failure never reached a reader. A
    # queued row is still on its way and is not listed; nothing else is.
    rows = []
    for entry in read_journal():
        if entry.get("status") not in ("sent", "failed") or entry.get("hidden"):
            continue
        at = _stamp(entry.get("at"))
        if at is None or at < cutoff:
            continue
        key = entry.get("account") or ""
        rows.append({"id": entry.get("id"),
                     "subject": entry.get("subject") or "",
                     "to": entry.get("to") or [],
                     "cc": entry.get("cc") or [],
                     "from": (entry.get("from") or addresses.get(key)
                              or key),
                     "account": key,
                     "at": entry.get("at"),
                     "status": entry.get("status"),
                     "error": entry.get("error"),
                     # Older rows predate filing entirely. None means "not
                     # known", which is not the same as "not filed", and the
                     # page says so rather than accusing a good send.
                     "filed": entry.get("filed"),
                     "filed_to": entry.get("filed_to"),
                     "filing_error": entry.get("filing_error")})
    rows.sort(key=lambda row: row["at"] or "", reverse=True)
    return rows


def hide_sent(queued_id, hidden=True):
    """Show or hide one line of the Sent list. True if there was one.

    Sets a flag on every journal row for that send and deletes nothing.
    The x tidies a list; it does not erase the record that mail left this
    machine, and keeping the row is also what makes undo an undo rather
    than a second row invented to look like the first.
    """
    with _OUTBOX_LOCK:
        log = read_journal()
        found = False
        for entry in log:
            if entry.get("id") == queued_id:
                entry["hidden"] = bool(hidden)
                found = True
        if found:
            try:
                _write_journal(log)
            except OSError as exc:
                raise send_mail.SendError(
                    f"the journal could not be written: {exc}")
    return found


def queue_send(original, account, text, cc=None, html=False):
    """Hold the reply for SEND_DELAY seconds, then send it."""
    cc = list(cc or [])
    return _queue(account, send_mail.reply_recipients(original), cc,
                  send_mail.reply_subject(original),
                  lambda: deliver(original, account, text, cc, html))


def queue_new(to_address, account, subject, text, html=False):
    """Hold a new message for SEND_DELAY seconds, then send it.

    Write on a notification (2026-10-19). The same window, journal, Undo
    and Send now as a reply; only what is built differs.
    """
    return _queue(account, [to_address], [], subject,
                  lambda: deliver_new(to_address, account, subject, text,
                                      html))


def _queue(account, to, cc, subject, send):
    """The undo window and the journal, for whatever `send` delivers."""
    queued_id = uuid.uuid4().hex[:12]

    def fire():
        with _PENDING_LOCK:
            if _PENDING.pop(queued_id, None) is None:
                return              # cancelled between firing and the lock
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        try:
            result = send()
            # `filed` is the answer to "will I see this in my mail app?".
            # Kept beside the send rather than inferred later: it is only
            # knowable at this moment, and a reply that went out but was
            # never filed is exactly the case this journal exists to make
            # visible.
            journal({"id": queued_id, "status": "sent", "to": to, "cc": cc,
                     "subject": subject, "account": account["key"],
                     "from": account["address"], "at": stamp,
                     "filed": bool(result.get("filed")),
                     "filed_to": result.get("filed_to"),
                     "filing_error": result.get("filing_error")})
        except Exception as exc:                # noqa: BLE001 — journal it
            journal({"id": queued_id, "status": "failed", "to": to, "cc": cc,
                     "subject": subject, "account": account["key"],
                     "from": account["address"], "at": stamp,
                     "error": str(exc)})

    timer = threading.Timer(SEND_DELAY, fire)
    timer.daemon = True
    # The closure is kept beside its timer so Send now can run the same
    # code path the timer would have. `fire` pops _PENDING under the lock
    # before doing anything, so the timer and the button racing each other
    # cannot send twice — whichever gets there second finds nothing.
    with _PENDING_LOCK:
        _PENDING[queued_id] = {"timer": timer, "fire": fire}
    timer.start()

    journal({"id": queued_id, "status": "queued", "to": to, "cc": cc,
             "subject": subject, "account": account["key"],
             "from": account["address"],
             "at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    return {"queued_id": queued_id, "delay": SEND_DELAY, "to": to, "cc": cc,
            "subject": subject, "account": account["key"],
            "from": account["address"]}


def send_now(queued_id):
    """Stop waiting and send it. True if there was something to send.

    Nothing is decided here. The reply was written, confirmed and queued
    by /mail/send; this only shortens the window it is sitting in.
    """
    with _PENDING_LOCK:
        entry = _PENDING.get(queued_id)
        if entry is None:
            return False
        entry["timer"].cancel()
    entry["fire"]()          # pops _PENDING itself, so it cannot double up
    return True


def cancel_send(queued_id):
    """True if it was still waiting and has now been stopped."""
    with _PENDING_LOCK:
        entry = _PENDING.pop(queued_id, None)
    if entry is None:
        return False
    entry["timer"].cancel()
    journal({"id": queued_id, "status": "cancelled",
             "at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    return True


def find_original(message_id):
    """The archived message, and the account roster entry that received it.

    Replying from the account it arrived on is not a nicety: answering a
    business address from a personal Gmail is a real mistake and an
    invisible one, because the sender sees it and you do not.
    """
    try:
        by_id, _messages, _fetched = archive_headers()
    except mark_read.MarkError as exc:
        raise send_mail.SendError(str(exc))

    original = by_id.get(message_id)
    if not original or original.get("direction") != "inbox":
        raise send_mail.SendError("no inbox message with that id")

    config.load_dotenv()
    roster = {a["key"]: a for a in config.load_roster()}
    # The account that RECEIVED it, from seen_in — not the record's own
    # account_key, which after deduplication is whichever copy had the
    # fuller body. For a message you also hold a Sent copy of, that is the
    # sending account, and replying from it would answer from the wrong
    # address without anything looking wrong on this side.
    arrived = next((s["account_key"] for s in original.get("seen_in") or []
                    if s.get("direction") == "inbox"), None)
    account = roster.get(arrived or original.get("account_key"))
    if not account:
        raise send_mail.SendError(
            f"the account that received this ({original.get('account_key')}) "
            f"is no longer in accounts.yaml")
    return original, account


def deliver(original, account, text, cc=None, html=False):
    """Build and send. Returns what was sent, for the page to show back."""
    from_address = account["address"]
    message = send_mail.build_reply(
        original, text,
        from_name=os.environ.get("MAILROOM_FROM_NAME") or "",
        from_address=from_address, cc=cc or None, html=html)

    sent_id, filed, filed_to, filing_error = send_mail.dispatch(
        account, message, os.environ)

    return {
        "sent_id": sent_id,
        "filed": filed,
        "filed_to": filed_to,
        "filing_error": filing_error,
        "cc": [a.strip() for a in (message["Cc"] or "").split(",")
               if a.strip()],
        "to": [a.strip() for a in (message["To"] or "").split(",")],
        "subject": message["Subject"],
        "account": account["key"],
        "from": from_address,
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def deliver_new(to_address, account, subject, text, html=False):
    """Build and send a message that is not a reply. Same shape as deliver."""
    from_address = account["address"]
    message = send_mail.build_message(
        to_address, subject, text,
        from_name=os.environ.get("MAILROOM_FROM_NAME") or "",
        from_address=from_address, html=html)
    sent_id, filed, filed_to, filing_error = send_mail.dispatch(
        account, message, os.environ)
    return {
        "sent_id": sent_id,
        "filed": filed,
        "filed_to": filed_to,
        "filing_error": filing_error,
        "cc": [],
        "to": [message["To"]],
        "subject": message["Subject"],
        "account": account["key"],
        "from": from_address,
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def contact_address(contact_id):
    """A contact's primary email, as the store holds it. SendError if none.

    This is where Write's recipient comes from, and the only place: the
    page names the contact, never the address. An addition still waiting
    on Apply is not in the store and so cannot be written to yet.
    """
    try:
        db = store.open_db()
    except (OSError, sqlite3.Error) as exc:
        raise send_mail.SendError(f"cannot open the store: {exc}")
    try:
        contact = store.get_contact(db, contact_id)
    finally:
        db.close()
    if contact is None:
        raise send_mail.SendError(
            "that contact is not in the CRM yet — an addition waits on "
            "Apply before mail can go to it")
    if not (contact.get("email") or "").strip():
        raise send_mail.SendError("that contact has no email address")
    return send_mail.single_address(contact["email"])


def mark_read_ids(message_ids):
    """Mark these Message-IDs read wherever the archive saw them.

    Returns (total marked, per-account counts, skipped). Grouping by
    account first means one API call or one IMAP connection per mailbox
    rather than one per message.

    A failure on one account does not silently lose the others: the first
    one to fail raises, but everything already marked stays marked, and the
    page re-reads state from the next fetch rather than from this reply.
    """
    wanted = set(message_ids)
    _, messages, _unused = archive_headers()

    by_account, skipped = {}, []
    for message in messages:
        if message.get("message_id") not in wanted:
            continue
        for sighting in message.get("seen_in") or []:
            if sighting.get("direction") != "inbox":
                continue
            by_account.setdefault(sighting["account_key"], []).append(
                (message["message_id"], sighting.get("source_id")))

    found = {m for ids in by_account.values() for m, _ in ids}
    skipped = sorted(wanted - found)

    config.load_dotenv()
    roster = {a["key"]: a for a in config.load_roster()}

    total, per_account = 0, {}
    for key, pairs in sorted(by_account.items()):
        account = roster.get(key)
        if not account:
            continue
        if account.get("route") == "gmail":
            done = mark_read.mark_gmail(account, [s for _, s in pairs])
        else:
            creds = config.imap_credentials(account)
            done = mark_read.mark_imap(account, creds, [m for m, _ in pairs])
        per_account[key] = done
        total += done
    return total, per_account, skipped


def unmarked_handled():
    """Handled here, still unread in the mailbox: a mark that did not land.

    The timestamp comparison is the whole safety of this. `unread` in the
    archive is only as fresh as the last fetch, so a message handled since
    then is *expected* to still read unread and must not be counted — that
    is a stale snapshot, not a failed write. Only one handled BEFORE the
    fetch that produced this archive, and still unread in it, is a message
    the write genuinely missed.

    Two of these were found on 2026-08-31, both from before a write token
    existed. Nothing retried them and nothing ever would have: the toast
    that reported the failure was gone thirty seconds later, and Handled
    is pressed once.
    """
    _, messages, fetched_at = archive_headers()
    fetched = _stamp(fetched_at)
    if fetched is None:
        return []

    try:
        db = store.open_db()
    except (OSError, sqlite3.Error) as exc:
        raise mark_read.MarkError(f"cannot open the store: {exc}")
    try:
        handled = {row["key"]: row["updated_at"] for row in db.execute(
            "SELECT key, updated_at FROM pending WHERE kind = 'handled'")}
    finally:
        db.close()

    missed = []
    for message in messages:
        if not message.get("unread"):
            continue
        when = _stamp(handled.get(message.get("message_id")))
        if when is None or when >= fetched:
            continue          # handled since the fetch: the snapshot is old
        if any(s.get("direction") == "inbox"
               for s in message.get("seen_in") or []):
            missed.append(message["message_id"])
    return missed


def stored_ids():
    """Ids that contacts.json actually holds right now."""
    try:
        with open(summarise_chat.CONTACTS_FILE, encoding="utf-8") as handle:
            return {c["id"] for c in json.load(handle).get("contacts") or []}
    except (OSError, ValueError, KeyError):
        return set()


def create_contact(record, contact_id):
    """Write one hand-added contact into the store. Returns an error, or None.

    Deliberately routed through apply_edits.py rather than writing here:
    that script backs the store up first, refuses fields the page cannot
    edit, and refuses an id it does not recognise. Duplicating any of that
    would mean two write paths into contacts.json with different rules,
    which is how the careful one stops being the one that runs.

    Only `hand-` ids are accepted. Those are the ones the CRM tab mints for
    a contact typed in by hand; anything else naming an id the store does
    not have is a stale page or a mistake, and inventing a record for it
    would write a person into the store who was never added.
    """
    if not contact_id.startswith("hand-"):
        return (f"refusing to create {contact_id!r}: not a hand-added id. "
                f"Export your edits and run apply_edits.py instead.")
    if record.get("id") != contact_id:
        return "the record does not carry the id it was assigned to"

    export = {"added": [record], "edits": {}, "merges": [], "deleted": []}
    handle = tempfile.NamedTemporaryFile(
        "w", suffix=".json", delete=False, encoding="utf-8")
    try:
        json.dump(export, handle, ensure_ascii=False)
        handle.close()
        os.chmod(handle.name, 0o600)
        result = subprocess.run(
            [sys.executable, os.path.join(ROOT, "apply_edits.py"),
             handle.name, "--yes"],
            cwd=ROOT, capture_output=True, text=True, timeout=120)
    finally:
        try:
            os.unlink(handle.name)
        except OSError:
            pass

    if result.returncode != 0:
        return ("apply_edits.py refused the new contact: "
                + ((result.stderr or result.stdout or "").strip()[-400:]))
    return None


def write_link(wanted_file, contact_id, by):
    """Assign one export filename to one contact in whatsapp_links.json.

    import_whatsapp.py treats this file as outranking every heuristic it
    has. Only the assignment is stored — attaching it to the contact is
    still merge_whatsapp.py's job, with its backup, so there is one write
    path into the contact store and not two.

    An empty contact id is rejected by both callers before they get here,
    so this is always an assignment and never a silent clear. Unlinking
    is a separate, explicit thing if it is ever wanted.
    """
    links = {}
    if os.path.exists(LINKS_FILE):
        try:
            with open(LINKS_FILE, encoding="utf-8") as handle:
                links = json.load(handle) or {}
        except (OSError, ValueError):
            links = {}
    links[wanted_file] = {
        "contact": contact_id,
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "by": by,
    }
    try:
        with open(LINKS_FILE, "w", encoding="utf-8") as handle:
            json.dump(links, handle, indent=2, ensure_ascii=False)
        os.chmod(LINKS_FILE, 0o600)
    except OSError as exc:
        return f"cannot write the links file: {exc}"
    return None


def safe_export_name(filename):
    """A name we are willing to create in the exports folder.

    The browser hands us whatever the file was called, which is a
    stranger's string: it can hold path separators, control characters,
    leading dots, or nothing at all. Only the basename survives it.

    It must also contain "chat", because whatsapp.chat_files() indexes on
    that and a file it does not index is one that silently never arrives.
    WhatsApp's own name is "WhatsApp Chat - Jane Bloggs.zip"; a file
    renamed since gets the prefix put back rather than being refused.
    """
    base = os.path.basename((filename or "").replace("\\", "/"))
    base = "".join(ch for ch in base if ch.isprintable())
    base = base.strip().lstrip(".").strip()
    if base.lower().endswith(".zip"):
        base = base[:-4].strip()
    base = base[:120].strip() or "dropped"
    if "chat" not in base.lower():
        base = f"WhatsApp Chat - {base}"
    return f"{base}.zip"


def store_export(data, filename):
    """Validate a dropped export and file it. -> (name, facts, error).

    Validated before anything lands in the exports folder, and with the
    real parser rather than a look at the extension. That folder syncs to
    Dropbox and this is the only route by which a browser can put a file
    in it, so "it is a zip" is not the question — "it is a chat export"
    is. A file that fails is never written.

    The zip itself is what is kept. Nothing is extracted to disk: the
    transcript is read out of the archive in memory, exactly as
    import_whatsapp.py and summarise_chat.py read it later, so the
    messages keep having one durable home.
    """
    if not os.path.isdir(EXPORT_DIR):
        return None, None, f"the exports folder is not there: {EXPORT_DIR}"

    # Into the destination folder, so the rename at the end is atomic and
    # cannot leave a half-written zip where the importer will find it.
    # ".part" is not ".zip", so chat_files() ignores it even mid-write.
    handle = tempfile.NamedTemporaryFile(
        delete=False, dir=EXPORT_DIR, prefix=".dropped-", suffix=".part")
    temp = handle.name
    try:
        with handle:
            handle.write(data)
        os.chmod(temp, 0o600)

        text = whatsapp.read_export(temp)
        if text is None:
            return None, None, ("that .zip has no chat transcript in it — a "
                                "WhatsApp export contains a _chat.txt")
        parsed = whatsapp.parse(text)
        if not parsed["messages"]:
            return None, None, ("that export has no readable messages — it "
                                "may be an export of an empty chat")
        facts = whatsapp.profile_facts(parsed, import_whatsapp.OWN_NAMES)

        name = safe_export_name(filename)
        final = os.path.join(EXPORT_DIR, name)
        # Re-dropping the same file is not an error and must not make a
        # second copy: identical bytes mean the export is already filed.
        stem, ext = os.path.splitext(name)
        count = 2
        while os.path.exists(final):
            with open(final, "rb") as existing:
                if existing.read() == data:
                    os.unlink(temp)
                    return os.path.basename(final), facts, None
            # " 2" is WhatsApp's own suffix for a re-export, and
            # chat_title() already strips it, so the title is unchanged.
            name = f"{stem} {count}{ext}"
            final = os.path.join(EXPORT_DIR, name)
            count += 1

        os.replace(temp, final)
        temp = None
        return name, facts, None
    except (OSError, zipfile.BadZipFile) as exc:
        return None, None, f"cannot read that file: {exc}"
    finally:
        if temp and os.path.exists(temp):
            try:
                os.unlink(temp)
            except OSError:
                pass


def review():
    """Per-chat state, for the page to show after an import.

    Deliberately says what happened to every chat, not only the failures.
    A matcher that guessed right is still a guess, and the case that
    started this — a chat quietly attaching to the wrong person, or to
    nobody — is invisible if the page only reports counts. No message
    content is included: title, filename, counts and the match.
    """
    try:
        with open(summarise_chat.WHATSAPP_FILE, encoding="utf-8") as handle:
            chats = json.load(handle)["chats"]
    except (OSError, ValueError, KeyError):
        return []

    labels = {}
    try:
        with open(summarise_chat.CONTACTS_FILE, encoding="utf-8") as handle:
            for contact in json.load(handle).get("contacts") or []:
                labels[contact["id"]] = (contact.get("display_name")
                                         or contact.get("company")
                                         or contact["id"])
    except (OSError, ValueError):
        pass

    out = []
    for chat in chats:
        ids = chat.get("contact_ids") or []
        out.append({
            "file": chat["file"],
            "title": chat["title"],
            "messages": chat["facts"]["messages_total"],
            "first": chat["facts"]["first"],
            "last": chat["facts"]["last"],
            "matched_how": chat.get("matched_how"),
            "contact_ids": ids,
            "contact_labels": [labels.get(i, i) for i in ids],
            "assigned_to": chat.get("assigned_to"),
            "settled": len(ids) == 1,
        })
    out.sort(key=lambda c: (c["settled"], -c["messages"]))
    return out


# --- credential fields -----------------------------------------------------
#
# What the credentials tab can fill in, derived from the roster rather than
# listed by hand: adding a fifth account to accounts.yaml is still a change
# to that file only, and its boxes appear here without anyone editing this.
#
# The variable names are the ones mailroom/config.py and
# mailroom/send_mail.py already read. They are built by the same rule those
# modules use, so a rename there cannot leave this tab quietly writing a
# key nothing reads.

SHARED_FIELDS = [
    {"name": "ANTHROPIC_API_KEY", "label": "Anthropic API key",
     "kind": "password", "required": False,
     "hint": "Only for Summarise chat, which sends one redacted transcript "
             "to the API. Everything else on this page is local."},
]


def credential_fields(account):
    """The .env boxes for one account, in the order they should be shown."""
    if account.get("route") != "imap":
        return []
    imap = config.env_prefix(account["key"])
    smtp = "MAILROOM_SMTP_" + account["key"].upper().replace("-", "_")
    fields = [
        {"name": f"{imap}_HOST", "label": "IMAP server", "kind": "text",
         "required": True, "placeholder": "imap.example.com",
         "hint": "Where the mail is read from."},
        {"name": f"{imap}_PORT", "label": "IMAP port", "kind": "number",
         "required": False, "placeholder": "993",
         "hint": "993 is implicit TLS, and the default."},
        {"name": f"{imap}_USER", "label": "Username", "kind": "text",
         "required": True, "placeholder": account.get("address") or "",
         "hint": "Usually the full address."},
        {"name": f"{imap}_PASSWORD", "label": "Password", "kind": "password",
         "required": True,
         "hint": "Stored in .env, which is gitignored and mode 600. It is "
                 "never sent back to this page once saved."},
        {"name": f"{smtp}_HOST", "label": "SMTP server", "kind": "text",
         "required": False, "placeholder": "smtp.example.com",
         "hint": "Only needed to send a reply. The mailbox password above "
                 "is reused; the submission host is often not the IMAP one, "
                 "so it is asked for rather than guessed."},
        {"name": f"{smtp}_PORT", "label": "SMTP port", "kind": "number",
         "required": False, "placeholder": "587",
         "hint": "587 is STARTTLS, 465 is implicit TLS."},
    ]
    return [with_status(field) for field in fields]


def with_status(field):
    """One field, plus whether .env has it — never plus its value."""
    return dict(field, **envfile.status([field["name"]])[field["name"]])


def allowed_env_keys():
    """Every key this route will write, and no others.

    Built from the roster on each request rather than cached: a fifth
    account added to accounts.yaml is fillable without restarting the
    server, and a key that is not an account setting is refused.
    """
    keys = {field["name"] for field in SHARED_FIELDS}
    try:
        accounts = config.load_roster()
    except config.ConfigError:
        return keys
    for account in accounts:
        keys.update(field["name"] for field in credential_fields(account))
    return keys


def gmail_credential_state(key):
    """What the two OAuth tokens for a Gmail account look like right now.

    Gmail has no password to type, so the tab answers the question it can
    answer: which token is present, and what a missing one costs you.
    """
    if not os.path.exists(config.token_path(key)):
        return {"ok": False,
                "detail": "No read token. Run fetch_mail.py once to "
                          "authorise reading this mailbox."}
    write_state = {
        "ok": "Write token present and correctly scoped.",
        "missing": "No write token — Handled and Reply do nothing until you "
                   "run authorise_write.py.",
        "unreadable": "The write token is there but could not be read. It "
                      "may be being rewritten right now; try again.",
        "under-scoped": "The write token predates sending. Re-run "
                        "authorise_write.py to add it.",
    }
    state = mark_read.token_state(key)
    return {"ok": True,
            "detail": "Read token present. "
                      + write_state.get(state, state)}


def _build_inputs():
    """Everything build_app.py reads that can leave its output behind.

    data/mailroom.db is deliberately not here. Every /crm/save writes to
    it and almost nothing it holds is baked into the page — the two routes
    that do change what is baked in, apply-edits and reclassify, rebuild
    the page themselves. Watching it would mean a rebuild after every edit
    that was saved, to produce the same bytes.
    """
    yield BUILD_SCRIPT
    yield summarise_chat.CONTACTS_FILE
    yield MESSAGES_FILE
    package = os.path.join(ROOT, "mailroom")
    try:
        names = sorted(os.listdir(package))
    except OSError:
        names = []
    for name in names:
        if name.endswith(".py"):
            yield os.path.join(package, name)


def _page_out_of_date():
    """True if the page is missing, or older than something it is built from."""
    try:
        built = os.path.getmtime(PAGE_FILE)
    except OSError:
        return True
    for path in _build_inputs():
        try:
            if os.path.getmtime(path) > built:
                return True
        except OSError:
            # A missing input is build_app.py's complaint to make, with a
            # better error than anything this could invent.
            continue
    return False


def _rebuild_page():
    """(ok, output). The output is only read when it failed."""
    try:
        result = subprocess.run(
            [sys.executable, BUILD_SCRIPT], cwd=ROOT,
            capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"could not run build_app.py: {exc}"
    if result.returncode == 0:
        return True, ""
    return False, ((result.stderr or "") + "\n"
                   + (result.stdout or "")).strip()[-4000:]


def _build_failed_html(detail):
    """The failure, rather than a page that quietly is not what the code says."""
    return BUILD_FAILED_PAGE.replace(
        "%DETAIL%", html.escape(detail or "no output")).encode("utf-8")


BUILD_FAILED_PAGE = """<!doctype html>
<meta charset="utf-8"><title>Mailroom — rebuild failed</title>
<style>
 body{background:#0e0e0e;color:#e5e2e1;margin:0;padding:56px 28px;
   font:14px/1.6 ui-monospace,SFMono-Regular,Menlo,monospace;max-width:940px}
 h1{font:600 19px/1.4 -apple-system,system-ui,sans-serif;margin:0 0 8px;
   color:#ffb4ab}
 p{color:#8b8b8b;margin:0 0 20px}
 a{color:#00e599}
 pre{background:#131313;border:1px solid #2a2a2a;border-radius:8px;
   padding:16px;overflow-x:auto;white-space:pre-wrap}
</style>
<h1>The page could not be rebuilt</h1>
<p>build_app.py failed, so here is what it said — better than a page that
  quietly is not what the code says. The last good build is still on disk:
  <a href="/?stale=1">open it anyway</a>.</p>
<pre>%DETAIL%</pre>
"""


class Handler(BaseHTTPRequestHandler):
    server_version = "MailroomCRM/1"
    sys_version = ""

    def _send(self, status, payload, origin=None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if origin_allowed(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        origin = self.headers.get("Origin")
        self.send_response(204)
        if origin_allowed(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods",
                             "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Max-Age", "600")
            self.send_header("Vary", "Origin")
        self.end_headers()

    def do_POST(self):
        origin = self.headers.get("Origin")
        parsed = urlparse(self.path)
        if parsed.path not in (LINK_ROUTE, DROP_ROUTE, MARK_ROUTE, SEND_ROUTE,
                               CANCEL_ROUTE, SAVE_ROUTE, RECLASSIFY_ROUTE,
                               CREDENTIALS_ROUTE, TEST_CREDENTIALS_ROUTE,
                               ACCOUNTS_ROUTE, AUTHORISE_ROUTE, APPLY_ROUTE,
                               DRAFT_ROUTE, OPENINGS_ROUTE,
                               SENT_HIDE_ROUTE, SEND_NOW_ROUTE, WRITE_ROUTE,
                               CALENDAR_ROUTE, CALENDAR_ADD_ROUTE,
                               CALENDAR_SKIP_ROUTE, REMIND_ROUTE,
                               PIPELINE_SAVE_ROUTE, PIPELINE_ORDER_ROUTE,
                               PIPELINE_ATTACH_ROUTE, PIPELINE_DETACH_ROUTE,
                               PIPELINE_DELETE_ROUTE, PIPELINE_RESTORE_ROUTE,
                               PIPELINE_ARCHIVE_ROUTE,
                               PIPELINE_UNARCHIVE_ROUTE,
                               DISCIPLINES_ROUTE, DISCIPLINE_RENAME_ROUTE,
                               INTAKE_ROUTE, WELCOME_ROUTE,
                               WELCOME_TEST_ROUTE, CONTACTS_SYNC_ROUTE,
                               CONTACTS_DECIDE_ROUTE):
            self._send(404, {"error": "not found"}, origin)
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, OSError) as exc:
            self._send(400, {"error": f"unreadable body: {exc}"}, origin)
            return
        if not isinstance(body, dict):
            self._send(400, {"error": "body must be a JSON object"}, origin)
            return
        if parsed.path == MARK_ROUTE:
            self._mark_read(body, origin)
            return
        if parsed.path == SEND_ROUTE:
            self._send_reply(body, origin)
            return
        if parsed.path == CANCEL_ROUTE:
            self._cancel_send(body, origin)
            return
        if parsed.path == SEND_NOW_ROUTE:
            self._send_now(body, origin)
            return
        if parsed.path == WRITE_ROUTE:
            self._write_new(body, origin)
            return
        if parsed.path == CALENDAR_ROUTE:
            self._calendar(body, origin)
            return
        if parsed.path == CALENDAR_ADD_ROUTE:
            self._calendar_add(body, origin)
            return
        if parsed.path == REMIND_ROUTE:
            self._remind(body, origin)
            return
        if parsed.path == PIPELINE_SAVE_ROUTE:
            self._pipeline_save(body, origin)
            return
        if parsed.path == PIPELINE_ORDER_ROUTE:
            self._pipeline_order(body, origin)
            return
        if parsed.path == PIPELINE_ATTACH_ROUTE:
            self._pipeline_attach(body, origin)
            return
        if parsed.path == PIPELINE_DETACH_ROUTE:
            self._pipeline_detach(body, origin)
            return
        if parsed.path == PIPELINE_DELETE_ROUTE:
            self._pipeline_delete(body, origin)
            return
        if parsed.path == PIPELINE_RESTORE_ROUTE:
            self._pipeline_restore(body, origin)
            return
        if parsed.path in (PIPELINE_ARCHIVE_ROUTE, PIPELINE_UNARCHIVE_ROUTE):
            self._pipeline_archive(body, origin,
                                   back=parsed.path == PIPELINE_UNARCHIVE_ROUTE)
            return
        if parsed.path == DISCIPLINES_ROUTE:
            self._disciplines_save(body, origin)
            return
        if parsed.path == DISCIPLINE_RENAME_ROUTE:
            self._discipline_rename(body, origin)
            return
        if parsed.path == WELCOME_ROUTE:
            self._welcome_save(body, origin)
            return
        if parsed.path == WELCOME_TEST_ROUTE:
            self._welcome_test(body, origin)
            return
        if parsed.path == INTAKE_ROUTE:
            self._intake(origin)
            return
        if parsed.path == CONTACTS_SYNC_ROUTE:
            self._contacts_sync(body, origin)
            return
        if parsed.path == CONTACTS_DECIDE_ROUTE:
            self._contacts_decide(body, origin)
            return
        if parsed.path == CALENDAR_SKIP_ROUTE:
            self._calendar_skip(body, origin)
            return
        if parsed.path == SAVE_ROUTE:
            self._save_pending(body, origin)
            return
        if parsed.path == RECLASSIFY_ROUTE:
            self._reclassify(body, origin)
            return
        if parsed.path == CREDENTIALS_ROUTE:
            self._save_credentials(body, origin)
            return
        if parsed.path == TEST_CREDENTIALS_ROUTE:
            self._test_credentials(body, origin)
            return
        if parsed.path == ACCOUNTS_ROUTE:
            self._add_account(body, origin)
            return
        if parsed.path == AUTHORISE_ROUTE:
            self._authorise(body, origin)
            return
        if parsed.path == APPLY_ROUTE:
            self._apply_edits(body, origin)
            return
        if parsed.path == DROP_ROUTE:
            self._drop_chat(body, origin)
            return
        if parsed.path == DRAFT_ROUTE:
            self._draft_reply(body, origin)
            return
        if parsed.path == OPENINGS_ROUTE:
            self._openings(body, origin)
            return
        if parsed.path == SENT_HIDE_ROUTE:
            self._hide_sent(body, origin)
            return
        self._link_chat(body, origin)

    def _openings(self, body, origin):
        """The four openings for one message, in one call.

        Same route family as /mail/draft-reply and the same rules: one
        message, redacted inside the prompt builder, nothing written
        anywhere. The page asks for these ahead of a press so the four
        buttons are contextual the moment they are clicked, and caches
        what comes back — this is a route that costs money, and firing it
        again for a message already answered would be paying twice for the
        same four sentences.
        """
        message_id = str(body.get("id") or "").strip()
        if not message_id:
            self._send(400, {"error": "id required"}, origin)
            return
        language = body.get("language")
        if language not in ("en", "nl"):
            language = "en"

        try:
            messages = draft_reply.load_messages()
        except summarise_chat.SummariseError as exc:
            self._send(503, {"error": str(exc)}, origin)
            return

        message = draft_reply.message_for(message_id, messages)
        if not message:
            self._send(404, {"error": "no archived message with that id"},
                       origin)
            return

        try:
            result = draft_reply.openings(message, language)
        except summarise_chat.SummariseError as exc:
            text = str(exc)
            code = 424 if "ANTHROPIC_API_KEY" in text or \
                          "anthropic package" in text else 502
            self._send(code, {"error": text}, origin)
            return

        self._send(200, dict(result, ok=True), origin)

    def _draft_reply(self, body, origin):
        """Draft a reply to one archived message, with the API.

        The second route that sends message content off this machine, after
        /crm/summarise, and the reasoning is the same. POST rather than GET
        because it spends API credit and puts a stranger's words on a wire;
        neither is something a link should be able to do by being followed.

        It writes nothing. Not to a mailbox, not to a draft folder, not to
        disk. What comes back is text for the reply box, with the same
        standing as the four canned scaffolds — and sending it is still
        send_mail.py, still with the whole message and the recipient on
        screen, still refusing anything without confirm: true.

        Redaction happens inside draft_reply.build_prompt, so there is no
        path from here to the API that skips it. One code path with the
        CLI, for the reason the summarise route gives.
        """
        message_id = str(body.get("id") or "").strip()
        if not message_id:
            self._send(400, {"error": "id required"}, origin)
            return
        language = body.get("language")
        if language not in ("en", "nl"):
            language = "en"
        tone = body.get("tone")
        if tone not in draft_reply.TONES:
            tone = "neutral"
        # An unknown intent is no intent, not an error: the page's four
        # openings are the only ones there are, and a typo should produce
        # an ordinary draft rather than a 400 on a button press.
        intent = body.get("intent")
        if intent not in draft_reply.INTENTS:
            intent = None

        try:
            messages = draft_reply.load_messages()
        except summarise_chat.SummariseError as exc:
            self._send(503, {"error": str(exc)}, origin)
            return

        message = draft_reply.message_for(message_id, messages)
        if not message:
            self._send(404, {"error": "no archived message with that id"},
                       origin)
            return

        try:
            result = draft_reply.draft(message, language, tone,
                                       intent=intent)
        except summarise_chat.SummariseError as exc:
            text = str(exc)
            code = 424 if "ANTHROPIC_API_KEY" in text or \
                          "anthropic package" in text else 502
            self._send(code, {"error": text}, origin)
            return

        self._send(200, dict(result, ok=True), origin)

    # --- the write-through store ------------------------------------------
    #
    # Everything the CRM tab holds used to live in this browser's
    # localStorage until someone pressed "Export edits". These two routes
    # are what make that no longer true: /crm/save persists a change as it
    # is made, /crm/pending gives it back to whichever browser asks next.
    #
    # Still proposals against contacts.json, exactly as localStorage was.
    # apply_edits.py is what folds them in, with its diff and its typed
    # confirmation, and neither of these routes touches the contact store.
    # The change is where the work waits, not what happens to it.

    PENDING_KINDS = {"edit", "added", "deleted", "merge", "handled"}

    def _save_pending(self, body, origin):
        """Persist one change, or a batch of them, from the CRM tab.

        A batch because the page debounces: a burst of typing becomes one
        request rather than one per keystroke. Each entry carries the whole
        value for its key, never a delta — a delta that arrives out of
        order silently corrupts, and the payloads here are small enough
        that there is nothing to gain by being clever.
        """
        changes = body.get("changes")
        if changes is None:
            changes = [body]
        if not isinstance(changes, list) or not changes:
            self._send(400, {"error": "changes must be a non-empty list"},
                       origin)
            return
        if len(changes) > 500:
            self._send(400, {"error": "too many changes in one request"},
                       origin)
            return

        for entry in changes:
            if not isinstance(entry, dict):
                self._send(400, {"error": "each change must be an object"},
                           origin)
                return
            kind = str(entry.get("kind") or "")
            key = str(entry.get("key") or "").strip()
            if kind not in self.PENDING_KINDS:
                self._send(400, {"error": f"unknown kind {kind!r}"}, origin)
                return
            if not key:
                self._send(400, {"error": "key is required"}, origin)
                return
            if not entry.get("clear") and "payload" not in entry:
                self._send(400, {"error": "payload is required unless "
                                          "clear is true"}, origin)
                return

        try:
            db = store.open_db()
        except OSError as exc:
            self._send(503, {"error": f"cannot open the store: {exc}"}, origin)
            return
        try:
            saved = 0
            stored = []
            for entry in changes:
                kind = entry["kind"]
                key = str(entry["key"]).strip()
                if kind == "edit" and not entry.get("clear"):
                    # The CRM save split (2026-09-11): an edit to a
                    # contact that exists goes into `contacts` now, not
                    # into `pending`. The page gets the record back and
                    # takes it as its base, so "edited locally" only ever
                    # means in flight. A contact the store does not have
                    # — one added on the page and not yet applied — keeps
                    # its whole record under `added`, so it never lands
                    # here; anything else unknown is refused, not parked.
                    try:
                        contact, changed = store.apply_edit(
                            db, key, entry["payload"])
                    except KeyError:
                        self._send(400, {"error": f"no contact {key} in "
                                                  "the store"}, origin)
                        return
                    except ValueError as exc:
                        self._send(400, {"error": str(exc)}, origin)
                        return
                    stored.append({"id": key, "contact": contact,
                                   "changed": changed})
                    # Anything parked for it from before the split is
                    # superseded by what was just written.
                    store.drop_pending(db, "edit", key)
                elif entry.get("clear"):
                    store.drop_pending(db, kind, key)
                else:
                    store.save_pending(db, kind, key, entry["payload"])
                saved += 1
        except sqlite3.Error as exc:
            self._send(500, {"error": f"write failed: {exc}"}, origin)
            return
        finally:
            db.close()

        if stored:
            schedule_contacts_sync()
        self._send(200, {"ok": True, "saved": saved, "stored": stored}, origin)

    def _contacts_state(self):
        db = store.open_db()
        try:
            state = contacts_sync.status(db)
        finally:
            db.close()
        state["running"] = _CONTACTS_STATE["running"]
        return state

    def _contacts_status(self, origin):
        """GET: what Settings → iPhone contacts draws."""
        try:
            self._send(200, dict(self._contacts_state(), ok=True), origin)
        except (OSError, sqlite3.Error) as exc:
            self._send(503, {"error": f"cannot open the store: {exc}"}, origin)

    def _contacts_sync(self, body, origin):
        """Preview, start, run or switch off the Contacts.app sync.

        {"preview": true}  what a pass would do, writing nothing (~20 s)
        {"start": true}    switch it on and run a pass now
        {"run": true}      run a pass now, if it is on (refresh.py)
        {"enabled": false} switch it off; cards already made stay
        """
        try:
            db = store.open_db()
        except (OSError, sqlite3.Error) as exc:
            self._send(503, {"error": f"cannot open the store: {exc}"}, origin)
            return
        try:
            if body.get("preview"):
                try:
                    summary = contacts_sync.run(db, contacts_app, dry_run=True)
                except contacts_sync.Busy as exc:
                    self._send(409, {"error": str(exc)}, origin)
                    return
                except (contacts_app.ContactsError,
                        contacts_sync.Untrusted) as exc:
                    self._send(502, {"error": str(exc)}, origin)
                    return
                names = {c["id"]: (c.get("display_name") or c.get("company")
                                   or c.get("email") or c["id"])
                         for c in store.all_contacts(db)}
                self._send(200, {"ok": True, "preview": {
                    k: ([names.get(i, i) if isinstance(i, str) else i
                         for i in v] if isinstance(v, list) else v)
                    for k, v in summary.items()}}, origin)
                return
            conf = contacts_sync.settings(db)
            if body.get("enabled") is False:
                conf["enabled"] = False
                contacts_sync.save_settings(db, conf)
                self._send(200, {"ok": True, "enabled": False}, origin)
                return
            if body.get("enabled") is True:     # Undo on Switch off
                conf["enabled"] = True
                contacts_sync.save_settings(db, conf)
                self._send(200, {"ok": True, "enabled": True}, origin)
                return
            if body.get("start"):
                conf["enabled"] = True
                conf.setdefault("since", store.now())
                contacts_sync.save_settings(db, conf)
            elif not body.get("run"):
                self._send(400, {"error": "say preview, start, run or "
                                          "enabled: false"}, origin)
                return
            if not conf.get("enabled"):
                self._send(200, {"ok": True, "enabled": False,
                                 "started": False}, origin)
                return
            started = run_contacts_sync(force=True)
            self._send(200, {"ok": True, "enabled": True,
                             "started": started}, origin)
        finally:
            db.close()

    def _contacts_decide(self, body, origin):
        """Answer one row that waits on a person: this card is them, make
        them their own, put back a card deleted on the phone, or undo."""
        contact_id = str(body.get("contact_id") or "").strip()
        try:
            db = store.open_db()
        except (OSError, sqlite3.Error) as exc:
            self._send(503, {"error": f"cannot open the store: {exc}"}, origin)
            return
        try:
            before = contacts_sync.decide(
                db, contact_id, str(body.get("choice") or ""),
                card_id=str(body.get("card_id") or "").strip() or None,
                prior=body.get("prior"))
        except KeyError:
            self._send(404, {"error": f"no sync row for {contact_id}"}, origin)
            return
        except ValueError as exc:
            self._send(400, {"error": str(exc)}, origin)
            return
        finally:
            db.close()
        if body.get("choice") != "undo":
            schedule_contacts_sync()
        self._send(200, {"ok": True, "prior": before}, origin)

    def _intake(self, origin):
        """Collect the phone form's entries now, rather than at the next
        refresh (asked for 2026-09-23: an entry made at 16:51 waited for the
        20:00 run). The page calls it on load and when the tab comes back.

        Takes no input: it moves Supabase rows into `pending` and nothing
        else, exactly as pull_intake.py does. Not set up is a quiet 200 —
        a machine without the key has not opted in, and the page asks on
        every load.
        """
        _, secret = intake.settings()
        if not secret:
            self._send(200, {"ok": True, "set_up": False, "entries": []},
                       origin)
            return
        # One at a time: two tabs, or a tab and a focus event, would each
        # read the same rows. The ids make that harmless; the lock makes it
        # not happen.
        if not _INTAKE_LOCK.acquire(blocking=False):
            self._send(200, {"ok": True, "set_up": True, "busy": True,
                             "entries": []}, origin)
            return
        try:
            result = intake.pull()
        except Exception as exc:     # network, Supabase, the store
            self._send(502, {"error": f"{type(exc).__name__}: {exc}"}, origin)
            return
        finally:
            _INTAKE_LOCK.release()
        self._send(200, {"ok": True, "set_up": True,
                         "entries": result["entries"],
                         "skipped": len(result["skipped"]),
                         "refused": len(result["refused"]),
                         "projects": len(result.get("projects") or []),
                         "more": result["more"]}, origin)

    def _pending(self, origin):
        """Hand back everything the store is holding.

        The page calls this on load. Without it the write-through would be
        half a fix: the work would survive a cleared cache but no browser
        would ever show it again.
        """
        try:
            db = store.open_db()
        except OSError as exc:
            self._send(503, {"error": f"cannot open the store: {exc}"}, origin)
            return
        try:
            self._send(200, {"ok": True, "pending": store.load_pending(db)},
                       origin)
        finally:
            db.close()

    # --- bucket corrections -----------------------------------------------
    #
    # "This landed in the wrong pile." The rules in mailroom/classify.py
    # are keywords and domain lists, and the only way to fix one used to be
    # to edit that file. A correction is stored instead, and replayed above
    # every rule on the next build.
    #
    # Nothing here touches a mailbox, and a correction is not a proposal
    # against contacts.json — it is a standing fact about sorting, so it
    # lives in its own table and apply_edits.py never clears it.

    def _reclassify(self, body, origin):
        """Record, or undo, one bucket correction."""
        scope = str(body.get("scope") or "sender").strip()
        match = str(body.get("match") or "").strip()
        if scope not in store.CORRECTION_SCOPES:
            self._send(400, {"error": "scope must be one of "
                                      + ", ".join(store.CORRECTION_SCOPES)},
                       origin)
            return
        if not match:
            self._send(400, {"error": "match is required"}, origin)
            return

        clearing = bool(body.get("clear"))
        bucket = str(body.get("bucket") or "").strip()
        known = {b["id"] for b in classify.BUCKETS}
        if not clearing and bucket not in known:
            # Named explicitly: a mistyped bucket id would otherwise be
            # stored happily and simply never match anything again.
            self._send(400, {"error": f"unknown bucket {bucket!r} — expected "
                                      "one of " + ", ".join(sorted(known))},
                       origin)
            return

        try:
            db = store.open_db()
        except OSError as exc:
            self._send(503, {"error": f"cannot open the store: {exc}"}, origin)
            return
        try:
            if clearing:
                removed = store.drop_correction(db, scope, match)
                self._send(200, {"ok": True, "cleared": bool(removed),
                                 "corrections": store.load_corrections(db)},
                           origin)
                return
            store.save_correction(
                db, scope, match, bucket,
                was=str(body.get("was") or "") or None,
                subject=str(body.get("subject") or "")[:200] or None)
            self._send(200, {"ok": True, "scope": scope, "match": match,
                             "bucket": bucket,
                             "corrections": store.load_corrections(db)}, origin)
        except (ValueError, sqlite3.Error) as exc:
            self._send(500, {"error": f"could not store it: {exc}"}, origin)
        finally:
            db.close()

    def _unmarked(self, origin):
        """Which handled messages the mailbox still says are unread.

        Read-only. It names the messages; marking them is the page coming
        back to /mail/mark-read, so the one route that writes stays the
        one route that writes.
        """
        try:
            missed = unmarked_handled()
        except mark_read.MarkError as exc:
            self._send(503, {"error": str(exc)}, origin)
            return
        self._send(200, {"ok": True, "unmarked": missed}, origin)

    def _calendar(self, body, origin):
        """Propose a calendar item for one event mail, or build the file.

        Two shapes on purpose. Without `fields` it answers with what the
        rules read out of the message, for the page to show. With `fields`
        it builds the .ics from those — so what is saved is what a person
        looked at and corrected, not what a regular expression believed.
        """
        message_id = str(body.get("id") or "").strip()
        if not message_id:
            self._send(400, {"error": "id required"}, origin)
            return
        try:
            by_id, _messages, _fetched = archive_headers()
        except mark_read.MarkError as exc:
            self._send(503, {"error": str(exc)}, origin)
            return
        message = by_id.get(message_id)
        if not message:
            self._send(404, {"error": "no archived message with that id"},
                       origin)
            return

        # The rules answer instantly and are the fallback; the model is
        # asked only when the page asks for it, which it does in the
        # background once the dialog is already open and readable. This is
        # the third thing that sends message content off this machine and
        # it is per-press, per-message, redacted inside build_prompt.
        if body.get("model") is True:
            config.load_dotenv()
            proposed = calendar_event.extract_with_model(message)
        else:
            proposed = calendar_event.extract(message)
        given = body.get("fields")
        if isinstance(given, dict):
            fields = dict(proposed)
            for key in ("title", "date", "start", "end", "location", "notes"):
                if isinstance(given.get(key), str):
                    fields[key] = given[key]
        else:
            fields = proposed

        ics = None
        if fields.get("date"):
            try:
                ics = calendar_event.build_ics(fields)
            except ValueError as exc:
                if isinstance(given, dict):
                    self._send(400, {"error": str(exc)}, origin)
                    return
                ics = None          # a bad guess is shown, not an error

        name = re.sub(r"[^A-Za-z0-9]+", "-",
                      fields.get("title") or "event").strip("-").lower()
        self._send(200, {"ok": True, "fields": fields, "ics": ics,
                         "filename": (name or "event")[:60] + ".ics"}, origin)

    def _calendar_state(self, origin):
        """The calendars you could file in, and what is already filed.

        Asked of Calendar rather than remembered, so a calendar you
        deleted stops being offered. If Calendar will not answer — no
        permission granted yet — the list comes back empty with the reason
        beside it, rather than the tab failing.
        """
        try:
            names = calendar_app.calendars()
            error = None
        except calendar_app.CalendarError as exc:
            names, error = [], str(exc)
        try:
            db = store.open_db()
        except (OSError, sqlite3.Error):
            skips = []
        else:
            try:
                skips = store.load_calendar_skips(db)
            finally:
                db.close()
        self._send(200, {"ok": True, "calendars": names,
                         "added": calendar_added(), "skips": skips,
                         "error": error}, origin)

    def _calendar_skip(self, body, origin):
        """The reader saying this is not something to put in a calendar.

        Not a bucket correction: the mail may well belong in Events, it
        just has nothing to put in a calendar. Moving it would be a
        different and wronger answer, so this gets its own table.
        """
        scope = str(body.get("scope") or "").strip()
        match = str(body.get("match") or "").strip()
        if scope not in store.SKIP_SCOPES:
            self._send(400, {"error": "scope must be message, sender or "
                                      "domain"}, origin)
            return
        if not match:
            self._send(400, {"error": "match required"}, origin)
            return
        try:
            db = store.open_db()
        except (OSError, sqlite3.Error) as exc:
            self._send(503, {"error": f"cannot open the store: {exc}"}, origin)
            return
        try:
            if body.get("clear") is True:
                store.drop_calendar_skip(db, scope, match)
            else:
                store.add_calendar_skip(
                    db, scope, match,
                    subject=str(body.get("subject") or "")[:200])
            self._send(200, {"ok": True,
                             "skips": store.load_calendar_skips(db)}, origin)
        except ValueError as exc:
            self._send(400, {"error": str(exc)}, origin)
        finally:
            db.close()

    def _calendar_add(self, body, origin):
        """Create one event, from fields a person has just looked at."""
        message_id = str(body.get("id") or "").strip()
        fields = body.get("fields")
        name = str(body.get("calendar") or "").strip()
        if not message_id or not isinstance(fields, dict):
            self._send(400, {"error": "id and fields are both required"},
                       origin)
            return
        try:
            by_id, _messages, _fetched = archive_headers()
        except mark_read.MarkError as exc:
            self._send(503, {"error": str(exc)}, origin)
            return
        if message_id not in by_id:
            self._send(404, {"error": "no archived message with that id"},
                       origin)
            return

        try:
            uid = calendar_app.add_event(fields, name)
        except calendar_app.CalendarError as exc:
            message = str(exc)
            if "is not a date" in message or "not a time" in message:
                code = 400
            elif "Automation" in message:
                code = 403
            else:
                code = 500
            self._send(code, {"error": message}, origin)
            return

        at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        entry = {"message_id": message_id, "uid": uid, "calendar": name,
                 "title": str(fields.get("title") or "")[:200],
                 "date": str(fields.get("date") or ""),
                 "start": str(fields.get("start") or ""),
                 "source": str(body.get("source") or ""), "at": at}
        journal_calendar(entry)
        self._send(200, dict(entry, ok=True), origin)

    # --- reminders ---------------------------------------------------------
    #
    # A reminder hides one message until a morning. That is the whole of
    # it: no mailbox write, no move, and nothing that reorders the digest —
    # the digest is sorted by each message's own date, so a message that
    # stops being hidden reappears exactly where it was.

    def _remind(self, body, origin):
        """Put one message off until the morning of a day."""
        message_id = str(body.get("id") or "").strip()
        if not message_id:
            self._send(400, {"error": "id required"}, origin)
            return
        try:
            db = store.open_db()
        except (OSError, sqlite3.Error) as exc:
            self._send(503, {"error": f"cannot open the store: {exc}"}, origin)
            return
        try:
            if body.get("clear") is True:
                store.drop_reminder(db, message_id)
            else:
                store.save_reminder(
                    db, message_id, str(body.get("date") or ""),
                    subject=str(body.get("subject") or "")[:200],
                    sender=str(body.get("sender") or "")[:200])
            self._send(200, {"ok": True,
                             "reminders": store.load_reminders(db)}, origin)
        except ValueError:
            # strptime's own message names a format string, which is not
            # something to put in front of a reader.
            self._send(400, {"error": "date must be YYYY-MM-DD"}, origin)
        finally:
            db.close()

    def _reminders(self, origin):
        """What is put off, and until when.

        The server's clock goes with it. The page decides what is still
        hidden, and it should decide that against the same clock the dates
        were written by rather than against a laptop that is an hour out.
        """
        try:
            db = store.open_db()
        except (OSError, sqlite3.Error) as exc:
            self._send(503, {"error": f"cannot open the store: {exc}"}, origin)
            return
        try:
            self._send(200, {"ok": True,
                             "reminders": store.load_reminders(db),
                             "now": datetime.now().isoformat(
                                 timespec="seconds")}, origin)
        finally:
            db.close()

    # --- pipeline ----------------------------------------------------------
    #
    # An opportunity is a stored fact you typed: who, what, and the next
    # step. Writing one is real the moment it is written — there is no
    # apply step, for the same reason a reminder has none. A lost one is
    # closed, with the outcome on it; a wrong one is deleted, through the
    # one route below that asks for `confirm: true` and writes the whole
    # row to history before it goes.

    def _pipeline_save(self, body, origin):
        """Create or change one opportunity."""
        try:
            db = store.open_db()
        except (OSError, sqlite3.Error) as exc:
            self._send(503, {"error": f"cannot open the store: {exc}"}, origin)
            return
        try:
            fields = {k: body.get(k) for k in ("id",) + store.OPPORTUNITY_FIELDS
                      if k in body}
            for key in ("title", "next_step", "notes"):
                if isinstance(fields.get(key), str):
                    fields[key] = fields[key][:2000]
            row = store.save_opportunity(db, fields)
            self._send(200, {"ok": True, "opportunity": row,
                             "opportunities": store.load_opportunities(db)},
                       origin)
        except KeyError:
            self._send(404, {"error": "no such opportunity"}, origin)
        except ValueError as exc:
            # strptime's message names a format string; say it plainly.
            msg = str(exc)
            if "does not match format" in msg:
                msg = "due must be YYYY-MM-DD"
            self._send(400, {"error": msg}, origin)
        finally:
            db.close()

    def _pipeline_order(self, body, origin):
        """One column, in the order the reader put it."""
        ids = body.get("ids")
        if not isinstance(ids, list):
            self._send(400, {"error": "ids must be a list"}, origin)
            return
        try:
            db = store.open_db()
        except (OSError, sqlite3.Error) as exc:
            self._send(503, {"error": f"cannot open the store: {exc}"}, origin)
            return
        try:
            rows = store.order_opportunities(
                db, str(body.get("stage") or ""), [str(i) for i in ids])
            self._send(200, {"ok": True, "opportunities": rows}, origin)
        except KeyError:
            self._send(404, {"error": "no such opportunity"}, origin)
        except ValueError as exc:
            self._send(400, {"error": str(exc)}, origin)
        finally:
            db.close()

    def _pipeline_attach(self, body, origin):
        """Keep one file on an opportunity: {"id", "name", "data_base64"}."""
        encoded = body.get("data_base64")
        if not isinstance(encoded, str) or not encoded:
            self._send(400, {"error": "data_base64 is required"}, origin)
            return
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            self._send(400, {"error": "data_base64 is not valid base64"},
                       origin)
            return
        try:
            db = store.open_db()
        except (OSError, sqlite3.Error) as exc:
            self._send(503, {"error": f"cannot open the store: {exc}"}, origin)
            return
        try:
            row = store.add_attachment(db, str(body.get("id") or ""),
                                       str(body.get("name") or ""), data)
            self._send(200, {"ok": True, "attachment": row,
                             "opportunities": store.load_opportunities(db)},
                       origin)
        except KeyError:
            self._send(404, {"error": "no such opportunity"}, origin)
        except ValueError as exc:
            self._send(400, {"error": str(exc)}, origin)
        except OSError as exc:
            self._send(500, {"error": f"could not write the file: {exc}"},
                       origin)
        finally:
            db.close()

    def _pipeline_detach(self, body, origin):
        """Take one file off: {"id": attachment id}."""
        try:
            db = store.open_db()
        except (OSError, sqlite3.Error) as exc:
            self._send(503, {"error": f"cannot open the store: {exc}"}, origin)
            return
        try:
            row = store.remove_attachment(db, str(body.get("id") or ""))
            self._send(200, {"ok": True, "removed": row,
                             "opportunities": store.load_opportunities(db)},
                       origin)
        except KeyError:
            self._send(404, {"error": "no such attachment"}, origin)
        finally:
            db.close()

    def _pipeline_delete(self, body, origin):
        """Remove one opportunity: {"id": ..., "confirm": true}. Refused
        without the confirm, so the page's dialog is the only way in;
        the store puts the row in history before it deletes it."""
        if body.get("confirm") is not True:
            self._send(400, {"error": "deleting needs confirm: true"}, origin)
            return
        try:
            db = store.open_db()
        except (OSError, sqlite3.Error) as exc:
            self._send(503, {"error": f"cannot open the store: {exc}"}, origin)
            return
        try:
            row = store.delete_opportunity(db, str(body.get("id") or ""))
            self._send(200, {"ok": True, "deleted": row,
                             "opportunities": store.load_opportunities(db)},
                       origin)
        except KeyError:
            self._send(404, {"error": "no such opportunity"}, origin)
        finally:
            db.close()

    def _pipeline_restore(self, body, origin):
        """Put a deleted opportunity back: {"id": ...}. Undo on the toast.
        No confirm — restoring is the safe direction — and the store
        refuses one that is on the board already."""
        try:
            db = store.open_db()
        except (OSError, sqlite3.Error) as exc:
            self._send(503, {"error": f"cannot open the store: {exc}"}, origin)
            return
        try:
            row = store.restore_opportunity(db, str(body.get("id") or ""))
            self._send(200, {"ok": True, "restored": row,
                             "opportunities": store.load_opportunities(db)},
                       origin)
        except KeyError:
            self._send(404, {"error": "nothing deleted under that id"}, origin)
        except ValueError as exc:
            self._send(400, {"error": str(exc)}, origin)
        finally:
            db.close()

    def _pipeline_archive(self, body, origin, back=False):
        """Put one opportunity away, or bring it back: {"id": ...}. No
        confirm either way — nothing is removed, and the contact card
        lists what is archived with the way back beside it."""
        try:
            db = store.open_db()
        except (OSError, sqlite3.Error) as exc:
            self._send(503, {"error": f"cannot open the store: {exc}"}, origin)
            return
        try:
            oid = str(body.get("id") or "")
            row = (store.unarchive_opportunity(db, oid) if back
                   else store.archive_opportunity(db, oid))
            self._send(200, {"ok": True, "opportunity": row,
                             "opportunities": store.load_opportunities(db)},
                       origin)
        except KeyError:
            self._send(404, {"error": "no such opportunity"}, origin)
        except ValueError as exc:
            self._send(400, {"error": str(exc)}, origin)
        finally:
            db.close()

    def _pipeline_file(self, query, origin):
        """The bytes of one attachment, by its id.

        The type comes from the store's closed list, never from the file
        or the name the reader gave it, and `nosniff` holds the browser
        to it — this is a file a stranger may have sent, served from the
        endpoint's own origin. PDFs and images open in the tab; anything
        else is a download.
        """
        aid = (query.get("id") or [""])[0]
        try:
            db = store.open_db()
        except (OSError, sqlite3.Error) as exc:
            self._send(503, {"error": f"cannot open the store: {exc}"}, origin)
            return
        try:
            row = store.get_attachment(db, aid)
        finally:
            db.close()
        if not row:
            self._send(404, {"error": "no such attachment"}, origin)
            return
        try:
            with open(store.attachment_path(row), "rb") as handle:
                data = handle.read()
        except OSError:
            self._send(404, {"error": "the file is missing from disk"}, origin)
            return
        kind = row["kind"]
        ctype = store.ATTACH_KINDS.get(kind, "application/octet-stream")
        inline = kind in ("pdf", "png", "jpg", "jpeg", "gif")
        # RFC 5987 for the name, since it may carry anything printable.
        from urllib.parse import quote
        disposition = ("inline" if inline else "attachment") \
            + "; filename*=UTF-8''" + quote(row["name"])
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Disposition", disposition)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _disciplines(self, origin):
        try:
            db = store.open_db()
        except (OSError, sqlite3.Error) as exc:
            self._send(503, {"error": f"cannot open the store: {exc}"}, origin)
            return
        try:
            self._send(200, {"ok": True,
                             "disciplines": store.load_disciplines(db)}, origin)
        finally:
            db.close()

    def _disciplines_save(self, body, origin):
        """Replace the discipline list: {"disciplines": [{name, color}]}."""
        items = body.get("disciplines")
        if not isinstance(items, list):
            self._send(400, {"error": "disciplines must be a list"}, origin)
            return
        try:
            db = store.open_db()
        except (OSError, sqlite3.Error) as exc:
            self._send(503, {"error": f"cannot open the store: {exc}"}, origin)
            return
        try:
            clean = store.save_disciplines(db, items)
            self._send(200, {"ok": True, "disciplines": clean}, origin)
        except ValueError as exc:
            self._send(400, {"error": str(exc)}, origin)
        finally:
            db.close()

    def _welcome_state(self, db):
        """What Settings → Welcome mail draws: the template, who can send
        it, and the last welcomes with what became of them."""
        try:
            roster = config.load_roster()
        except Exception:                           # noqa: BLE001
            roster = []
        accounts = [{"key": a["key"], "address": a.get("address"),
                     "route": a.get("route"),
                     "can_send": (mark_read.has_write_token(a["key"])
                                  if a.get("route") == "gmail" else True)}
                    for a in roster]
        return {"ok": True, "settings": welcome.load(db),
                "accounts": accounts, "recent": welcome.recent(db),
                "cloud": welcome.cloud_state(db),
                "sent_today": welcome.sent_today(db),
                "daily_cap": welcome.DAILY_CAP}

    def _welcome(self, origin):
        try:
            db = store.open_db()
        except (OSError, sqlite3.Error) as exc:
            self._send(503, {"error": f"cannot open the store: {exc}"}, origin)
            return
        try:
            self._send(200, self._welcome_state(db), origin)
        finally:
            db.close()

    def _welcome_save(self, body, origin):
        """Replace the template: {"settings": {...}}. Sends nothing."""
        try:
            db = store.open_db()
        except (OSError, sqlite3.Error) as exc:
            self._send(503, {"error": f"cannot open the store: {exc}"}, origin)
            return
        try:
            welcome.save(db, body.get("settings"))
            self._send(200, self._welcome_state(db), origin)
        except welcome.WelcomeError as exc:
            self._send(400, {"error": str(exc)}, origin)
        finally:
            db.close()

    def _welcome_test(self, body, origin):
        """Send the template to the sending mailbox's own address.

        The recipient is not in the body and cannot be: it is the
        account's own address. confirm:true, like every send."""
        if body.get("confirm") is not True:
            self._send(400, {"error": "refusing to send without confirm:true"},
                       origin)
            return
        try:
            db = store.open_db()
        except (OSError, sqlite3.Error) as exc:
            self._send(503, {"error": f"cannot open the store: {exc}"}, origin)
            return
        try:
            to = welcome.send_test(db, body.get("settings") or {})
            self._send(200, {"ok": True, "to": to}, origin)
        except welcome.WelcomeError as exc:
            self._send(400, {"error": str(exc)}, origin)
        except Exception as exc:                    # noqa: BLE001
            self._send(502, {"error": str(exc)}, origin)
        finally:
            db.close()

    def _discipline_rename(self, body, origin):
        """Rename one: {"old", "new"}. Answers with the list and the whole
        pipeline, since cards changed."""
        try:
            db = store.open_db()
        except (OSError, sqlite3.Error) as exc:
            self._send(503, {"error": f"cannot open the store: {exc}"}, origin)
            return
        try:
            got = store.rename_discipline(db, body.get("old"), body.get("new"))
            self._send(200, {"ok": True, "disciplines": got["disciplines"],
                             "renamed": got["opportunities"],
                             "opportunities": store.load_opportunities(db)},
                       origin)
        except ValueError as exc:
            self._send(400, {"error": str(exc)}, origin)
        finally:
            db.close()

    def _pipeline(self, origin):
        """Every opportunity, for the board."""
        try:
            db = store.open_db()
        except (OSError, sqlite3.Error) as exc:
            self._send(503, {"error": f"cannot open the store: {exc}"}, origin)
            return
        try:
            self._send(200, {"ok": True,
                             "opportunities": store.load_opportunities(db),
                             "stages": list(store.PIPELINE_STAGES),
                             "outcomes": list(store.OUTCOMES)}, origin)
        finally:
            db.close()

    def _sent(self, origin):
        """What has left in the last week, for the Sent list in Settings.

        Reads the journal and nothing else. No mailbox is touched and no
        message body is involved: the journal has never held one, which is
        why this list can exist without being a second copy of your mail.
        """
        self._send(200, {"ok": True, "sent": sent_last_week(),
                         "days": SENT_WINDOW_DAYS}, origin)

    def _hide_sent(self, body, origin):
        """The x on a Sent line, and the Undo that puts it back."""
        queued_id = str(body.get("id") or "").strip()
        if not queued_id:
            self._send(400, {"error": "id required"}, origin)
            return
        hidden = body.get("hidden")
        if not isinstance(hidden, bool):
            self._send(400, {"error": "hidden must be true or false"}, origin)
            return
        try:
            found = hide_sent(queued_id, hidden)
        except send_mail.SendError as exc:
            self._send(500, {"error": str(exc)}, origin)
            return
        if not found:
            self._send(404, {"error": "no send with that id"}, origin)
            return
        self._send(200, {"ok": True, "id": queued_id, "hidden": hidden},
                   origin)

    def _corrections(self, origin):
        """Every standing correction, for the page to show and to apply."""
        try:
            db = store.open_db()
        except OSError as exc:
            self._send(503, {"error": f"cannot open the store: {exc}"}, origin)
            return
        try:
            self._send(200, {"ok": True,
                             "corrections": store.load_corrections(db)}, origin)
        finally:
            db.close()

    # --- credentials -------------------------------------------------------
    #
    # A form over .env, and nothing more. The file stays the only place a
    # password is written and stays gitignored and 0600; this saves the
    # typing and the "which variable name was it again".
    #
    # The one rule that makes this safe to have at all: **a secret is never
    # sent back to the page.** GET reports set / not set and a length. A
    # route that could read a password back is a route that can leak one,
    # and this one cannot.

    def _credentials(self, origin):
        try:
            accounts = config.load_roster()
        except config.ConfigError as exc:
            self._send(503, {"error": str(exc)}, origin)
            return

        out = []
        for account in accounts:
            entry = {"key": account["key"], "address": account.get("address"),
                     "label": account.get("label") or account["key"],
                     "route": account.get("route"),
                     "fields": credential_fields(account)}
            if account.get("route") == "gmail":
                # Gmail carries no password. What it has is two OAuth
                # tokens, and "which one is missing" is the same question
                # this tab exists to answer.
                entry["tokens"] = {
                    "read": os.path.exists(config.token_path(account["key"])),
                    "write": mark_read.token_state(account["key"]),
                }
            out.append(entry)

        self._send(200, {
            "ok": True,
            "accounts": out,
            "shared": [with_status(field) for field in SHARED_FIELDS],
            "env_file": envfile.ENV_FILE,
        }, origin)

    def _apply_edits(self, body, origin):
        """Fold the pending set into contacts.json, from the CRM tab.

        Runs apply_edits.py — the same script, with its diff, its backup
        and its refusal to remove anything without an explicit yes. Nothing
        about the gate is weakened by moving the button: this route cannot
        write a contact by itself, it can only ask that script to, and the
        script still takes a timestamped backup before it does.

        Two calls. `preview` returns the diff as data so the page can show
        it, which is what --json exists for; a page that scraped the
        terminal format would break the first time someone reworded a
        line. Then `confirm: true` applies it.

        Removals need `confirm` to be the literal string "delete", the same
        word the terminal asks for. A page that turned an irreversible
        removal into one ordinary click would be the one real loss in
        moving this off the command line, so it does not.
        """
        preview = bool(body.get("preview"))
        confirm = body.get("confirm")

        cmd = [sys.executable, os.path.join(ROOT, "apply_edits.py"), "--json"]
        if preview:
            cmd.append("--dry-run")
        else:
            cmd.append("--yes")

        if not preview:
            plan = self._apply_plan()
            if plan is None:
                self._send(500, {"error": "could not read the pending set"},
                           origin)
                return
            if plan.get("needs_confirmation") and confirm != "delete":
                self._send(400, {
                    "error": "this removes records — confirm must be the "
                             "word 'delete'",
                    "needs_confirmation": True,
                    "counts": plan.get("counts"),
                }, origin)
                return
            if confirm is not True and confirm != "delete":
                self._send(400, {"error": "refusing to apply without "
                                          "confirm"}, origin)
                return

        result = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                                timeout=300)
        try:
            payload = json.loads((result.stdout or "").strip() or "{}")
        except ValueError:
            self._send(500, {
                "error": "apply_edits.py did not answer with JSON",
                "output": (result.stdout or "").strip()[-800:],
                "stderr": (result.stderr or "").strip()[-800:],
            }, origin)
            return

        if result.returncode != 0:
            self._send(409 if payload.get("needs_confirmation") else 500,
                       dict(payload, ok=False,
                            error=payload.get("error")
                            or (result.stderr or "").strip()[-400:]
                            or "apply_edits.py failed"), origin)
            return

        # The page is generated from contacts.json, so leaving it stale
        # would show the reader the contacts they just changed, unchanged.
        if not preview and not payload.get("empty"):
            build = subprocess.run(
                [sys.executable, os.path.join(ROOT, "build_app.py")],
                cwd=ROOT, capture_output=True, text=True, timeout=600)
            payload["rebuilt"] = build.returncode == 0
            schedule_contacts_sync()
            if build.returncode != 0:
                payload["rebuild_error"] = (build.stderr or "").strip()[-400:]

        self._send(200, payload, origin)

    def _apply_plan(self):
        """The diff, read the same way the page reads it."""
        result = subprocess.run(
            [sys.executable, os.path.join(ROOT, "apply_edits.py"),
             "--json", "--dry-run"],
            cwd=ROOT, capture_output=True, text=True, timeout=300)
        if result.returncode != 0:
            return None
        try:
            return json.loads((result.stdout or "").strip() or "{}")
        except ValueError:
            return None

    def _authorise(self, body, origin):
        """Run Google's consent flow for one mailbox, from the page.

        The same InstalledAppFlow the command-line scripts use, started by
        a button instead of by typing. It opens a browser window on this
        machine — which is the machine serve.py runs on, and the only one
        it can reach — and blocks until consent comes back or the timeout
        runs out.

        Why a route that mints a credential is not a hole: the credential
        is minted by *Google*, after a human signs in and approves it on
        Google's own screen. Reaching this route only opens that screen.
        A caller who could hit it and could not complete the consent gets
        a timeout and no token. The endpoint is loopback-only besides.

        `kind` is read or write, and they are separate on purpose. Read is
        gmail.readonly and goes to token_<key>.json. Write is
        gmail.modify + gmail.send and goes to token_write_<key>.json,
        which is the file mark_read.py and send_mail.py read and the only
        one that can change a mailbox. Deleting it takes the capability
        away again, exactly as authorise_write.py --revoke does.
        """
        key = str(body.get("account") or "").strip()
        kind = str(body.get("kind") or "read").strip()
        if kind not in ("read", "write"):
            self._send(400, {"error": "kind must be read or write"}, origin)
            return

        try:
            accounts = config.load_roster()
        except config.ConfigError as exc:
            self._send(503, {"error": str(exc)}, origin)
            return
        account = next((a for a in accounts if a["key"] == key), None)
        if not account:
            self._send(404, {"error": f"no account {key!r} in the roster"},
                       origin)
            return
        if account.get("route") != "gmail":
            self._send(400, {"error": f"{key} is an IMAP mailbox — it has no "
                                      "consent screen. Fill in its server, "
                                      "username and password instead."},
                       origin)
            return
        if not os.path.exists(mark_read.CREDENTIALS_FILE):
            self._send(424, {"error": "credentials.json not found — the "
                                      "OAuth client for this project is "
                                      "missing."}, origin)
            return

        if not _AUTH_LOCK.acquire(blocking=False):
            self._send(409, {"error": "another mailbox is being authorised "
                                      "right now. Finish or close that "
                                      "browser window first."}, origin)
            return
        try:
            scopes = (mark_read.WRITE_SCOPES if kind == "write"
                      else gmail_route.SCOPES)
            path = (mark_read.write_token_path(key) if kind == "write"
                    else config.token_path(key))
            flow = InstalledAppFlow.from_client_secrets_file(
                mark_read.CREDENTIALS_FILE, scopes)
            creds = flow.run_local_server(
                port=0, timeout_seconds=AUTH_TIMEOUT,
                authorization_prompt_message="",
                success_message=(
                    f"Authorised {account['address']} for "
                    f"{'sending and marking read' if kind == 'write' else 'reading'}"
                    ". You can close this window and go back to the Mailroom."
                ))
        except Exception as exc:
            # A timeout arrives as a plain socket timeout from the local
            # callback server, which says nothing useful on its own.
            timed_out = isinstance(exc, socket.timeout) or "timed out" in str(exc)
            self._send(504 if timed_out else 500, {
                "error": ("the browser window was not completed in time. "
                          "Press the button again when you are ready.")
                if timed_out else
                f"the consent flow failed: {type(exc).__name__}: {exc}",
            }, origin)
            return
        finally:
            _AUTH_LOCK.release()

        mark_read.write_token(path, creds)

        # Said back, not assumed: a consent screen can return fewer scopes
        # than were asked for, and a write token that is missing gmail.send
        # fails later at the moment someone presses send on a real reply.
        granted = set(creds.scopes or [])
        short = sorted(set(scopes) - granted)
        self._send(200, {
            "ok": not short,
            "account": key,
            "address": account["address"],
            "kind": kind,
            "granted": sorted(granted),
            "detail": (
                f"{account['address']} authorised for "
                + ("sending and marking read." if kind == "write"
                   else "reading.")
            ) if not short else (
                "Google granted less than was asked for ("
                + ", ".join(sc.rsplit("/", 1)[-1] for sc in short)
                + " missing). Try again and leave every box ticked."
            ),
        }, origin)

    def _add_account(self, body, origin):
        """Add a mailbox to accounts.yaml.

        Deliberately two steps, not one: this writes the roster entry, and
        the credential boxes it creates are filled in and saved separately
        through /settings/credentials. A single route that took an address
        and a password together would be a route that writes a credential
        into the roster path by accident, and that is the one thing
        accounts.yaml must never hold.
        """
        try:
            stored = roster.add_account({
                "key": body.get("key"),
                "address": body.get("address"),
                "route": body.get("route"),
                "label": body.get("label"),
                "host": body.get("host"),
                "port": body.get("port"),
            })
        except roster.RosterError as exc:
            self._send(400, {"error": str(exc)}, origin)
            return
        except config.ConfigError as exc:
            self._send(503, {"error": f"the roster could not be read: {exc}"},
                       origin)
            return
        except OSError as exc:
            self._send(500, {"error": f"could not write the roster: {exc}"},
                       origin)
            return

        # What has to happen next, said here rather than left to be
        # discovered. A Gmail account needs consent in a browser, which no
        # endpoint can do for you.
        if stored["route"] == "gmail":
            next_step = ("Authorise it in a browser:\n"
                         f"  ./venv/bin/python fetch_mail.py --only "
                         f"{stored['key']}")
        else:
            next_step = ("Fill in the server, username and password below, "
                         "press Save, then Test connection.")

        self._send(200, {"ok": True, "account": stored,
                         "next_step": next_step}, origin)

    def _save_credentials(self, body, origin):
        """Write what was typed into .env, and nothing else into it."""
        values = body.get("values")
        if not isinstance(values, dict) or not values:
            self._send(400, {"error": "values must be a non-empty object"},
                       origin)
            return

        allowed = allowed_env_keys()
        changes = {}
        for key, value in values.items():
            key = str(key)
            if key not in allowed:
                # An allowlist built from the roster, not a pattern match:
                # this route exists to fill in known account settings, and
                # it must not become a way to set arbitrary environment
                # variables for everything else that reads .env.
                self._send(400, {"error": f"{key} is not a credential this "
                                          "page manages"}, origin)
                return
            # An untouched password box posts nothing at all rather than an
            # empty string, so "leave it alone" and "clear it" stay
            # distinguishable. Clearing is an explicit null.
            changes[key] = None if value is None else str(value)

        try:
            touched = envfile.update(changes)
        except envfile.EnvError as exc:
            self._send(400, {"error": str(exc)}, origin)
            return
        except OSError as exc:
            self._send(500, {"error": f"could not write .env: {exc}"}, origin)
            return

        # Kept in step with the file. This process does not load .env at
        # startup at all, and config.load_dotenv uses setdefault, so nothing
        # else would put a just-typed value where config.imap_credentials
        # can see it.
        for key, value in changes.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

        self._send(200, {"ok": True, "saved": sorted(touched)}, origin)

    def _test_credentials(self, body, origin):
        """Try the credentials that are stored, and say what happened.

        A login and a logout. Nothing is fetched, nothing is marked and no
        mailbox is opened — the question is only whether the server accepts
        the details, which is the question you have when you have just
        typed them.
        """
        key = str(body.get("account") or "").strip()
        try:
            accounts = config.load_roster()
        except config.ConfigError as exc:
            self._send(503, {"error": str(exc)}, origin)
            return
        account = next((a for a in accounts if a["key"] == key), None)
        if not account:
            self._send(404, {"error": f"no account {key!r} in the roster"},
                       origin)
            return

        if account.get("route") == "gmail":
            self._send(200, gmail_credential_state(key), origin)
            return

        # What is being tested is .env, not this process's environment.
        #
        # config.imap_credentials() reads os.environ, and serve.py does not
        # load .env at startup — only the send and mark-read paths do, for
        # themselves. So this reported "missing credentials" for an account
        # whose settings were sitting in the file all along, and which the
        # fetcher was using successfully four times a day.
        #
        # The file wins rather than merely filling gaps: the next fetch runs
        # in a fresh process and reads .env from disk, so the file is what
        # "does it work" actually means. config.load_dotenv() uses setdefault
        # and would have kept whatever stale value this long-lived process
        # happened to be holding.
        stored = envfile.read()
        for name in allowed_env_keys():
            if name in stored:
                os.environ[name] = stored[name]

        # What is typed and not saved yet (asked for 2026-10-14: Test only
        # ever tried the saved details, so a new password had to be saved
        # before it could be tried, and a wrong one was saved on the way).
        # The same rules as Save — this account's own keys only, an empty
        # secret box meaning "leave it" — but the values go into a mapping
        # for this one login and nowhere else. os.environ is what the send
        # path reads, so an untested password must never land there.
        typed = body.get("values") or {}
        if not isinstance(typed, dict):
            self._send(400, {"error": "values must be an object"}, origin)
            return
        own = {field["name"] for field in credential_fields(account)}
        unsaved = {}
        for name, value in typed.items():
            name = str(name)
            if name not in own:
                self._send(400, {"error": f"{name} is not a setting of "
                                          f"{key}"}, origin)
                return
            if value is None or str(value) == "":
                continue
            if str(value) != stored.get(name):
                unsaved[name] = str(value)
        env = dict(os.environ, **unsaved)

        # A failed login is a 200 with ok:false, not an HTTP error: the
        # request succeeded and the answer is "these details are wrong",
        # which is information, not a fault in the route.
        unsaved_names = sorted(unsaved)
        try:
            creds = config.imap_credentials(account, env)
        except config.ConfigError as exc:
            self._send(200, {"ok": False, "detail": str(exc)}, origin)
            return
        try:
            conn = imap_route.connect(creds)
        except imap_route.ImapError as exc:
            self._send(200, {"ok": False, "detail": str(exc),
                             "unsaved": unsaved_names}, origin)
            return
        try:
            conn.logout()
        except (OSError, imap_route.imaplib.IMAP4.error):
            pass
        self._send(200, {"ok": True,
                         "detail": "Logged in to " + creds["host"] + " as "
                                   + creds["user"] + ".",
                         "unsaved": unsaved_names}, origin)

    def _send_reply(self, body, origin):
        """Send one reply to one message. Nothing bulk, nothing scheduled."""
        message_id = str(body.get("message_id") or "").strip()
        text = body.get("body")
        if not message_id or not isinstance(text, str) or not text.strip():
            self._send(400, {"error": "message_id and a non-empty body are "
                                      "both required"}, origin)
            return
        if body.get("confirm") is not True:
            self._send(400, {"error": "refusing to send without confirm:true"},
                       origin)
            return

        try:
            original, account = find_original(message_id)
        except send_mail.SendError as exc:
            self._send(404, {"error": str(exc)}, origin)
            return

        # Narrowing the original's own Cc, never adding to it. Checked here
        # rather than trusted from the page, because "who receives this" is
        # the one thing about a send that no caller gets to decide.
        wanted_cc = body.get("cc") or []
        if not isinstance(wanted_cc, list):
            self._send(400, {"error": "cc must be a list of addresses"},
                       origin)
            return
        try:
            cc = send_mail.reply_cc(original, wanted_cc)
        except send_mail.SendError as exc:
            self._send(400, {"error": str(exc)}, origin)
            return

        # Everything that can be known before the delay is checked before
        # it. A missing credential surfacing thirty seconds after you pressed
        # send, once the banner has gone, is the worst moment to learn it.
        try:
            preflight(account)
        except send_mail.SendError as exc:
            message = str(exc)
            code = 424 if ("no write token" in message
                           or "no SMTP server" in message) else 500
            self._send(code, {"error": message}, origin)
            return

        queued = queue_send(original, account, text, cc,
                            body.get("html") is True)
        self._send(200, dict(queued, ok=True), origin)

    def _write_new(self, body, origin):
        """Send one new message to one contact, from a notification.

        Asked for 2026-10-19, the first send that is not a reply. The
        recipient is the contact's primary email read from the store here;
        the page sends the address it showed in its confirmation as `to`,
        and a mismatch refuses the send rather than going somewhere the
        dialog did not say. The account is the reader's pick, from the
        roster. No Cc, no Bcc, nothing bulk.
        """
        contact_id = str(body.get("contact_id") or "").strip()
        key = str(body.get("account") or "").strip()
        subject = " ".join(str(body.get("subject") or "").split())
        text = body.get("body")
        if (not contact_id or not key or not subject
                or not isinstance(text, str) or not text.strip()):
            self._send(400, {"error": "contact_id, account, a subject and a "
                                      "non-empty body are all required"},
                       origin)
            return
        if body.get("confirm") is not True:
            self._send(400, {"error": "refusing to send without confirm:true"},
                       origin)
            return

        try:
            to_address = contact_address(contact_id)
        except send_mail.SendError as exc:
            self._send(404, {"error": str(exc)}, origin)
            return
        shown = str(body.get("to") or "").strip()
        if shown.lower() != to_address.lower():
            self._send(409, {"error": f"the contact's address is now "
                                      f"{to_address}, not {shown or 'blank'} "
                                      f"— nothing was sent"}, origin)
            return

        config.load_dotenv()
        account = {a["key"]: a for a in config.load_roster()}.get(key)
        if not account:
            self._send(400, {"error": f"no account {key!r} in accounts.yaml"},
                       origin)
            return
        try:
            preflight(account)
        except send_mail.SendError as exc:
            message = str(exc)
            code = 424 if ("no write token" in message
                           or "no SMTP server" in message) else 500
            self._send(code, {"error": message}, origin)
            return

        queued = queue_new(to_address, account, subject, text,
                           body.get("html") is True)
        self._send(200, dict(queued, ok=True), origin)

    def _send_now(self, body, origin):
        """Stop waiting out the undo window and send it."""
        queued_id = str(body.get("queued_id") or "").strip()
        if not queued_id:
            self._send(400, {"error": "queued_id required"}, origin)
            return
        if not send_now(queued_id):
            self._send(404, {"error": "nothing is waiting under that id — "
                                      "it has already gone, or was pulled "
                                      "back"}, origin)
            return
        self._send(200, {"ok": True, "queued_id": queued_id}, origin)

    def _cancel_send(self, body, origin):
        """Pull a queued reply back before its timer fires."""
        queued_id = str(body.get("queued_id") or "").strip()
        if not queued_id:
            self._send(400, {"error": "queued_id is required"}, origin)
            return
        if cancel_send(queued_id):
            self._send(200, {"ok": True, "cancelled": queued_id}, origin)
        else:
            self._send(409, {"error": "too late — it has already gone"},
                       origin)

    def _mark_read(self, body, origin):
        """Mark these messages read in every mailbox they were seen in.

        A message deduplicated across two accounts is one row on the page
        and two messages in the world. Marking only the copy the row was
        built from would leave the other unread, and the next fetch would
        bring the row back — so every sighting is marked.
        """
        wanted = body.get("message_ids")
        if not isinstance(wanted, list) or not wanted:
            self._send(400, {"error": "message_ids must be a non-empty list"},
                       origin)
            return

        try:
            marked, per_account, skipped = mark_read_ids(wanted)
        except mark_read.MarkError as exc:
            message = str(exc)
            code = 424 if "no write token" in message else 500
            self._send(code, {"error": message}, origin)
            return

        self._send(200, {"ok": True, "marked": marked,
                         "accounts": per_account, "skipped": skipped}, origin)

    def do_GET(self):
        origin = self.headers.get("Origin")
        parsed = urlparse(self.path)

        if parsed.path in (PAGE_ROUTE, "/mailroom.html"):
            self._serve_page(parse_qs(parsed.query))
            return

        if parsed.path == DEV_VERSION_ROUTE:
            self._dev_version(origin)
            return

        if parsed.path == IMPORT_ROUTE:
            self._import_chats(origin)
            return

        if parsed.path == REFRESH_ROUTE:
            self._refresh(origin)
            return

        if parsed.path == FETCHED_ROUTE:
            self._send(200, {"fetched_at": fetched_at(),
                             "checked_at": checked_at()}, origin)
            return

        if parsed.path == LINK_ROUTE:
            self._send(405, {"error": "POST a JSON body to this route"}, origin)
            return

        if parsed.path == PENDING_ROUTE:
            self._pending(origin)
            return
        if parsed.path == CONTACTS_SYNC_ROUTE:
            self._contacts_status(origin)
            return
        if parsed.path == CORRECTIONS_ROUTE:
            self._corrections(origin)
            return
        if parsed.path == SENT_ROUTE:
            self._sent(origin)
            return
        if parsed.path == CALENDAR_STATE_ROUTE:
            self._calendar_state(origin)
            return
        if parsed.path == REMINDERS_ROUTE:
            self._reminders(origin)
            return
        if parsed.path == PIPELINE_ROUTE:
            self._pipeline(origin)
            return
        if parsed.path == PIPELINE_FILE_ROUTE:
            self._pipeline_file(parse_qs(parsed.query), origin)
            return
        if parsed.path == DISCIPLINES_ROUTE:
            self._disciplines(origin)
            return
        if parsed.path == WELCOME_ROUTE:
            self._welcome(origin)
            return
        if parsed.path == UNMARKED_ROUTE:
            self._unmarked(origin)
            return
        if parsed.path == CREDENTIALS_ROUTE:
            self._credentials(origin)
            return
        if parsed.path == SUMMARISE_ROUTE:
            self._summarise(parse_qs(parsed.query), origin)
            return

        if parsed.path != ROUTE:
            self._send(404, {"error": "not found"}, origin)
            return

        values = parse_qs(parsed.query).get("email") or []
        email = values[0].strip() if values else ""
        if not email or "@" not in email:
            self._send(400, {"error": "email parameter required"}, origin)
            return

        try:
            record = crm_lookup.lookup(email)
        except crm_lookup.CrmDataUnavailable as exc:
            self._send(503, {"error": str(exc)}, origin)
            return

        self._send(200, {"found": record is not None, "record": record}, origin)

    def _dev_version(self, origin):
        """The newest mtime across everything the page is built from.

        The same files `_page_out_of_date()` compares, so a number that
        changed here means the next reload rebuilds — the browser is
        watching exactly what the rebuild watches, and cannot reload to
        find nothing new.

        An integer, not a hash: it is compared with the previous answer and
        never read by a person, and stat is free where reading 50 MB of
        archive to digest it is not.
        """
        if not config.dev_mode():
            self._send(404, {"error": "not found"}, origin)
            return
        newest = 0
        for path in _build_inputs():
            try:
                newest = max(newest, os.path.getmtime(path))
            except OSError:
                continue
        self._send(200, {"v": int(newest)}, origin)

    def _serve_page(self, query):
        """The app, rebuilt first if it is older than what it is built from.

        This is the whole point of serving the page rather than leaving it
        to be opened as a file: a generated page can be older than the code
        that generates it, and a stale page is indistinguishable from a
        change that did not work. Comparing a handful of mtimes costs
        nothing, the rebuild costs about a second, and it happens on the
        reload you were going to do anyway.

        `?stale=1` skips all of it and serves whatever is on disk. That is
        the way back in while a build is failing: a broken build should not
        also take the CRM away.
        """
        stale_ok = (query.get("stale") or [""])[0] not in ("", "0", "false")
        if not stale_ok:
            with _PAGE_LOCK:
                if _page_out_of_date():
                    ok, output = _rebuild_page()
                    if not ok:
                        self._send_page(500, _build_failed_html(output))
                        return
                    # The page being out of date means the archive changed,
                    # which is exactly when the send index went stale.
                    warm_archive()
        try:
            with open(PAGE_FILE, "rb") as handle:
                body = handle.read()
        except OSError as exc:
            self._send_page(500, _build_failed_html(
                f"there is no page to serve: {exc}"))
            return
        self._send_page(200, body)

    def _send_page(self, status, body):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        # The page is rebuilt for this request; a cached copy of the last
        # one would undo that silently.
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _refresh(self, origin):
        """Fetch new mail now, then rebuild the page.

        The scheduler already does this every 15 minutes; this is for when
        you are sitting in front of it and do not want to wait for the next
        slot. Same script, same read-only fetch — refresh.py holds the lock
        so this cannot collide with a scheduled run.
        """
        result = subprocess.run(
            [sys.executable, os.path.join(ROOT, "refresh.py")],
            cwd=ROOT, capture_output=True, text=True, timeout=900)
        self._send(200 if result.returncode == 0 else 500, {
            "ok": result.returncode == 0,
            "output": (result.stdout or "").strip()[-1500:],
            "error": (result.stderr or "").strip()[-500:],
        }, origin)

    def _import_chats(self, origin, created=(), dropped=None):
        """Re-run the WhatsApp import, merge and page build.

        Unlike the other two routes this one changes files on disk — but
        it does so only by running the scripts built for it, each with its
        own safeguards: merge_whatsapp.py backs contacts.json up first and
        refuses a first-name-only match. Nothing is written by this file.

        Synchronous because the whole chain takes under a second for two
        dozen chats. If that stops being true it should become a job with
        a status endpoint rather than a longer timeout.
        """
        steps, ok = [], True
        for label, script in (("import", "import_whatsapp.py"),
                              ("merge", "merge_whatsapp.py"),
                              ("build", "build_app.py")):
            result = subprocess.run(
                [sys.executable, os.path.join(ROOT, script)],
                cwd=ROOT, capture_output=True, text=True, timeout=600)
            steps.append({"step": label,
                          "ok": result.returncode == 0,
                          "output": (result.stdout or "").strip()[-1500:],
                          "error": (result.stderr or "").strip()[-500:]})
            if result.returncode != 0:
                ok = False
                break
        # `created` tells the page which contacts it should stop holding
        # locally: they are in the store now, and a page that keeps its own
        # copy shows the person twice.
        payload = {"ok": ok, "steps": steps, "review": review(),
                   "created": list(created)}
        # What a drop actually read, so the page can say it back. Present
        # only for /crm/drop-chat; the folder import has no single file to
        # report on.
        if dropped:
            payload["dropped"] = dropped
        self._send(200 if ok else 500, payload, origin)

    def _link_chat(self, body, origin):
        """Assign one chat export to one contact, by hand.

        Written to whatsapp_links.json, which import_whatsapp.py treats as
        outranking every heuristic. Only the assignment is stored here —
        attaching it to the contact is still merge_whatsapp.py's job, with
        its backup, so there is one write path into contacts.json and not
        two.
        """
        wanted_file = str(body.get("file") or "").strip()
        contact_id = str(body.get("contact") or "").strip()
        if not wanted_file or not contact_id:
            self._send(400, {"error": "file and contact are both required"},
                       origin)
            return

        try:
            chats = summarise_chat.load(summarise_chat.WHATSAPP_FILE)["chats"]
        except SystemExit as exc:
            self._send(503, {"error": str(exc)}, origin)
            return
        if not any(c["file"] == wanted_file for c in chats):
            self._send(404, {"error": "no indexed chat with that filename"},
                       origin)
            return

        error = write_link(wanted_file, contact_id, "hand")
        if error:
            self._send(500, {"error": error}, origin)
            return

        # A contact that is not in the store yet cannot be attached to. If
        # the page sent the record it holds, create it first — otherwise the
        # assignment is stored and reported as pending, which is honest but
        # is not what the reader asked for.
        created = []
        record = body.get("record")
        if isinstance(record, dict) and contact_id not in stored_ids():
            error = create_contact(record, contact_id)
            if error:
                self._send(500, {"error": error}, origin)
                return
            created.append(contact_id)

        self._import_chats(origin, created)

    def _drop_chat(self, body, origin):
        """Take a chat export dropped onto a contact, and attach it.

        The same destination and the same chain as the folder import: the
        .zip is filed in the exports folder, the assignment is written to
        whatsapp_links.json, and import/merge/build run over the lot. The
        only new thing here is that the file arrives over the wire instead
        of being copied into the folder by hand — which is the whole point,
        since copying it there and then finding it in a review list is the
        step this removes.

        Dropping on a contact *is* the assignment. The matcher never gets
        a say: a person who dragged an export onto a named panel has told
        us more than a filename ever could. What the endpoint owes them in
        return is a plain account of what it read, so a drop on the wrong
        contact is visible immediately rather than at the next merge.
        """
        contact_id = str(body.get("contact") or "").strip()
        filename = str(body.get("filename") or "").strip()
        encoded = body.get("zip_base64")
        if not contact_id:
            self._send(400, {"error": "contact is required"}, origin)
            return
        if not isinstance(encoded, str) or not encoded:
            self._send(400, {"error": "zip_base64 is required"}, origin)
            return

        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            self._send(400, {"error": "zip_base64 is not valid base64"},
                       origin)
            return
        if not data:
            self._send(400, {"error": "that file is empty"}, origin)
            return
        if len(data) > MAX_DROP_BYTES:
            self._send(413, {"error": (
                f"that file is {len(data) // (1024 * 1024)} MB, over the "
                f"{MAX_DROP_BYTES // (1024 * 1024)} MB limit")}, origin)
            return

        name, facts, error = store_export(data, filename)
        if error:
            # 422: the request was well formed and we understood it, the
            # file is simply not a chat export. A 400 would read as "the
            # page sent something malformed", which is not what happened.
            self._send(422, {"error": error}, origin)
            return

        error = write_link(name, contact_id, "drop")
        if error:
            self._send(500, {"error": error}, origin)
            return

        # Same as /crm/link-chat: a contact typed into the CRM tab is only
        # a proposal until apply_edits.py runs, and a chat cannot attach to
        # a contact the store has never heard of.
        created = []
        record = body.get("record")
        if isinstance(record, dict) and contact_id not in stored_ids():
            error = create_contact(record, contact_id)
            if error:
                self._send(500, {"error": error}, origin)
                return
            created.append(contact_id)

        self._import_chats(origin, created, dropped={
            "file": name,
            "contact": contact_id,
            "messages": (facts or {}).get("messages_total"),
            "first": (facts or {}).get("first"),
            "last": (facts or {}).get("last"),
            "is_group": (facts or {}).get("is_group"),
            "participants": (facts or {}).get("participants") or [],
            # Day-first vs month-first: WhatsApp writes the exporting
            # phone's locale, and a file with no day past the 12th reads
            # either way. Worth saying at the drop, because every date the
            # CRM shows for this chat depends on the guess.
            "dates_unambiguous": (facts or {}).get("dates_unambiguous"),
        })

    def _summarise(self, query, origin):
        """Summarise one chat. Sends a redacted transcript to the API.

        Deliberately not a POST despite having a side effect off-machine:
        the page is a file:// document and a GET keeps the CORS story
        simple. The endpoint is bound to loopback and writes nothing, so
        the usual reason to insist on POST — a drive-by request changing
        server state — does not apply. What it does spend is API credit,
        which is why the page asks before calling it.
        """
        values = query.get("contact") or []
        contact_id = values[0].strip() if values else ""
        if not contact_id:
            self._send(400, {"error": "contact parameter required"}, origin)
            return

        try:
            chats = summarise_chat.load(summarise_chat.WHATSAPP_FILE)["chats"]
        except SystemExit as exc:
            self._send(503, {"error": str(exc)}, origin)
            return

        chat = summarise_chat.chat_for(contact_id, chats)
        if not chat:
            self._send(404, {"error": "no indexed chat for that contact"},
                       origin)
            return

        # One code path with the CLI, including redaction, the JSON prefill
        # and the tolerant parse. Duplicating it here is how the two drift.
        try:
            profile = summarise_chat.summarise(chat)
        except summarise_chat.SummariseError as exc:
            message = str(exc)
            code = 424 if "ANTHROPIC_API_KEY" in message or \
                          "anthropic package" in message else 502
            self._send(code, {"error": message}, origin)
            return

        self._send(200, {"ok": True, "profile": profile}, origin)

    def log_request(self, code="-", size="-"):
        """Method, path and status. Never the query string.

        The base implementation logs self.requestline, which carries
        ?email=... verbatim — that would write real addresses into the
        terminal and into anything capturing this output. Path only.
        """
        sys.stderr.write(f"{self.address_string()} {self.command} "
                         f"{urlparse(self.path).path} {code}\n")

    def log_message(self, fmt, *args):
        """Error path (log_error). Scrubbed, because some base-class error
        messages embed the raw request line."""
        text = fmt % args if args else fmt
        sys.stderr.write(f"{self.address_string()} {_scrub(text)}\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = ap.parse_args()

    try:
        indexed = crm_lookup.indexed_count()
        unreachable = crm_lookup.unreachable_count()
    except crm_lookup.CrmDataUnavailable as exc:
        print(f"warning: {exc}\n  serving anyway; lookups will return 503")
        indexed = unreachable = "?"

    httpd = ThreadingHTTPServer((HOST, args.port), Handler)
    warm_archive()          # so the first send does not pay for the parse
    print(f"\n  the app on     http://{HOST}:{args.port}/")
    if config.dev_mode():
        print(f"  dev reload on  http://{HOST}:{args.port}{DEV_VERSION_ROUTE}"
              f"  (the page polls this and reloads itself)")
    print(f"  CRM lookup on  http://{HOST}:{args.port}{ROUTE}?email=...")
    print(f"  summarise on   http://{HOST}:{args.port}{SUMMARISE_ROUTE}?contact=...")
    print(f"  import chats   http://{HOST}:{args.port}{IMPORT_ROUTE}")
    print(f"  {indexed} addresses indexed, {unreachable} contacts unreachable "
          f"by email")
    print(f"  bound to {HOST} only — contact data stays on this machine")
    print("  ctrl-c to stop\n")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n  stopped")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
