#!/usr/bin/env python3
"""The CRM save split: an edit to a contact that exists is stored now.

    ./venv/bin/python test_save_split.py

Decided 2026-09-11. What is checked:

  * store.apply_edit changes only EDITABLE fields, through FIELD_MAP,
    logs every changed field, stamps confirmed_at once, refuses a contact
    it does not have and a field the page cannot edit, and re-exports
    contacts.json;
  * /crm/save applies an `edit` straight through and answers with the
    record, parks `added` / `deleted` / `merge` in pending as before, and
    drops any pending edit the write supersedes;
  * apply_edits.py's allowlist is the store's.

Scratch database, scratch contacts file, scratch attachments.
"""

import http.client
import json
import os
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer

TMP = tempfile.mkdtemp(prefix="mailroom-split-")
os.environ["MAILROOM_DB"] = os.path.join(TMP, "scratch.db")
os.environ["MAILROOM_CONTACTS"] = os.path.join(TMP, "contacts.json")
os.environ["MAILROOM_ATTACH"] = os.path.join(TMP, "att")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mailroom import store                                  # noqa: E402
import apply_edits                                          # noqa: E402

failures = []


def check(ok, label):
    print(("  ok   " if ok else "  FAIL ") + label)
    if not ok:
        failures.append(label)


db = store.open_db()
store.put_contact(db, {"id": "c-1", "display_name": "Ada", "email": "a@x.y",
                       "company": "Old Co", "discipline": "pr_co",
                       "confirmed": False, "unconfirmed_candidates": [
                           {"email": "b@x.y"}]})
db.commit()

print("applying an edit")
contact, changed = store.apply_edit(db, "c-1", {"company": "New Co",
                                                "discipline": "PR.co"})
check(contact["company"] == "New Co" and contact["discipline"] == "PR.co",
      "the fields change")
check(changed == ["company", "discipline"], "and it says which")
check(store.get_contact(db, "c-1")["company"] == "New Co", "it is in the store")
with open(os.environ["MAILROOM_CONTACTS"], encoding="utf-8") as handle:
    exported = json.load(handle)
check(any(c["id"] == "c-1" and c["company"] == "New Co"
          for c in exported["contacts"]), "and contacts.json is re-exported")
contact, changed = store.apply_edit(db, "c-1", {"company": "New Co"})
check(changed == [], "the same value again is not a change")
contact, changed = store.apply_edit(db, "c-1", {"candidates": []})
check(contact.get("unconfirmed_candidates") == [] and changed == [
    "unconfirmed_candidates"], "the page's name is mapped to the store's")
contact, changed = store.apply_edit(db, "c-1", {"confirmed": True})
check(bool(contact.get("confirmed_at")), "confirming stamps when")
stamp = contact["confirmed_at"]
contact, changed = store.apply_edit(db, "c-1", {"notes": "x"})
check(contact["confirmed_at"] == stamp, "and the stamp is not moved by later edits")

print("what it refuses")
for cid, fields, label in (("c-9", {"notes": "x"}, "a contact it does not have"),
                           ("c-1", {"id": "c-2"}, "a field the page cannot edit"),
                           ("c-1", ["notes"], "fields that are not an object")):
    try:
        store.apply_edit(db, cid, fields)
        check(False, f"{label} is refused")
    except (KeyError, ValueError):
        check(True, f"{label} is refused")

print("the history")
rows = [json.loads(r["payload"]) for r in db.execute(
    "SELECT payload FROM history WHERE action = 'edit'")]
check(any("company" in r and r["company"]["from"] == "Old Co" for r in rows),
      "each changed field is recorded with what it was")

print("one allowlist")
check(apply_edits.EDITABLE is store.EDITABLE and
      apply_edits.FIELD_MAP is store.FIELD_MAP,
      "apply_edits.py uses the store's")
db.close()

print("over the route")
import serve                                               # noqa: E402

httpd = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
port = httpd.server_address[1]
threading.Thread(target=httpd.serve_forever, daemon=True).start()


def call(method, path, payload=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    body = json.dumps(payload).encode() if payload is not None else None
    conn.request(method, path, body,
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
    db = store.open_db()
    store.save_pending(db, "edit", "c-1", {"notes": "parked before the split"})
    db.close()
    status, data = call("POST", "/crm/save", {"changes": [
        {"kind": "edit", "key": "c-1", "payload": {"notes": "now"}},
        {"kind": "added", "key": "hand-1", "payload": {"id": "hand-1",
                                                       "display_name": "New"}},
        {"kind": "deleted", "key": "c-3", "payload": True}]})
    check(status == 200 and data.get("saved") == 3, "a mixed batch is accepted")
    got = (data.get("stored") or [{}])[0]
    check(got.get("id") == "c-1" and got["contact"]["notes"] == "now"
          and got["changed"] == ["notes"],
          "the edit comes back as the stored record, with what changed")
    db = store.open_db()
    pending = store.load_pending(db)
    check(store.get_contact(db, "c-1")["notes"] == "now", "and it is in the store")
    check("c-1" not in (pending.get("edits") or {}),
          "the edit parked before the split is dropped, superseded")
    check("hand-1" in {c.get("id") for c in pending.get("added") or []}
          and "c-3" in (pending.get("deleted") or []),
          "added and deleted still wait in pending for Apply")
    db.close()

    status, data = call("POST", "/crm/save", {"changes": [
        {"kind": "edit", "key": "c-404", "payload": {"notes": "x"}}]})
    check(status == 400, "an edit to a contact the store lacks is a 400")
    status, data = call("POST", "/crm/save", {"changes": [
        {"kind": "edit", "key": "c-1", "payload": {"id": "hijack"}}]})
    check(status == 400, "an edit to a field the page cannot edit is a 400")
    status, data = call("POST", "/crm/save", {"changes": [
        {"kind": "edit", "key": "c-1", "clear": True}]})
    check(status == 200 and store.open_db().execute(
        "SELECT notes FROM contacts WHERE id='c-1'").fetchone()[0] == "now",
        "a clear on an edit drops nothing from the contact")
finally:
    httpd.shutdown()

if failures:
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1)
print("\nsave split: all checks passed")
