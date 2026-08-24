#!/usr/bin/env python3
"""Checks for several addresses on one contact, each with a label.

A contact is one person with several ways to reach them. The primary is
still `email` and the rest are still `alternate_emails`, because the
matcher, the digest, crm_lookup and the CSV export all read those two —
the labels ride alongside in `email_tags`, a map of lowercased address to
whatever the reader typed.

What that shape has to survive, and is checked here: the two field
allowlists agreeing, a database that predates the column, the round trip
through the store, an apply that carries both fields into contacts.json,
and a merge that keeps the labels attached to the addresses that are
still there.

Runs against temporary files throughout — no real contact is read or
written.

    ./venv/bin/python test_addresses.py
"""

import http.client
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

scratch = tempfile.mkdtemp(prefix="mailroom-addr-")
os.environ["MAILROOM_DB"] = os.path.join(scratch, "store.db")
os.environ["MAILROOM_CONTACTS"] = os.path.join(scratch, "contacts.json")

import apply_edits                                               # noqa: E402
import build_app                                                 # noqa: E402
from mailroom import store                                       # noqa: E402

failures = []


def check(name, got, want):
    if got != want:
        failures.append(f"{name}\n    got:  {got!r}\n    want: {want!r}")


def ok(name, condition, detail=""):
    if not condition:
        failures.append(f"{name}{(chr(10) + '    ' + detail) if detail else ''}")


try:
    # --- the two allowlists ----------------------------------------------
    # apply_edits.py says "Must match EDITABLE_FIELDS in build_app.py". A
    # field editable in the page but not here is refused at the moment of
    # applying, with the work already done.
    check("the page and the applier allow the same fields",
          sorted(build_app.EDITABLE_FIELDS), sorted(apply_edits.EDITABLE))
    ok("addresses and their labels are editable",
       {"alternate_emails", "email_tags"} <= set(build_app.EDITABLE_FIELDS),
       repr(build_app.EDITABLE_FIELDS))

    # --- a database older than the column ---------------------------------
    # Guy's store was created before email_tags existed, and
    # `CREATE TABLE IF NOT EXISTS` would leave it that way — the next write
    # would fail with "no such column". Built by taking the column back out
    # of a real store, which is what a database from the previous version
    # is.
    old = os.path.join(scratch, "old.db")
    store.open_db(old).close()
    stripped = sqlite3.connect(old)
    stripped.execute("ALTER TABLE contacts DROP COLUMN email_tags")
    stripped.commit()
    stripped.close()
    db = store.open_db(old)
    have = {row["name"] for row in db.execute("PRAGMA table_info(contacts)")}
    ok("an existing store gains the column on open", "email_tags" in have,
       repr(sorted(have)))
    db.close()

    # --- the round trip ---------------------------------------------------
    db = store.open_db()
    store.replace_all(db, [{
        "id": "person-1", "display_name": "Two Addresses",
        "email": "work@example.com",
        "alternate_emails": ["home@example.com"],
        "email_tags": {"work@example.com": "business",
                       "home@example.com": "personal"},
    }], actor="test")
    store.set_meta(db, "version", 1)
    store.export_json(db)
    db.commit()
    written = json.load(open(os.environ["MAILROOM_CONTACTS"]))["contacts"][0]
    check("the labels survive the store and the export",
          written.get("email_tags"),
          {"work@example.com": "business", "home@example.com": "personal"})

    # --- applying an edit from the page -----------------------------------
    store.save_pending(db, "edit", "person-1", {
        "email": "new@example.com",
        "alternate_emails": ["work@example.com", "home@example.com"],
        "email_tags": {"new@example.com": "side project",
                       "work@example.com": "business",
                       "home@example.com": "personal"}})
    db.close()

    import serve                                                 # noqa: E402
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
        conn.request("POST", "/crm/apply-edits",
                     json.dumps({"confirm": True}).encode(),
                     {"Content-Type": "application/json", "Origin": "null"})
        response = conn.getresponse()
        status = response.status
        body = json.loads(response.read() or b"{}")
        conn.close()
    finally:
        httpd.shutdown()
        httpd.server_close()

    check("the edit applies", status, 200)
    ok("and is not refused as a non-editable field",
       "non-editable" not in json.dumps(body), json.dumps(body)[:300])
    applied = json.load(open(os.environ["MAILROOM_CONTACTS"]))["contacts"][0]
    check("the new primary landed", applied.get("email"), "new@example.com")
    check("the old one is an alternate now",
          sorted(applied.get("alternate_emails") or []),
          ["home@example.com", "work@example.com"])
    check("every label came with them",
          applied.get("email_tags"),
          {"new@example.com": "side project",
           "work@example.com": "business",
           "home@example.com": "personal"})

    # --- merging ----------------------------------------------------------
    merged = apply_edits.union_into(
        {"id": "a", "email": "a@example.com",
         "alternate_emails": ["shared@example.com"],
         "email_tags": {"a@example.com": "business",
                        "shared@example.com": "billing"}},
        [{"id": "b", "email": "b@example.com",
          "email_tags": {"b@example.com": "personal",
                         "shared@example.com": "newsletters"}}])
    check("the merged contact keeps every address",
          sorted([merged["email"]] + merged["alternate_emails"]),
          ["a@example.com", "b@example.com", "shared@example.com"])
    check("labels come from both sides",
          merged["email_tags"].get("b@example.com"), "personal")
    # Two names for one address is not a merge decision to invent; the
    # record being merged into keeps its own word for it.
    check("and the primary's wins a collision",
          merged["email_tags"].get("shared@example.com"), "billing")

    # A label whose address did not survive would be a growing pile of
    # references to nothing.
    dropped = apply_edits.union_into(
        {"id": "a", "email": "a@example.com",
         "email_tags": {"a@example.com": "business",
                        "gone@example.com": "stale"}}, [])
    check("a label without an address is dropped",
          dropped["email_tags"], {"a@example.com": "business"})

finally:
    shutil.rmtree(scratch, ignore_errors=True)

if failures:
    print("addresses: FAILED\n")
    for failure in failures:
        print(f"  {failure}\n")
    sys.exit(1)

print("addresses: all checks passed")
