#!/usr/bin/env python3
"""Offline checks for the CRM store — no network, no credentials.

Runs entirely against temporary databases. Nothing here reads or writes
data/mailroom.db, contacts.json, or any real contact: the fixtures below
are invented people, for the same reason the redaction tests are.

    ./venv/bin/python test_store.py
"""

import json
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mailroom import store                              # noqa: E402

failures = []


def check(name, got, want):
    if got != want:
        failures.append(f"{name}\n    got:  {got!r}\n    want: {want!r}")


def ok(name, condition, detail=""):
    if not condition:
        failures.append(f"{name}{(chr(10) + '    ' + detail) if detail else ''}")


# A record using every shape the real store contains: scalars, nulls,
# empty and populated lists, a nested dict, and a field no version of the
# schema knows about.
FIXTURE = {
    "id": "wren-holloway-a1b2c3",
    "email": "wren@example.org",
    "alternate_emails": ["w.holloway@example.org"],
    "display_name": "Wren Holloway",
    "company": "Fathom Type",
    "kind": "person",
    "discipline": None,
    "phone": [],
    "links": ["https://example.org/wren"],
    "confirmed": True,
    "confirmed_at": "2026-08-01T10:00:00+01:00",
    "match_confidence": "high",
    "match_evidence": ["address matched the sheet"],
    "notes": "Prefers email.\n\n---\nSecond note.",
    "stage": "active",
    "source": {"import": "test", "rows": [4, 9]},
    "first_seen_iso": "2025-01-04T08:00:00+00:00",
    "last_seen_iso": "2026-07-30T18:22:00+01:00",
    "message_count": 37,
    "same_company_others": [],
    "unconfirmed_candidates": [],
    "meetings": {"source": "cal", "count": 2, "dates": ["2026-02-01"]},
    # summarise_chat.py writes this as a dict of lists, not a string. It is
    # absent from a fresh import, so nothing showed its shape until the
    # first summary was applied — and a scalar column silently accepting a
    # dict is not a failure mode worth having twice.
    "profile": {"profile": ["Plays trumpet.", "Based near Lisbon."],
                "company": None, "topics": ["gigs", "mixing"],
                "_meta": {"source": "whatsapp", "messages_read": 12}},
    "a_field_from_an_older_import": ["kept verbatim"],
}


def fresh():
    path = os.path.join(tempfile.mkdtemp(), "test.db")
    return store.open_db(path), path


# --- round trip ------------------------------------------------------------
db, _ = fresh()
store.put_contact(db, FIXTURE)
db.commit()
got = store.get_contact(db, FIXTURE["id"])
check("round trip is exact", got, FIXTURE)
check("key order is preserved", list(got), list(FIXTURE))
check("an unknown field survives", got["a_field_from_an_older_import"],
      ["kept verbatim"])
check("an empty list stays a list, not null", got["phone"], [])
check("an explicit null stays null", got["discipline"], None)
check("a nested dict survives", got["meetings"]["dates"], ["2026-02-01"])
check("a dict-valued profile survives", got["profile"]["topics"],
      ["gigs", "mixing"])
check("nested metadata inside it survives",
      got["profile"]["_meta"]["messages_read"], 12)

# A scalar column handed a dict must say which field and why, not surface
# as sqlite's "Error binding parameter 17".
try:
    store.put_contact(db, {"id": "bad-1", "notes": {"not": "a string"}})
    failures.append("put_contact should refuse a dict in a scalar column")
except TypeError as exc:
    ok("a dict in a scalar column names the field",
       "notes" in str(exc) and "BLOBS" in str(exc), str(exc))

# Absence is meaningful: meetings is on some contacts and not others, and
# emitting it as null everywhere would change a file the pipeline reads.
sparse = {"id": "sparse-1", "display_name": "No Meetings"}
store.put_contact(db, sparse)
db.commit()
check("absent fields stay absent", store.get_contact(db, "sparse-1"), sparse)

# --- scalars are queryable, which is the point of using a database --------
row = db.execute("SELECT company, message_count, confirmed FROM contacts "
                 "WHERE id = ?", (FIXTURE["id"],)).fetchone()
check("company is a real column", row["company"], "Fathom Type")
check("message_count is an integer", row["message_count"], 37)
check("confirmed is stored as 1", row["confirmed"], 1)

# --- pending ---------------------------------------------------------------
db, _ = fresh()
store.save_pending(db, "edit", "c-1", {"notes": "typed but not applied"})
store.save_pending(db, "deleted", "c-2", True)
store.save_pending(db, "added", "new-1", {"id": "new-1", "display_name": "X"})
store.save_pending(db, "merge", "c-3", {"into": "c-3", "from": ["c-4"]})
store.save_pending(db, "handled", "<m@example.org>", True)

pending = store.load_pending(db)
check("pending edits", pending["edits"], {"c-1": {"notes": "typed but not applied"}})
check("pending deletions", pending["deleted"], ["c-2"])
check("pending additions", pending["added"], [{"id": "new-1", "display_name": "X"}])
check("pending merges", pending["merges"], [{"into": "c-3", "from": ["c-4"]}])
check("pending handled", pending["handled"], ["<m@example.org>"])

# The same key twice is the later value, not two rows — the page sends the
# whole value for a key on every change.
store.save_pending(db, "edit", "c-1", {"notes": "typed again"})
check("re-saving a key replaces it",
      store.load_pending(db)["edits"]["c-1"], {"notes": "typed again"})

store.drop_pending(db, "edit", "c-1")
check("a cleared key is gone", store.load_pending(db)["edits"], {})

