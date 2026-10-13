#!/usr/bin/env python3
"""The CRM store, in SQLite.

    from mailroom import store
    db = store.open_db()
    contacts = store.all_contacts(db)

Why a database and not the JSON file it replaces:

- Work done in the CRM tab used to live in this browser's localStorage
  until someone pressed "Export edits". A cleared cache, a second browser
  profile or a new laptop lost it, and no backup could reach it because it
  was never in a file. `pending` is where that work lands now, on every
  change, through serve.py.
- A JSON store is rewritten whole on every write. A crash halfway through
  truncates it. SQLite writes in a transaction, so a store is either the
  old one or the new one and never a half-written one.
- `history` is append-only. Every change any writer makes is recorded
  before it is applied, so a bad merge or a mistaken delete is recoverable
  without depending on the .bak rotation sitting on the same disk.
- It opens in DB Browser for SQLite, Datasette, TablePlus, the `sqlite3`
  CLI that ships with macOS, or pandas. Scalars are real columns for that
  reason; only genuinely nested values are JSON.

`sqlite3` is in the standard library, so this adds no dependency — which
matters in a project where `cryptography` is pinned because a wheel will
not build here.

contacts.json is still written, by `export_json()`, and is still what
build_app.py and crm_lookup.py read. It is a generated artefact now
rather than a store: the database is authoritative and the file is what
the rest of the pipeline consumes. Nothing that reads it had to change.

The live database is not safe to put in a synced folder — Dropbox copying
a file mid-write, with WAL alongside it, is a known way to corrupt one.
`snapshot()` exists for that: it uses SQLite's own backup API, which is
consistent even while the database is being written.
"""

import json
import os
import shutil
import secrets
import sqlite3
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# MAILROOM_DB points this at a scratch file. Tests use it so a test
# run cannot write into the store holding real contacts.
DB_FILE = os.environ.get("MAILROOM_DB") or os.path.join(
    ROOT, "data", "mailroom.db")
# Files attached to opportunities — a proposal PDF, mostly. Beside the
# store, one directory per opportunity, and MAILROOM_ATTACH points a test
# at scratch space the same way MAILROOM_DB does.
ATTACH_DIR = os.environ.get("MAILROOM_ATTACH") or os.path.join(
    ROOT, "data", "attachments")
CONTACTS_FILE = os.environ.get("MAILROOM_CONTACTS") or os.path.join(
    ROOT, "contacts.json")

SCHEMA_VERSION = 1

# Scalars get real columns so the database is worth opening in something
# that speaks SQL. Everything here is a plain value in contacts.json.
SCALARS = (
    ("display_name", "TEXT"),
    ("job_title", "TEXT"),
    ("email", "TEXT"),
    ("company", "TEXT"),
    # Where they are based — a city, a country, as typed (2026-10-02).
    # Not where you met them: that is the intake form's pin in `links`.
    ("location", "TEXT"),
    ("discipline", "TEXT"),
    ("kind", "TEXT"),
    ("stage", "TEXT"),
    ("notes", "TEXT"),
    ("match_confidence", "TEXT"),
    ("confirmed", "INTEGER"),
    ("confirmed_at", "TEXT"),
    ("message_count", "INTEGER"),
    ("first_seen_iso", "TEXT"),
    ("last_seen_iso", "TEXT"),
    ("follow_up", "TEXT"),
)

# Lists and dicts. Normalising `source.rows` or `meetings.dates` into
# their own tables would buy nothing and would make the round-trip lossy,
# which is the one thing this must not be.
BLOBS = (
    "alternate_emails", "email_tags", "phone", "links", "match_evidence",
    "same_company_others", "unconfirmed_candidates", "source",
    "meetings", "whatsapp", "merged_from",
    # The chat summary summarise_chat.py writes: a dict of lists, not a
    # string. It is absent from every contact in the first import, so
    # nothing revealed its shape until the first summary was applied.
    "profile",
)

SCALAR_NAMES = tuple(name for name, _ in SCALARS)
KNOWN = set(SCALAR_NAMES) | set(BLOBS) | {"id"}

