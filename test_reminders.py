#!/usr/bin/env python3
"""Putting a message off, and it coming back on its own.

    ./venv/bin/python test_reminders.py

A reminder hides one message from the digest until the morning it names.
That is a small thing to store and an easy thing to get subtly wrong, so
what is checked here is what the feature promises:

  * the day you pick becomes a **morning**, in local time, with no zone
    stamped on it — a date on its own is read as UTC by every browser, and
    the hour is the whole point of "come back in the morning";
  * one message has one reminder, so pressing Remind me twice is a change
    of mind rather than two dates the page has to choose between;
  * it is its own table, kept away from `pending` — which apply_edits.py
    clears — and away from the bucket corrections it is not;
  * the route refuses a date that is not one, rather than storing
    something that will never come back.

Nothing here touches a mailbox: a reminder is a date and a message id, and
marking read still lives in mark_read.py alone. Scratch database and a
scratch contacts file throughout; the real store is never opened.
"""

import http.client
import json
import os
import sys
import tempfile
import threading
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer

TMP = tempfile.mkdtemp(prefix="mailroom-reminders-")
# Both, before anything imports the store: a test that sets only one of
# them writes into real contacts.
os.environ["MAILROOM_DB"] = os.path.join(TMP, "scratch.db")
os.environ["MAILROOM_CONTACTS"] = os.path.join(TMP, "scratch-contacts.json")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mailroom import store                                  # noqa: E402

failures = []


def check(ok, label):
    print(("  ok   " if ok else "  FAIL ") + label)
    if not ok:
        failures.append(label)


SOON = (datetime.now() + timedelta(days=9)).strftime("%Y-%m-%d")

db = store.open_db()

print("the day becomes a morning")
due = store.save_reminder(db, "<abc@example.com>", "2026-09-10",
                          subject="Hosting invoice", sender="a@b.com")
check(due == f"2026-09-10T{store.REMINDER_HOUR:02d}:00:00",
      f"a date is stored as that morning at {store.REMINDER_HOUR:02d}:00")
check(due.endswith(":00") and "+" not in due and not due.endswith("Z"),
      "and with no timezone on it — the morning meant is the local one")
check(store.REMINDER_HOUR < 8,
      "the hour is before the day's first fetch, so it is back when the "
      "morning's mail arrives")

rows = store.load_reminders(db)
check(len(rows) == 1, "one reminder stored")
check(rows[0]["date"] == "2026-09-10",
      "the day picked is kept beside the morning it became")
check(rows[0]["subject"] == "Hosting invoice" and rows[0]["sender"] == "a@b.com",
      "the subject and sender are kept, so the list reads even for a "
      "message the archive has aged past")

print("one message, one reminder")
store.save_reminder(db, "<abc@example.com>", "2026-09-20")
rows = store.load_reminders(db)
check(len(rows) == 1, "pressing Remind me again is a change of mind, not a "
                      "second date")
check(rows[0]["date"] == "2026-09-20", "and the newer date is the one kept")

print("what it refuses")
for bad in ("10/09/2026", "2026-13-01", "tomorrow", ""):
    try:
        store.save_reminder(db, "<x@y>", bad)
        check(False, f"date {bad!r} is refused")
    except ValueError:
        check(True, f"date {bad!r} is refused")
try:
    store.save_reminder(db, "   ", "2026-09-10")
    check(False, "a reminder with no message is refused")
except ValueError:
    check(True, "a reminder with no message is refused")

print("bringing it back")
check(store.drop_reminder(db, "<abc@example.com>") == 1, "one row removed")
check(store.load_reminders(db) == [], "and it is really gone")
check(store.drop_reminder(db, "<never@said>") == 0,
      "clearing one that was never set changes nothing")

print("it is kept apart from the tables it must not join")
store.save_reminder(db, "<keep@example.com>", "2026-09-10")
store.save_pending(db, "edit", "contact-1", {"company": "Somewhere"})
store.clear_pending(db)
check(len(store.load_reminders(db)) == 1,
      "apply_edits.py clearing the pending set leaves reminders alone")
check(store.load_pending(db).get("edit") in (None, {}, []),
      "and the pending set really was cleared")
check([r for r in db.execute("SELECT * FROM bucket_corrections")] == [],
      "a reminder is not a bucket correction — 'later' says nothing about "
      "which pile it belongs in")

print("the history remembers both directions")
actions = [r["action"] for r in db.execute(
    "SELECT action FROM history ORDER BY seq")]
check("reminder" in actions, "setting one is recorded")
check("reminder:clear" in actions, "so is clearing one")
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
    status, data = call("POST", "/mail/remind",
                        {"id": "<route@example.com>", "date": SOON,
                         "subject": "Ticket confirmation",
                         "sender": "tickets@example.com"})
    check(status == 200 and data.get("ok"), "the route stores one")
    ids = [r["message_id"] for r in data.get("reminders", [])]
    check("<route@example.com>" in ids,
          "and answers with the whole list, so the page never has to guess")

    status, data = call("POST", "/mail/remind",
                        {"id": "<route@example.com>", "date": "next tuesday"})
    check(status == 400, "a date that is not one is a 400")
    check("YYYY-MM-DD" in str(data.get("error", "")),
          "and says what a date looks like, rather than quoting strptime")

    status, data = call("POST", "/mail/remind", {"date": SOON})
    check(status == 400, "a reminder with no message is a 400")

    status, data = call("GET", "/mail/reminders")
    check(status == 200 and len(data.get("reminders", [])) == 2,
          "the list route answers with what is stored")
    check(bool(data.get("now")),
          "with the server's own clock, so the page decides 'not yet' "
          "against the clock the dates were written by")

    status, data = call("POST", "/mail/remind",
                        {"id": "<route@example.com>", "clear": True})
    check(status == 200, "clear: true is accepted")
    ids = [r["message_id"] for r in data.get("reminders", [])]
    check("<route@example.com>" not in ids, "and the message is back")
finally:
    httpd.shutdown()

if failures:
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1)
print("\nreminders: all checks passed")
