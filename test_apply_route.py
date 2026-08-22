#!/usr/bin/env python3
"""Checks for applying the pending set from the page.

The Apply button moved apply_edits.py off the command line. The gate it
guards did not move: a diff you read first, a timestamped backup before
anything changes, and a refusal to remove a record without the word being
typed. This is what proves the last of those still holds when the caller
is a browser rather than a person at a prompt.

Runs against temporary files throughout — no real contact is read or
written.

    ./venv/bin/python test_apply_route.py
"""

import http.client
import json
import os
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

scratch = tempfile.mkdtemp(prefix="mailroom-apply-")
os.environ["MAILROOM_DB"] = os.path.join(scratch, "store.db")
os.environ["MAILROOM_CONTACTS"] = os.path.join(scratch, "contacts.json")

from mailroom import store                                       # noqa: E402

failures = []


def check(name, got, want):
    if got != want:
        failures.append(f"{name}\n    got:  {got!r}\n    want: {want!r}")


def ok(name, condition, detail=""):
    if not condition:
        failures.append(f"{name}{(chr(10) + '    ' + detail) if detail else ''}")


def seed():
    """A store with one real contact, and a pending set that touches it."""
    db = store.open_db()
    store.replace_all(db, [
        {"id": "existing-1", "display_name": "Existing Person",
         "email": "existing@example.com", "confirmed": False},
        {"id": "doomed-1", "display_name": "Doomed Record",
         "email": "doomed@example.com", "confirmed": False},
    ], actor="test")
    store.set_meta(db, "version", 1)
    store.export_json(db)
    db.commit()
    return db


db = seed()
store.save_pending(db, "added", "new-1", {
    "id": "new-1", "display_name": "Fresh Contact",
    "email": "fresh@example.com"})
store.save_pending(db, "edit", "existing-1", {"company": "Somewhere Ltd"})
db.close()

import serve                                                     # noqa: E402

httpd = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
port = httpd.server_address[1]
threading.Thread(target=httpd.serve_forever, daemon=True).start()


def request(payload):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
    conn.request("POST", "/crm/apply-edits", json.dumps(payload).encode(),
                 {"Content-Type": "application/json", "Origin": "null"})
    response = conn.getresponse()
    status = response.status
    try:
        data = json.loads(response.read() or b"{}")
    except ValueError:
        data = {}
    conn.close()
    return status, data


try:
    # --- preview ----------------------------------------------------------
    status, plan = request({"preview": True})
    check("a preview is returned", status, 200)
    check("it counts the addition", plan.get("counts", {}).get("added"), 1)
    check("it counts the field change", plan.get("counts", {}).get("changes"), 1)
    check("nothing needs confirming yet", plan.get("needs_confirmation"), False)
    ok("the addition is named",
       any(a["label"] == "Fresh Contact" for a in plan.get("added", [])),
       repr(plan.get("added")))
    # A preview must not have written anything.
    contacts = json.load(open(os.environ["MAILROOM_CONTACTS"]))["contacts"]
    check("a preview writes nothing", len(contacts), 2)

    # --- refusing to apply without saying so ------------------------------
    status, data = request({})
    check("an apply with no confirm is refused", status, 400)
    contacts = json.load(open(os.environ["MAILROOM_CONTACTS"]))["contacts"]
    check("and still nothing is written", len(contacts), 2)

    # --- applying additions and edits -------------------------------------
    status, data = request({"confirm": True})
    check("an apply is accepted", status, 200)
    check("it reports what it did", data.get("counts", {}).get("added"), 1)
    ok("it names the backup it took", bool(data.get("backup")), repr(data))
    ok("the backup exists",
       os.path.exists(os.path.join(
           scratch, data.get("backup", "nope"))), str(os.listdir(scratch)))

    contacts = {c["id"]: c for c in json.load(
        open(os.environ["MAILROOM_CONTACTS"]))["contacts"]}
    check("the contact was added", "new-1" in contacts, True)
    check("the field change landed",
          contacts["existing-1"].get("company"), "Somewhere Ltd")

    db = store.open_db()
    check("the pending set is cleared",
          len(store.load_pending(db)["added"]), 0)
    db.close()

    # --- removals need the word -------------------------------------------
    db = store.open_db()
    store.save_pending(db, "deleted", "doomed-1", True)
    db.close()

    status, plan = request({"preview": True})
    check("a removal shows in the preview",
          plan.get("counts", {}).get("removals"), 1)
    check("and it is flagged as needing confirmation",
          plan.get("needs_confirmation"), True)

    # This is the safeguard the command line provides with input(). If a
    # browser can get past it with an ordinary click, moving the button
    # cost something real.
    status, data = request({"confirm": True})
    check("a removal is refused on a plain confirm", status, 400)
    ok("and it says the word it wants", "delete" in data.get("error", ""),
       repr(data))

    status, data = request({"confirm": "yes"})
    check("a removal is refused on the wrong word", status, 400)

    contacts = {c["id"]: c for c in json.load(
        open(os.environ["MAILROOM_CONTACTS"]))["contacts"]}
    check("the record is still there after both refusals",
          "doomed-1" in contacts, True)

    status, data = request({"confirm": "delete"})
    check("the right word applies it", status, 200)
    check("it reports the removal", data.get("counts", {}).get("removals"), 1)

    contacts = {c["id"]: c for c in json.load(
        open(os.environ["MAILROOM_CONTACTS"]))["contacts"]}
    check("and the record is gone", "doomed-1" in contacts, False)

    # history is append-only: a removal has to be recoverable from it.
    db = store.open_db()
    rows = list(db.execute(
        "SELECT payload FROM history WHERE action = 'delete' "
        "OR action LIKE '%delete%'"))
    ok("the removal is in the history", bool(rows), "no history row")
    db.close()

    # --- nothing left ------------------------------------------------------
    status, data = request({"preview": True})
    check("an empty set says so", data.get("empty"), True)
finally:
    httpd.shutdown()

if failures:
    print(f"{len(failures)} check(s) failed:\n")
    for failure in failures:
        print(f"  {failure}\n")
    sys.exit(1)
print("apply route: all checks passed")