DDL = f"""
CREATE TABLE IF NOT EXISTS contacts (
  id TEXT PRIMARY KEY,
  {', '.join(f'{n} {t}' for n, t in SCALARS)},
  {', '.join(f'{n} TEXT' for n in BLOBS)},
  -- Fields no version of this schema knew about, kept verbatim so an
  -- export is never lossy. One contact in the current store carries
  -- `candidates` and `source_rows` from an older import.
  extra_json TEXT,
  -- Exactly which keys the record had, in order. Absence is meaningful:
  -- `meetings` is on 94 of 251 contacts and merge_meetings.py is what
  -- puts it there. Emitting it as null everywhere would quietly change
  -- a file the rest of the pipeline reads.
  present_json TEXT,
  updated_at TEXT NOT NULL
);

-- Browser-originated work, written through on every change. This is a
-- proposal against `contacts`, exactly as localStorage was: apply_edits.py
-- is still what folds it in, with its diff and its confirmation. The
-- difference is that it is on disk from the moment it is typed.
CREATE TABLE IF NOT EXISTS pending (
  kind TEXT NOT NULL,          -- edit | added | deleted | merge | handled
  key TEXT NOT NULL,           -- contact id, message id, or merge id
  payload TEXT NOT NULL,       -- JSON
  updated_at TEXT NOT NULL,
  PRIMARY KEY (kind, key)
);

-- Bucket corrections: "this message was filed in the wrong pile".
--
-- Not `pending`. Everything in that table is a proposal against
-- contacts.json that apply_edits.py folds in and clears; a correction is
-- neither about a contact nor ever applied to one. It is a standing fact
-- about how mail should be sorted, and it has to outlive every apply.
--
-- `scope` is what makes it worth keeping rather than a one-off nudge:
--   message  this one message, keyed by its Message-ID
--   sender   everything from that address, from now on
--   domain   everything from that domain
-- The narrower the scope the higher it ranks, so a single message can be
-- pulled out of a pile its whole sender was moved into.
CREATE TABLE IF NOT EXISTS bucket_corrections (
  scope TEXT NOT NULL,         -- message | sender | domain
  match TEXT NOT NULL,         -- message id, address, or domain
  bucket TEXT NOT NULL,        -- where it belongs
  was TEXT,                    -- where the rules put it, for the record
  subject TEXT,                -- what was being looked at when you said so
  at TEXT NOT NULL,
  PRIMARY KEY (scope, match)
);

-- "This is not an invitation." The Calendar button is offered on a whole
-- bucket, and a bucket is a rule, so it lands on newsletters that merely
-- mention a date. This is the reader saying so, and it is a stored fact
-- for the same reasons bucket_corrections is one: it can be read, said
-- back in a line, and undone, and it cannot quietly re-learn what was
-- just corrected.
--
-- Its own table, not a bucket correction. Saying "this is not an
-- invitation" is not saying "this belongs in another pile" — the mail is
-- an event announcement, it just has nothing to put in a calendar. Moving
-- it would be a different and wronger answer.
CREATE TABLE IF NOT EXISTS calendar_skips (
  scope TEXT NOT NULL,         -- message | sender | domain
  match TEXT NOT NULL,         -- message id, address, or domain
  subject TEXT,                -- what was on screen when you said so
  at TEXT NOT NULL,
  PRIMARY KEY (scope, match)
);

-- "Not now — bring it back on the 10th." A reminder takes one message out
-- of the digest until the morning of the day it names, and then puts it
-- back exactly where it was: the digest is sorted by the message's own
-- date, so nothing here reorders anything. Coming back is the absence of
-- hiding, not a move.
--
-- Its own table, for the reasons calendar_skips has one. It is not a
-- proposal against a contact, so `pending` would be wrong and
-- apply_edits.py would clear it. It is not a bucket correction either:
-- "later" says nothing about which pile the mail belongs in.
--
-- One row per message — pressing Remind me again is a change of mind, not
-- a second reminder — so the message id is the key.
--
-- `due` is a *local* datetime at REMINDER_HOUR, written without a zone on
-- purpose: the morning meant is the morning where the reader is, and a
-- date alone would be read as UTC by the browser and arrive at one in the
-- morning for half the year. `date` is the day that was picked, kept
-- beside it so the page can say "10 September" without taking a
-- datetime apart again.
CREATE TABLE IF NOT EXISTS reminders (
  message_id TEXT PRIMARY KEY,
  date TEXT NOT NULL,          -- YYYY-MM-DD, the day picked
  due TEXT NOT NULL,           -- local YYYY-MM-DDTHH:MM:SS, the morning
  subject TEXT,                -- what it was, for the list in Settings
  sender TEXT,                 -- who it was from, same reason
  at TEXT NOT NULL             -- when it was set
);

-- A piece of work that might happen: who it is with, what it is, and the
-- one thing to do next. The Pipeline tab (asked for 2026-09-11) is a
-- board of these, with the reminders at its left edge as the stage before
-- there is anything to write down.
--
-- Its own table, for the reason `reminders` has one. It is not a
-- proposal against a contact — a stage moved on the board is real the
-- moment it is moved, not after an apply — so `pending` would be wrong
-- and apply_edits.py would clear it. A contact can carry several, so it
-- is not a column on `contacts` either; the sheet's old `stage` text was
-- exactly that, and one word per person could not say what the work was.
--
-- Finished work is stage `closed` with an outcome, still on the board.
-- Put away is `archived_at`: off the board, still listed on the contact,
-- and the row, its files and its history all stay (2026-09-28).
CREATE TABLE IF NOT EXISTS opportunities (
  id TEXT PRIMARY KEY,
  contact_id TEXT NOT NULL,    -- the person or organisation it is with
  title TEXT NOT NULL,         -- what it is, one line
  notes TEXT,                  -- the longer context
  next_step TEXT,              -- the one thing to do next
  due TEXT,                    -- YYYY-MM-DD, when the next step is due
  stage TEXT NOT NULL,         -- one of PIPELINE_STAGES
  outcome TEXT,                -- won | lost | not_now, only when closed
  message_id TEXT,             -- the mail it came from, if any (raw id)
  organisation TEXT,           -- overrides the contact's company when set
  rank REAL,                   -- order within its column, lowest first
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  closed_at TEXT,
  archived_at TEXT             -- set when put away; off the board, still kept
);

-- A file on an opportunity: a proposal, a quote, a deck (asked for
-- 2026-09-11). The bytes live under ATTACH_DIR, one directory per
-- opportunity, under a name this module chooses; the row is what the
-- page lists. A file can be removed — a wrong PDF must be — and that is
-- the one removal in the pipeline; the history keeps that it was there.
CREATE TABLE IF NOT EXISTS attachments (
  id TEXT PRIMARY KEY,
  opp_id TEXT NOT NULL,
  name TEXT NOT NULL,          -- as the reader named it, for display
  stored TEXT NOT NULL,        -- the file's name on disk, under opp_id/
  size INTEGER NOT NULL,
  kind TEXT NOT NULL,          -- the extension, lowercased, from ATTACH_KINDS
  at TEXT NOT NULL
);

-- Append-only. Nothing here is ever updated or deleted by this module.
CREATE TABLE IF NOT EXISTS history (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL,
  actor TEXT NOT NULL,         -- page | apply_edits | merge_whatsapp | ...
  action TEXT NOT NULL,
  key TEXT,
  payload TEXT
);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

-- One row per welcome mail sent (or tried) to someone who filled in the
-- intake form (asked for 2026-09-25). The record that it went and the
-- rule's memory both: an address with a `sent` row is never welcomed
-- again, and the rows of the last day are the daily cap. Never a word of
-- what it said — that is the template in `meta`, and it is Guy's own text.
CREATE TABLE IF NOT EXISTS welcomes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  address TEXT NOT NULL,       -- lowercased, what the person typed
  contact_id TEXT,             -- the proposal it was sent for
  account TEXT,                -- which mailbox it left from
  status TEXT NOT NULL,        -- sent | failed | skipped
  detail TEXT,                 -- why, when not sent
  at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS welcomes_address ON welcomes(address);

-- Which card in Contacts.app is which contact here (asked for 2026-09-29:
-- Mailroom's people on the iPhone). One row per Mailroom contact the sync
-- has looked at. `base` is the fields as both sides last agreed, which is
-- what lets contacts_sync.py tell a change made on the phone from one
-- made here. Its own table: not `pending` (apply_edits.py clears that),
-- and not a contact field, because it is about a card, not a person.
CREATE TABLE IF NOT EXISTS contact_cards (
  contact_id TEXT PRIMARY KEY,
  card_id TEXT,                -- Contacts.app's id, when linked
  status TEXT NOT NULL,        -- linked | review | link | create | match | removed | gone
  base TEXT,                   -- JSON, the agreed fields; null before a link
  candidates TEXT,             -- JSON, the cards it might be, for review
  note TEXT,                   -- why it is in review, or what went wrong
  at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS contacts_email ON contacts(email);
CREATE INDEX IF NOT EXISTS contacts_company ON contacts(company);
CREATE INDEX IF NOT EXISTS history_at ON history(at);

-- For anything opening this file to browse rather than to query.
CREATE VIEW IF NOT EXISTS v_contacts AS
  SELECT id, display_name, email, company, discipline, kind, stage,
         confirmed, message_count, first_seen_iso, last_seen_iso, notes
  FROM contacts ORDER BY display_name;
"""


def now():
    return datetime.now().astimezone().isoformat()