# Applying edits must not clear what you have marked handled: that is not a
# proposal against contacts.json, it is a record of what you have dealt with.
store.clear_pending(db)
after = store.load_pending(db)
check("apply clears proposals", (after["deleted"], after["added"], after["merges"]),
      ([], [], []))
check("apply leaves handled alone", after["handled"], ["<m@example.org>"])

# --- generation ------------------------------------------------------------
# A browser keeps its own copy of the proposals. Clearing the table is not
# enough on its own: the next sync pushes the same proposals back, and after
# an apply they name contacts that no longer exist, which jams the applier.
# The counter is how a browser tells "not synced yet" from "already applied".
db, _ = fresh()
check("a new store starts at generation 0", store.generation(db), 0)

store.save_pending(db, "edit", "c-1", {"notes": "n"})
check("saving does not advance it", store.generation(db), 0)
check("load_pending reports it", store.load_pending(db)["generation"], 0)

store.clear_pending(db)
check("applying advances it", store.generation(db), 1)
store.save_pending(db, "edit", "c-2", {"notes": "n"})
store.clear_pending(db)
check("and again", store.generation(db), 2)

# The clear and the bump are one transaction, so a reader can never see a
# cleared table still reporting the old generation.
store.save_pending(db, "edit", "c-3", {"notes": "n"})
before = store.generation(db)
store.clear_pending(db)
after = store.load_pending(db)
ok("the clear and the bump are not separable",
   after["generation"] == before + 1 and after["edits"] == {},
   f"generation {after['generation']}, edits {after['edits']}")

# --- history ---------------------------------------------------------------
db, _ = fresh()
store.put_contact(db, FIXTURE)
db.commit()
store.delete_contact(db, FIXTURE["id"], actor="test")
db.commit()
check("the contact is gone", store.get_contact(db, FIXTURE["id"]), None)

row = db.execute("SELECT actor, action, payload FROM history "
                 "WHERE action = 'delete_contact'").fetchone()
check("the delete was recorded", row["actor"], "test")
check("the whole record is recoverable from history",
      json.loads(row["payload"]), FIXTURE)

count = db.execute("SELECT count(*) c FROM history").fetchone()["c"]
store.save_pending(db, "edit", "c-9", {"notes": "n"})
after = db.execute("SELECT count(*) c FROM history").fetchone()["c"]
ok("history is appended to, not replaced", after > count,
   f"{count} -> {after}")

# --- export ----------------------------------------------------------------
db, path = fresh()
store.set_meta(db, "version", 1)
store.set_meta(db, "built_at", "2026-08-20T00:00:00+00:00")
store.set_meta(db, "import", "test-import")
store.put_contact(db, FIXTURE)
db.commit()

out = os.path.join(os.path.dirname(path), "contacts.json")
store.export_json(db, out)
written = json.load(open(out, encoding="utf-8"))
check("export carries the metadata", written["version"], 1)
check("export carries the import tag", written["import"], "test-import")
check("export carries the contacts", written["contacts"], [FIXTURE])
check("export is not world-readable", oct(os.stat(out).st_mode)[-3:], "600")
ok("no temporary file is left behind", not os.path.exists(out + ".tmp"))

# --- snapshot --------------------------------------------------------------
# What goes to Dropbox. It has to be a readable database, and it has to be
# takeable while the source is open, which a plain file copy is not.
snap = os.path.join(os.path.dirname(path), "snapshot.db")
store.snapshot(db, snap)
copy = sqlite3.connect(snap)
copy.row_factory = sqlite3.Row
check("the snapshot has the contacts",
      copy.execute("SELECT count(*) c FROM contacts").fetchone()["c"], 1)
check("the snapshot is complete, not a stub",
      copy.execute("SELECT display_name FROM contacts").fetchone()["display_name"],
      "Wren Holloway")
check("the snapshot is not world-readable",
      oct(os.stat(snap).st_mode)[-3:], "600")
copy.close()

# The case a plain file copy gets wrong: something else is mid-write while
# the backup runs. A second connection, because that is the real shape —
# the launchd refresh, or the page saving a note, while a backup is taken.
other = sqlite3.connect(path, timeout=10.0)
other.execute("BEGIN")
other.execute("INSERT INTO contacts (id, display_name, updated_at) "
              "VALUES ('uncommitted', 'Not Yet', '2026-08-20')")
snap2 = os.path.join(os.path.dirname(path), "snapshot2.db")
store.snapshot(db, snap2)
other.rollback()
other.close()

copy = sqlite3.connect(snap2)
check("a snapshot taken mid-write still opens",
      copy.execute("SELECT count(*) FROM contacts").fetchone()[0], 1)
check("and excludes the uncommitted row",
      copy.execute("SELECT count(*) FROM contacts "
                   "WHERE id = 'uncommitted'").fetchone()[0], 0)
copy.close()

# Backing up from a connection holding its own uncommitted write is a
# deadlock, not a slow call. It has to fail loudly rather than hang in an
# unattended backup.
db.execute("BEGIN")
db.execute("INSERT INTO contacts (id, display_name, updated_at) "
           "VALUES ('mid', 'Mid', '2026-08-20')")
try:
    store.snapshot(db, os.path.join(os.path.dirname(path), "snapshot3.db"))
    failures.append("snapshot() should refuse a connection mid-transaction")
except sqlite3.OperationalError as exc:
    ok("snapshot refuses an open transaction", "open transaction" in str(exc),
       str(exc))
db.rollback()

# --- report ----------------------------------------------------------------
if failures:
    print(f"{len(failures)} check(s) failed:\n")
    for failure in failures:
        print(f"  {failure}\n")
    sys.exit(1)
print("store: all checks passed")