def open_db(path=DB_FILE, create=True):
    """Open the store, creating the schema when it is not there yet.

    WAL because a read (serve.py answering /crm/lookup) must not block on
    a write (the page saving a note), and `synchronous=FULL` because the
    whole point is that a change survives whatever happens next.
    """
    memory = path == ":memory:"
    if not create and not memory and not os.path.exists(path):
        raise FileNotFoundError(path)
    if not memory and os.path.dirname(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
    db = sqlite3.connect(path, timeout=10.0)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(DDL)
    add_missing_columns(db)
    db.execute("INSERT OR IGNORE INTO meta VALUES ('schema_version', ?)",
               (str(SCHEMA_VERSION),))
    db.commit()
    if not memory:
        os.chmod(path, 0o600)
    return db


def add_missing_columns(db):
    """Add columns this version knows about that the file does not have.

    `CREATE TABLE IF NOT EXISTS` does nothing to a table that already
    exists, so a field added to SCALARS or BLOBS after the database was
    created would otherwise fail on the next write with "no such column".
    Adding a nullable column is the one schema change SQLite does cheaply
    and without rewriting the table.

    Only ever adds. Removing or retyping a column is a migration someone
    should write deliberately, not something that happens on open.
    """
    have = {row["name"] for row in db.execute("PRAGMA table_info(contacts)")}
    wanted = ([(name, kind) for name, kind in SCALARS]
              + [(name, "TEXT") for name in BLOBS])
    added = []
    for name, kind in wanted:
        if name not in have:
            db.execute(f"ALTER TABLE contacts ADD COLUMN {name} {kind}")
            added.append(name)
    # The same for opportunities, whose columns grew after the table
    # shipped (organisation and rank, 2026-09-11).
    have = {row["name"] for row in
            db.execute("PRAGMA table_info(opportunities)")}
    for name, kind in OPPORTUNITY_COLUMNS:
        if name not in have:
            db.execute(f"ALTER TABLE opportunities ADD COLUMN {name} {kind}")
            added.append("opportunities." + name)
    if added:
        log(db, "store", "add_columns", None, {"columns": added})
        db.commit()
    return added


def log(db, actor, action, key=None, payload=None):
    """Record what is about to happen. Callers commit."""
    db.execute(
        "INSERT INTO history (at, actor, action, key, payload) "
        "VALUES (?, ?, ?, ?, ?)",
        (now(), actor, action, key,
         json.dumps(payload, ensure_ascii=False) if payload is not None
         else None))


# --- contacts --------------------------------------------------------------

def _row_to_contact(row):
    """Rebuild the record exactly as it went in."""
    extra = json.loads(row["extra_json"] or "{}")
    present = json.loads(row["present_json"] or "null")

    values = {"id": row["id"]}
    for name in SCALAR_NAMES:
        value = row[name]
        if name == "confirmed":
            value = bool(value) if value is not None else False
        values[name] = value
    for name in BLOBS:
        raw = row[name]
        values[name] = json.loads(raw) if raw is not None else None
    values.update(extra)

    if present is None:
        return {k: v for k, v in values.items() if v is not None}
    # Key order is the record's own, so a regenerated contacts.json diffs
    # cleanly against the one it replaced.
    return {k: values.get(k) for k in present}


def _contact_to_row(contact):
    row = {"id": contact["id"], "updated_at": now(),
           "present_json": json.dumps(list(contact), ensure_ascii=False)}
    for name in SCALAR_NAMES:
        value = contact.get(name)
        if name == "confirmed":
            value = 1 if value else 0
        # A dict or list here means the field belongs in BLOBS and was
        # put in SCALARS. sqlite3 reports that as "Error binding
        # parameter 17", which says nothing about which field or why.
        if isinstance(value, (dict, list)):
            raise TypeError(
                f"contact {contact.get('id')}: {name!r} is a "
                f"{type(value).__name__}, but the schema has it as a scalar "
                f"column. Move it to BLOBS in mailroom/store.py.")
        row[name] = value
    for name in BLOBS:
        value = contact.get(name)
        row[name] = (json.dumps(value, ensure_ascii=False)
                     if value is not None else None)
    extra = {k: v for k, v in contact.items() if k not in KNOWN}
    row["extra_json"] = json.dumps(extra, ensure_ascii=False) if extra else None
    return row


def put_contact(db, contact):
    row = _contact_to_row(contact)
    columns = list(row)
    db.execute(
        f"INSERT OR REPLACE INTO contacts ({', '.join(columns)}) "
        f"VALUES ({', '.join('?' for _ in columns)})",
        [row[c] for c in columns])


# What the page may change on an existing contact. One definition:
# apply_edits.py imports it, serve.py checks against it, and
# test_addresses.py holds it to the page's EDITABLE_FIELDS.
EDITABLE = frozenset({"display_name", "job_title", "email",
                      "alternate_emails", "email_tags", "company",
                      "location", "discipline", "kind", "stage", "notes", "phone",
                      "links", "confirmed", "profile", "follow_up",
                      "candidates"})

# The page's name on the left, the store's on the right.
FIELD_MAP = {"first_seen": "first_seen_iso", "last_seen": "last_seen_iso",
             "candidates": "unconfirmed_candidates"}


def apply_edit(db, contact_id, fields, actor="page"):
    """Change fields on a contact that exists, now (decided 2026-09-11).

    This is the CRM save split: an edit to an existing contact is real
    the moment it is typed, like a stage moved on the board, and no
    longer a proposal waiting for apply_edits.py. Additions, deletions
    and merges still wait — the backup and the typed `delete` earn their
    keep there. The same rules apply_edits.py applies: only EDITABLE
    fields, FIELD_MAP for the two names that differ, `confirmed_at`
    stamped the first time a contact is confirmed. Every changed field is
    logged before it is written. Returns the contact as it now is, and
    which fields changed.
    """
    contact_id = str(contact_id or "").strip()
    contact = get_contact(db, contact_id)
    if contact is None:
        raise KeyError(contact_id)
    if not isinstance(fields, dict):
        raise ValueError("fields must be an object")
    bad = sorted(set(fields) - EDITABLE)
    if bad:
        raise ValueError("not editable: " + ", ".join(bad))
    changed = {}
    for field, new in fields.items():
        target = FIELD_MAP.get(field, field)
        if contact.get(target) != new:
            changed[target] = {"from": contact.get(target), "to": new}
            contact[target] = new
            if (field == "confirmed" and new
                    and not contact.get("confirmed_at")):
                contact["confirmed_at"] = (
                    datetime.now().astimezone().isoformat())
    if changed:
        with db:
            log(db, actor, "edit", contact_id, changed)
            put_contact(db, contact)
        export_json(db)
    return contact, sorted(changed)


def get_contact(db, contact_id):
    row = db.execute("SELECT * FROM contacts WHERE id = ?",
                     (contact_id,)).fetchone()
    return _row_to_contact(row) if row else None


def all_contacts(db):
    return [_row_to_contact(r) for r in
            db.execute("SELECT * FROM contacts ORDER BY rowid")]


def delete_contact(db, contact_id, actor="unknown"):
    """Remove a contact, keeping the whole record in `history` first.

    apply_edits.py calls a removal irreversible outside its backup. With
    this it is recoverable from the database itself, which is the point of
    the table.
    """
    existing = get_contact(db, contact_id)
    if existing is None:
        return False
    log(db, actor, "delete_contact", contact_id, existing)
    db.execute("DELETE FROM contacts WHERE id = ?", (contact_id,))
    return True


def replace_all(db, contacts, actor="unknown"):
    """Swap the whole contact set in one transaction.

    populate_contacts.py rebuilds from the CRM import and needs this. It
    is a single transaction so a failure leaves the previous set intact
    rather than a half-replaced one.
    """
    with db:
        log(db, actor, "replace_all", None, {"count": len(contacts)})
        db.execute("DELETE FROM contacts")
        for contact in contacts:
            put_contact(db, contact)


# --- pending (the write-through target) ------------------------------------

def save_pending(db, kind, key, payload, actor="page"):
    """Persist one piece of browser-side work.

    Called on every change the page makes, so it has to be cheap and it
    has to be complete: the payload is the whole value for that key, not a
    delta, because a delta that arrives out of order is worse than a
    slightly larger write.
    """
    with db:
        log(db, actor, f"pending:{kind}", key, payload)
        db.execute(
            "INSERT OR REPLACE INTO pending (kind, key, payload, updated_at) "
            "VALUES (?, ?, ?, ?)",
            (kind, key, json.dumps(payload, ensure_ascii=False), now()))


def drop_pending(db, kind, key, actor="page"):
    with db:
        log(db, actor, f"pending:{kind}:clear", key)
        db.execute("DELETE FROM pending WHERE kind = ? AND key = ?",
                   (kind, key))


def generation(db):
    """How many times the pending set has been applied and cleared.

    A browser holds its own copy of the proposals. Clearing the table is
    therefore not enough: the next time that browser syncs it pushes the
    same proposals back, and after an apply they name contacts that no
    longer exist, which jams the applier for everyone.

    The counter is how a browser can tell "the server has not seen my work
    yet" from "my work was applied and this copy is stale".
    """
    row = db.execute("SELECT value FROM meta WHERE key = 'pending_generation'"
                     ).fetchone()
    return json.loads(row["value"]) if row else 0


def load_pending(db):
    """Everything the page is holding, shaped like an "Export edits" file.

    apply_edits.py reads exactly this, so the pending set and a downloaded
    mailroom-edits.json are the same thing and there is one code path that
    applies them.
    """
    out = {"version": 1, "exported_at": now(),
           "generation": generation(db),
           "edits": {}, "deleted": [], "added": [], "merges": [],
           "handled": []}
    for row in db.execute("SELECT kind, key, payload FROM pending"):
        payload = json.loads(row["payload"])
        if row["kind"] == "edit":
            out["edits"][row["key"]] = payload
        elif row["kind"] == "deleted":
            out["deleted"].append(row["key"])
        elif row["kind"] == "handled":
            out["handled"].append(row["key"])
        elif row["kind"] in ("added", "merge"):
            out["added" if row["kind"] == "added" else "merges"].append(payload)
    return out


def clear_pending(db, kinds=("edit", "deleted", "added", "merge"),
                  actor="apply_edits"):
    """Drop the proposals that have just been folded into the store.

    `handled` is deliberately not in the default set: it is not a proposal
    against contacts.json, it is a record of which messages you have dealt
    with, and applying edits should not clear it.
    """
    with db:
        bumped = generation(db) + 1
        log(db, actor, "pending:clear_all", None,
            {"kinds": list(kinds), "generation": bumped})
        db.executemany("DELETE FROM pending WHERE kind = ?",
                       [(k,) for k in kinds])
        # Bumped in the same transaction as the clear, so a browser can
        # never see one without the other.
        db.execute("INSERT OR REPLACE INTO meta VALUES "
                   "('pending_generation', ?)", (json.dumps(bumped),))


# --- bucket corrections ----------------------------------------------------
#
# The whole of the "learning". There is no model here and there does not
# need to be one: a correction is a fact you stated, stored verbatim, and
# replayed by mailroom/classify.py above every rule it would otherwise
# have used. It is inspectable, it is reversible, and it cannot drift.

CORRECTION_SCOPES = ("message", "sender", "domain")


def save_correction(db, scope, match, bucket, was=None, subject=None,
                    actor="page"):
    """Record that mail matching `match` belongs in `bucket`.

    One row per (scope, match): correcting the same sender twice is a
    change of mind, not a second opinion, and keeping both would leave the
    classifier picking between them.
    """
    if scope not in CORRECTION_SCOPES:
        raise ValueError(f"unknown correction scope {scope!r}")
    match = (match or "").strip().lower() if scope != "message" else (
        match or "").strip()
    if not match:
        raise ValueError("a correction needs something to match on")
    with db:
        log(db, actor, f"correction:{scope}", match,
            {"bucket": bucket, "was": was, "subject": subject})
        db.execute(
            "INSERT OR REPLACE INTO bucket_corrections "
            "(scope, match, bucket, was, subject, at) VALUES (?, ?, ?, ?, ?, ?)",
            (scope, match, bucket, was, subject, now()))


def drop_correction(db, scope, match, actor="page"):
    """Undo one correction. The history keeps the fact that it existed."""
    match = (match or "").strip().lower() if scope != "message" else (
        match or "").strip()
    with db:
        log(db, actor, f"correction:{scope}:clear", match)
        cur = db.execute(
            "DELETE FROM bucket_corrections WHERE scope = ? AND match = ?",
            (scope, match))
    return cur.rowcount


SKIP_SCOPES = ("message", "sender", "domain")


def _skip_key(scope, match):
    """Addresses and domains compare lowercased; a message id does not."""
    match = (match or "").strip()
    return match if scope == "message" else match.lower()


def add_calendar_skip(db, scope, match, subject=None, actor="page"):
    """Remember that this is not something to put in a calendar."""
    if scope not in SKIP_SCOPES:
        raise ValueError(f"unknown scope {scope!r}")
    match = _skip_key(scope, match)
    if not match:
        raise ValueError("nothing to match on")
    with db:
        log(db, actor, f"calendar-skip:{scope}", match, {"subject": subject})
        db.execute(
            "INSERT OR REPLACE INTO calendar_skips "
            "(scope, match, subject, at) VALUES (?, ?, ?, ?)",
            (scope, match, subject, now()))


def drop_calendar_skip(db, scope, match, actor="page"):
    """Offer the button again. The history keeps that it was ever off."""
    match = _skip_key(scope, match)
    with db:
        log(db, actor, f"calendar-skip:{scope}:clear", match)
        cur = db.execute(
            "DELETE FROM calendar_skips WHERE scope = ? AND match = ?",
            (scope, match))
    return cur.rowcount


def load_calendar_skips(db):
    """Everything the reader has said is not an invitation."""
    return [dict(row) for row in db.execute(
        "SELECT scope, match, subject, at FROM calendar_skips "
        "ORDER BY at DESC")]


# --- reminders -------------------------------------------------------------
#
# "Not now, bring it back on the 10th." One message, one date, and the
# morning of that date is when it stops being hidden. Nothing moves: the
# digest is ordered by each message's own date, so a message that comes
# back comes back where it always was.

# The hour a reminder lands. Seven is before the first fetch of the day
# (08:00, via launchd), so a message is already back in the digest by the
# time the morning's mail arrives beside it.
REMINDER_HOUR = 7


def reminder_due(date, hour=REMINDER_HOUR):
    """The morning of `date`, as a local datetime with no zone on it.

    No zone is the point. The reader asked for a morning, and a morning is
    wherever they are; stamping this UTC would land it at 08:00 or 09:00
    depending on the month, and a date on its own is read as UTC by every
    browser. `2026-09-10` in, `2026-09-10T07:00:00` out.
    """
    day = datetime.strptime(str(date).strip(), "%Y-%m-%d")
    return day.replace(hour=hour).isoformat(timespec="seconds")


def save_reminder(db, message_id, date, subject=None, sender=None,
                  actor="page"):
    """Hide this message until the morning of `date`.

    One row per message: pressing Remind me on something already put off
    is a change of mind, and two dates for one message would leave the
    page choosing between them.
    """
    message_id = (message_id or "").strip()
    if not message_id:
        raise ValueError("a reminder needs a message")
    due = reminder_due(date)                    # raises on anything else
    day = str(date).strip()
    with db:
        log(db, actor, "reminder", message_id,
            {"date": day, "due": due, "subject": subject})
        db.execute(
            "INSERT OR REPLACE INTO reminders "
            "(message_id, date, due, subject, sender, at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (message_id, day, due, subject, sender, now()))
    return due


def drop_reminder(db, message_id, actor="page"):
    """Bring it back now. The history keeps that it was ever put off."""
    message_id = (message_id or "").strip()
    with db:
        log(db, actor, "reminder:clear", message_id)
        cur = db.execute("DELETE FROM reminders WHERE message_id = ?",
                         (message_id,))
    return cur.rowcount


def load_reminders(db):
    """Every reminder, soonest first — which is the order they land in."""
    return [dict(row) for row in db.execute(
        "SELECT message_id, date, due, subject, sender, at "
        "FROM reminders ORDER BY due ASC")]


# --- opportunities ---------------------------------------------------------
#
# The board's columns, left to right, after the reminders. A closed list
# in one place: `PIPELINE_STAGES` in build_app.py mirrors it and the two
# must agree, the way REMIND_HOUR does. Not the sheet's old words (JOB
# OPPS, LEADS, PROBABLY NOT): those were a different context, and Guy
# said not to carry them over (2026-09-11).

PIPELINE_STAGES = ("open", "talking", "waiting", "closed")
OUTCOMES = ("won", "lost", "not_now")

# The fields the page may set. Anything else in the body is dropped, so a
# stray key cannot become a column and a row cannot be re-parented by a
# field nobody validated.
OPPORTUNITY_FIELDS = ("contact_id", "title", "notes", "next_step", "due",
                      "stage", "outcome", "message_id", "organisation",
                      "discipline")

# Columns added after the table first shipped, so add_missing_columns can
# put them on a database that predates them. `rank` is not in
# OPPORTUNITY_FIELDS on purpose: the page never sets it directly, only
# through order_opportunities, which writes a whole column at once.
OPPORTUNITY_COLUMNS = (("organisation", "TEXT"), ("rank", "REAL"),
                       ("discipline", "TEXT"), ("archived_at", "TEXT"))

# What may be attached. A closed list of extensions, because the file is
# served back over HTTP: an .html attachment would be a page running in
# the endpoint's origin. Anything else is refused, not renamed.
ATTACH_KINDS = {
    "pdf": "application/pdf",
    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "gif": "image/gif",
    "txt": "text/plain", "md": "text/plain", "csv": "text/csv",
    "doc": "application/msword",
    "docx": "application/vnd.openxmlformats-officedocument"
            ".wordprocessingml.document",
    "xls": "application/vnd.ms-excel",
    "xlsx": "application/vnd.openxmlformats-officedocument"
            ".spreadsheetml.sheet",
    "ppt": "application/vnd.ms-powerpoint",
    "pptx": "application/vnd.openxmlformats-officedocument"
            ".presentationml.presentation",
    "key": "application/octet-stream", "pages": "application/octet-stream",
    "numbers": "application/octet-stream", "zip": "application/zip",
}
MAX_ATTACH_BYTES = 25 * 1024 * 1024


def _clean_due(value):
    """A date or nothing. Refuses anything that is not YYYY-MM-DD."""
    day = str(value or "").strip()
    if not day:
        return None
    datetime.strptime(day, "%Y-%m-%d")                      # raises
    return day


def save_opportunity(db, fields, actor="page"):
    """Create or update one opportunity, and say what it now is.

    `fields["id"]` names an existing row to change, or is absent to make
    one. A change is a merge over the stored row, so the page can send
    just the field it edited. Validation is here and not on the page:
    an unknown stage, an outcome on an open row, or a date that is not
    one, is refused rather than stored and drawn wrong for ever.
    """
    fields = dict(fields or {})
    oid = str(fields.pop("id", "") or "").strip()
    row = None
    if oid:
        got = db.execute("SELECT * FROM opportunities WHERE id = ?",
                         (oid,)).fetchone()
        if got is None:
            raise KeyError(oid)
        row = dict(got)
    else:
        # The day it was made, readable in the history, and six random
        # hex digits so two made in the same second cannot collide.
        oid = "opp-%s-%s" % (datetime.now().strftime("%Y%m%d"),
                             secrets.token_hex(3))
        row = {"id": oid, "contact_id": None, "title": "", "notes": None,
               "next_step": None, "due": None, "stage": "open",
               "outcome": None, "message_id": None, "organisation": None,
               "rank": None, "discipline": None,
               "created_at": now(), "updated_at": now(), "closed_at": None}
    before = dict(row)
    for key in OPPORTUNITY_FIELDS:
        if key in fields:
            value = fields[key]
            row[key] = (str(value).strip() if value is not None else None) \
                or None
    row["title"] = (row.get("title") or "").strip()
    row["contact_id"] = (row.get("contact_id") or "").strip()
    if not row["contact_id"]:
        raise ValueError("an opportunity needs a contact")
    if not row["title"]:
        raise ValueError("an opportunity needs a title")
    if row["stage"] not in PIPELINE_STAGES:
        raise ValueError("stage must be one of " + ", ".join(PIPELINE_STAGES))
    if row["stage"] == "closed":
        if row.get("outcome") not in OUTCOMES:
            raise ValueError("a closed opportunity needs an outcome: "
                             + ", ".join(OUTCOMES))
        if not row.get("closed_at") or before.get("stage") != "closed":
            row["closed_at"] = now()
    else:
        row["outcome"] = None
        row["closed_at"] = None
    row["due"] = _clean_due(row.get("due"))
    row["updated_at"] = now()
    # A new row, or one that changed column, goes to the bottom of its
    # column: the order is the reader's, and nothing here second-guesses
    # it. A row that stayed put keeps its place.
    if row.get("rank") is None or row["stage"] != before.get("stage"):
        top = db.execute("SELECT MAX(rank) FROM opportunities WHERE stage = ?",
                         (row["stage"],)).fetchone()[0]
        row["rank"] = (top or 0) + 1
    with db:
        log(db, actor, "opportunity", oid,
            {k: row[k] for k in OPPORTUNITY_FIELDS if row[k] != before.get(k)}
            or {"unchanged": True})
        db.execute(
            "INSERT OR REPLACE INTO opportunities "
            "(id, contact_id, title, notes, next_step, due, stage, outcome, "
            " message_id, organisation, rank, discipline, created_at, "
            " updated_at, closed_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (oid, row["contact_id"], row["title"], row["notes"],
             row["next_step"], row["due"], row["stage"], row["outcome"],
             row["message_id"], row["organisation"], row["rank"],
             row["discipline"], row["created_at"], row["updated_at"],
             row["closed_at"]))
    row["attachments"] = load_attachments(db, oid)
    return row


def move_opportunities(db, from_ids, into, actor="unknown"):
    """Re-point every opportunity on `from_ids` at `into`. Returns how many.

    For a merge at Apply: the absorbed records are removed, so their
    opportunities would otherwise be with nobody. Archived rows move too —
    an old project stays on the person it was with. Logged per row.
    """
    from_ids = [str(i) for i in from_ids or [] if i and str(i) != into]
    if not from_ids or not into:
        return 0
    marks = ",".join("?" for _ in from_ids)
    rows = db.execute(f"SELECT id, contact_id FROM opportunities "
                      f"WHERE contact_id IN ({marks})", from_ids).fetchall()
    with db:
        for r in rows:
            log(db, actor, "opportunity", r["id"],
                {"contact_id": into, "was": r["contact_id"]})
            db.execute("UPDATE opportunities SET contact_id = ?, "
                       "updated_at = ? WHERE id = ?", (into, now(), r["id"]))
    return len(rows)


# --- attachments -----------------------------------------------------------

def _safe_name(name):
    """A display name that cannot be a path: no separators, no controls,
    trimmed, and never empty."""
    name = "".join(ch for ch in str(name or "") if ch.isprintable())
    name = name.replace("/", "_").replace("\\", "_").strip().strip(".")
    return name[:120] or "file"


def attachment_kind(name):
    """The extension if it is one we serve, else None."""
    ext = os.path.splitext(str(name or ""))[1].lstrip(".").lower()
    return ext if ext in ATTACH_KINDS else None


def attachment_path(row):
    return os.path.join(ATTACH_DIR, row["opp_id"], row["stored"])


def add_attachment(db, opp_id, name, data, actor="page"):
    """Keep one file on an opportunity and say what was kept.

    The bytes are written to a temp file and renamed into place before
    the row exists, so a row never names a file that is not whole. The
    name on disk is ours (id plus the extension), so two uploads of
    "proposal.pdf" cannot collide and a name cannot be a path.
    """
    opp_id = str(opp_id or "").strip()
    if db.execute("SELECT 1 FROM opportunities WHERE id = ?",
                  (opp_id,)).fetchone() is None:
        raise KeyError(opp_id)
    name = _safe_name(name)
    kind = attachment_kind(name)
    if not kind:
        raise ValueError("that kind of file cannot be attached: "
                         + ", ".join(sorted(ATTACH_KINDS)))
    if not data:
        raise ValueError("the file is empty")
    if len(data) > MAX_ATTACH_BYTES:
        raise ValueError(f"larger than the {MAX_ATTACH_BYTES // (1024*1024)} MB limit")
    aid = "att-%s-%s" % (datetime.now().strftime("%Y%m%d"),
                         secrets.token_hex(3))
    stored = f"{aid}.{kind}"
    folder = os.path.join(ATTACH_DIR, opp_id)
    os.makedirs(folder, exist_ok=True)
    tmp = os.path.join(folder, stored + ".part")
    with open(tmp, "wb") as handle:
        handle.write(data)
    os.chmod(tmp, 0o600)
    os.replace(tmp, os.path.join(folder, stored))
    row = {"id": aid, "opp_id": opp_id, "name": name, "stored": stored,
           "size": len(data), "kind": kind, "at": now()}
    with db:
        log(db, actor, "attachment", aid,
            {"opp_id": opp_id, "name": name, "size": len(data)})
        db.execute("INSERT INTO attachments (id, opp_id, name, stored, size, "
                   "kind, at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (aid, opp_id, name, stored, len(data), kind, row["at"]))
    return row


def get_attachment(db, aid):
    got = db.execute("SELECT * FROM attachments WHERE id = ?",
                     (str(aid or "").strip(),)).fetchone()
    return dict(got) if got else None


def remove_attachment(db, aid, actor="page"):
    """Take one file off an opportunity. The row goes, the file goes, the
    history keeps what it was."""
    row = get_attachment(db, aid)
    if not row:
        raise KeyError(aid)
    with db:
        log(db, actor, "attachment:remove", row["id"],
            {"opp_id": row["opp_id"], "name": row["name"],
             "size": row["size"]})
        db.execute("DELETE FROM attachments WHERE id = ?", (row["id"],))
    try:
        os.unlink(attachment_path(row))
    except FileNotFoundError:
        pass
    return row


def delete_opportunity(db, oid, actor="page"):
    """Remove one opportunity outright (asked for 2026-09-12). Closed with
    an outcome is still the way a lost one is put away; this is for a row
    that should never have been made — the wrong contact, a duplicate, a
    test. The whole row and every attachment row go into history first,
    and the files are set aside under ATTACH_DIR/.deleted rather than
    unlinked, so restore_opportunity can put all of it back — Undo on the
    toast is only honest if it brings back the files too."""
    oid = str(oid or "").strip()
    got = db.execute("SELECT * FROM opportunities WHERE id = ?",
                     (oid,)).fetchone()
    if not got:
        raise KeyError(oid)
    row = dict(got)
    files = [dict(r) for r in db.execute(
        "SELECT * FROM attachments WHERE opp_id = ?", (oid,))]
    with db:
        log(db, actor, "opportunity:delete", oid,
            {"opportunity": row, "attachments": files})
        db.execute("DELETE FROM attachments WHERE opp_id = ?", (oid,))
        db.execute("DELETE FROM opportunities WHERE id = ?", (oid,))
    folder = os.path.join(ATTACH_DIR, oid)
    if os.path.isdir(folder):
        aside = os.path.join(ATTACH_DIR, ".deleted", oid)
        os.makedirs(os.path.dirname(aside), exist_ok=True)
        if os.path.isdir(aside):
            shutil.rmtree(aside)
        os.replace(folder, aside)
    row["attachments"] = [{k: f[k] for k in ("id", "name", "size", "kind")}
                          for f in files]
    return row


def archive_opportunity(db, oid, actor="page"):
    """Put one opportunity away (asked for 2026-09-28: "when deleting a
    project, it should go into an archive and still be in the contact
    card as an old project"). The row stays, every column and every file
    as it was; `archived_at` takes it off the board and the contact card
    lists it under Archived. unarchive_opportunity is the way back.
    delete_opportunity below still removes a row outright, and is kept
    only for Undo on a row that was made a moment ago."""
    oid = str(oid or "").strip()
    got = db.execute("SELECT * FROM opportunities WHERE id = ?",
                     (oid,)).fetchone()
    if not got:
        raise KeyError(oid)
    row = dict(got)
    if row.get("archived_at"):
        raise ValueError("that opportunity is archived already")
    stamp = now()
    with db:
        log(db, actor, "opportunity:archive", oid, {"opportunity": row})
        db.execute("UPDATE opportunities SET archived_at = ?, updated_at = ? "
                   "WHERE id = ?", (stamp, stamp, oid))
    row.update(archived_at=stamp, updated_at=stamp)
    row["attachments"] = load_attachments(db, oid)
    return row


def unarchive_opportunity(db, oid, actor="page"):
    """Bring an archived opportunity back onto the board, at the bottom
    of the column it was in."""
    oid = str(oid or "").strip()
    got = db.execute("SELECT * FROM opportunities WHERE id = ?",
                     (oid,)).fetchone()
    if not got:
        raise KeyError(oid)
    row = dict(got)
    if not row.get("archived_at"):
        raise ValueError("that opportunity is on the board already")
    top = db.execute("SELECT MAX(rank) FROM opportunities WHERE stage = ? "
                     "AND archived_at IS NULL", (row["stage"],)).fetchone()[0]
    stamp = now()
    with db:
        log(db, actor, "opportunity:unarchive", oid,
            {"archived_at": row["archived_at"]})
        db.execute("UPDATE opportunities SET archived_at = NULL, rank = ?, "
                   "updated_at = ? WHERE id = ?",
                   ((top or 0) + 1, stamp, oid))
    back = dict(db.execute("SELECT * FROM opportunities WHERE id = ?",
                           (oid,)).fetchone())
    back["attachments"] = load_attachments(db, oid)
    return back


def restore_opportunity(db, oid, actor="page"):
    """Put a deleted opportunity back, from the history row its delete
    wrote (Undo on the toast, asked for 2026-09-12). The row comes back
    under its own id with every column it had; the attachment rows come
    back for every file still set aside on disk. Refused if the id is on
    the board already — restoring twice would be a second delete's worth
    of confusion."""
    oid = str(oid or "").strip()
    if db.execute("SELECT 1 FROM opportunities WHERE id = ?", (oid,)).fetchone():
        raise ValueError("that opportunity is on the board already")
    got = db.execute(
        "SELECT payload FROM history WHERE action = 'opportunity:delete' "
        "AND key = ? ORDER BY at DESC, rowid DESC LIMIT 1", (oid,)).fetchone()
    if not got:
        raise KeyError(oid)
    payload = json.loads(got["payload"])
    row = payload.get("opportunity") or {}
    files = payload.get("attachments") or []
    cols = [r[1] for r in db.execute("PRAGMA table_info(opportunities)")]
    fields = {k: row.get(k) for k in cols if k in row}
    if fields.get("id") != oid:
        raise KeyError(oid)
    aside = os.path.join(ATTACH_DIR, ".deleted", oid)
    folder = os.path.join(ATTACH_DIR, oid)
    if os.path.isdir(aside) and not os.path.isdir(folder):
        os.replace(aside, folder)
    kept = [f for f in files
            if os.path.isfile(os.path.join(folder, f.get("stored") or ""))]
    acols = [r[1] for r in db.execute("PRAGMA table_info(attachments)")]
    with db:
        log(db, actor, "opportunity:restore", oid,
            {"attachments": [f.get("name") for f in kept],
             "lost": [f.get("name") for f in files if f not in kept]})
        db.execute(
            f"INSERT INTO opportunities ({', '.join(fields)}) "
            f"VALUES ({', '.join('?' for _ in fields)})",
            tuple(fields.values()))
        for f in kept:
            af = {k: f.get(k) for k in acols if k in f}
            db.execute(
                f"INSERT INTO attachments ({', '.join(af)}) "
                f"VALUES ({', '.join('?' for _ in af)})", tuple(af.values()))
    back = dict(db.execute("SELECT * FROM opportunities WHERE id = ?",
                           (oid,)).fetchone())
    back["attachments"] = load_attachments(db, oid)
    back["lost_files"] = [f.get("name") for f in files if f not in kept]
    return back


def load_attachments(db, opp_id=None):
    """The files on one opportunity, or on all of them, oldest first."""
    if opp_id is None:
        rows = db.execute("SELECT id, opp_id, name, size, kind, at FROM "
                          "attachments ORDER BY at")
    else:
        rows = db.execute("SELECT id, opp_id, name, size, kind, at FROM "
                          "attachments WHERE opp_id = ? ORDER BY at",
                          (opp_id,))
    return [dict(r) for r in rows]


def order_opportunities(db, stage, ids, actor="page"):
    """Put these rows in this column, in this order (asked for 2026-09-11).

    One write for a whole column: the page sends every id in the column
    as it should now read, and each gets its place as its rank. A row
    coming from another column changes stage on the way — that is what a
    drop between two cards means — with the same rules as
    save_opportunity: leaving Closed clears the outcome, and Closed
    cannot be entered here because it needs an outcome the drop did not
    ask for. Rows in the column that are not named keep their stage and
    go after the named ones.
    """
    if stage not in PIPELINE_STAGES:
        raise ValueError("stage must be one of " + ", ".join(PIPELINE_STAGES))
    ids = [str(i or "").strip() for i in (ids or [])]
    ids = [i for i in ids if i]
    if len(set(ids)) != len(ids):
        raise ValueError("an id is listed twice")
    rows = {}
    for oid in ids:
        got = db.execute("SELECT * FROM opportunities WHERE id = ?",
                         (oid,)).fetchone()
        if got is None:
            raise KeyError(oid)
        rows[oid] = dict(got)
    if stage == "closed" and any(r["stage"] != "closed" for r in rows.values()):
        raise ValueError("a closed opportunity needs an outcome")
    with db:
        log(db, actor, "opportunity:order", stage, {"ids": ids})
        stamp = now()
        for n, oid in enumerate(ids, 1):
            row = rows[oid]
            leaving_closed = row["stage"] == "closed" and stage != "closed"
            db.execute(
                "UPDATE opportunities SET stage = ?, rank = ?, updated_at = ?"
                + (", outcome = NULL, closed_at = NULL" if leaving_closed
                   else "")
                + " WHERE id = ?",
                (stage, float(n), stamp, oid))
        # Anything in the column the page did not name goes after.
        rest = [r["id"] for r in db.execute(
            "SELECT id FROM opportunities WHERE stage = ? AND archived_at "
            "IS NULL ORDER BY rank, created_at", (stage,))
            if r["id"] not in rows]
        for m, oid in enumerate(rest, len(ids) + 1):
            db.execute("UPDATE opportunities SET rank = ? WHERE id = ?",
                       (float(m), oid))
    return load_opportunities(db)


def load_opportunities(db):
    """Every opportunity, column by column and in the reader's order
    within each — rank first, then the oldest first for anything never
    ordered by hand. Archived rows are included, carrying `archived_at`;
    the page keeps them off the board and lists them on the contact."""
    order = {s: n for n, s in enumerate(PIPELINE_STAGES)}
    rows = [dict(r) for r in db.execute("SELECT * FROM opportunities")]
    rows.sort(key=lambda r: (order.get(r["stage"], 99),
                             r.get("rank") if r.get("rank") is not None
                             else float("inf"),
                             r["created_at"]))
    files = {}
    for a in load_attachments(db):
        files.setdefault(a["opp_id"], []).append(a)
    for r in rows:
        r["attachments"] = files.get(r["id"], [])
    return rows


def load_corrections(db):
    """Every standing correction, newest first within each scope."""
    return [dict(row) for row in db.execute(
        "SELECT scope, match, bucket, was, subject, at "
        "FROM bucket_corrections ORDER BY at DESC")]


# --- the generated file ----------------------------------------------------

def export_json(db, path=CONTACTS_FILE):
    """Write contacts.json from the database.

    Written to a temporary file and renamed, so a reader never sees a
    partial one. The metadata block is carried in `meta` so a regenerated
    file matches the one it replaces field for field.
    """
    meta = {r["key"]: r["value"] for r in db.execute("SELECT * FROM meta")}
    store = {}
    for key in ("version", "built_at", "import"):
        if key in meta:
            store[key] = json.loads(meta[key])
    store["contacts"] = all_contacts(db)
    if "imports" in meta:
        store["imports"] = json.loads(meta["imports"])

    # A temp name of its own: the endpoint, a sync pass and a script can
    # export at once, and a shared name let one rename the other's file
    # out from under it (2026-09-29).
    tmp = f"{path}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(store, handle, indent=2, ensure_ascii=False)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return len(store["contacts"])


def set_meta(db, key, value):
    db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)",
               (key, json.dumps(value, ensure_ascii=False)))


# --- disciplines -----------------------------------------------------------
#
# The parts of life the pipeline is coloured by: regen, music, and what
# else the reader adds (asked for 2026-09-11). A list of name and colour
# in `meta`, so it is shared between machines like everything else here,
# rather than a browser preference. Removing one from the list does not
# touch the opps or contacts that carry the name: they keep it and the
# page gives it a hashed colour, the way it does any name not listed.

import re as _re
# A name as the reader writes it — "PR.co", "Music & live" — kept with its
# case and matched without it. It only has to be printable, one line, and
# short; it goes into an attribute and an option, both escaped.
_DISC_NAME = _re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._&+/-]{0,31}$")
_DISC_COLOR = _re.compile(r"^#[0-9a-f]{6}$")


def load_disciplines(db):
    """The list, or None when nobody has set one (the page then uses
    its built-in defaults)."""
    row = db.execute("SELECT value FROM meta WHERE key = 'disciplines'"
                     ).fetchone()
    if not row:
        return None
    try:
        items = json.loads(row["value"])
    except ValueError:
        return None
    return items if isinstance(items, list) else None


def save_disciplines(db, items, actor="page"):
    """Replace the list. Names are lowercase slugs, colours are #rrggbb,
    and a name listed twice is refused rather than kept twice."""
    clean = []
    seen = set()
    for item in (items or []):
        if not isinstance(item, dict):
            raise ValueError("each discipline is a name and a colour")
        name = str(item.get("name") or "").strip()
        color = str(item.get("color") or "").strip().lower()
        if not _DISC_NAME.match(name):
            raise ValueError(f"not a usable name: {name!r} — letters, "
                             "digits, spaces and . _ & + / -, up to 32")
        if not _DISC_COLOR.match(color):
            raise ValueError(f"not a colour: {color!r} — #rrggbb")
        if name.lower() in seen:
            raise ValueError(f"{name} is listed twice")
        seen.add(name.lower())
        clean.append({"name": name, "color": color})
    with db:
        log(db, actor, "disciplines", None, {"names": [c["name"] for c in clean]})
        set_meta(db, "disciplines", clean)
    return clean


def rename_discipline(db, old, new, actor="page"):
    """Give a discipline a new name, on the list and on every opp that
    carries it (asked for 2026-09-11). Contacts are not touched here —
    their discipline is a CRM field that goes through `pending` and
    Apply — the page writes those as ordinary local edits.
    """
    old = str(old or "").strip()
    new = str(new or "").strip()
    if not old:
        raise ValueError("nothing to rename")
    if not _DISC_NAME.match(new):
        raise ValueError(f"not a usable name: {new!r} — letters, digits, "
                         "spaces and . _ & + / -, up to 32")
    items = load_disciplines(db) or []
    same = lambda a, b: str(a or "").lower() == str(b or "").lower()
    if not same(new, old) and any(same(d.get("name"), new) for d in items):
        raise ValueError(f"{new} is already on the list")
    renamed = [dict(d, name=new) if same(d.get("name"), old) else d
               for d in items]
    with db:
        log(db, actor, "disciplines:rename", old, {"new": new})
        cur = db.execute("UPDATE opportunities SET discipline = ? "
                         "WHERE lower(discipline) = lower(?)", (new, old))
        if items:
            set_meta(db, "disciplines", renamed)
    return {"disciplines": renamed if items else None,
            "opportunities": cur.rowcount}


# --- backup ----------------------------------------------------------------

def snapshot(db, path):
    """Write a consistent copy, safe to take while the store is in use.

    SQLite's own backup API rather than copying the file: a plain copy of
    a live WAL database can land mid-transaction and produce something
    that will not open. This is what may go to Dropbox; the file in
    data/ must not.
    """
    # SQLite's backup blocks forever if the connection it is reading from
    # is itself holding an uncommitted write — the source waits for a lock
    # only the source could release. Nothing in this project calls it that
    # way, and a caller that starts to would otherwise hang with no clue
    # why, in a backup script that is meant to run unattended.
    if db.in_transaction:
        raise sqlite3.OperationalError(
            "snapshot() needs a connection with no open transaction — "
            "commit or roll back first")
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    target = sqlite3.connect(path)
    try:
        with target:
            db.backup(target)
    finally:
        target.close()
    os.chmod(path, 0o600)
    return os.path.getsize(path)
