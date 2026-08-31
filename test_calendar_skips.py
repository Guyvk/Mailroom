#!/usr/bin/env python3
"""Saying "this is not an invitation", and it staying said.

    ./venv/bin/python test_calendar_skips.py

The Calendar button is offered on a whole bucket, and a bucket is a rule,
so it lands on newsletters that merely mention a date. This is the reader
saying so.

It is a stored fact for the same reasons a bucket correction is one: it
can be read back, explained in a line and undone, and it cannot quietly
re-learn what was just corrected. So the tests are about it being a fact —
that it survives, that undoing it really removes it, and that it is kept
apart from the tables it must not be confused with.

Scratch database only; never the real store.
"""

import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="mailroom-skips-")
os.environ["MAILROOM_DB"] = os.path.join(TMP, "scratch.db")
os.environ["MAILROOM_CONTACTS"] = os.path.join(TMP, "scratch-contacts.json")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mailroom import store                              # noqa: E402

failures = []


def check(ok, label):
    print(("  ok   " if ok else "  FAIL ") + label)
    if not ok:
        failures.append(label)


db = store.open_db()

print("saying it")
store.add_calendar_skip(db, "sender", "News@Example.COM", "Weekly roundup")
skips = store.load_calendar_skips(db)
check(len(skips) == 1, "one skip stored")
check(skips[0]["match"] == "news@example.com",
      "an address is stored lowercased, so matching cannot miss on case")
check(skips[0]["scope"] == "sender", "the scope is kept")
check(skips[0]["subject"] == "Weekly roundup",
      "what was on screen is kept, so it can be explained later")

store.add_calendar_skip(db, "sender", "news@example.com", "Another one")
check(len(store.load_calendar_skips(db)) == 1,
      "saying it twice about one sender is still one fact, not two")

store.add_calendar_skip(db, "domain", "Example.com")
store.add_calendar_skip(db, "message", "AbC@MessageId")
skips = {s["scope"]: s["match"] for s in store.load_calendar_skips(db)}
check(skips["domain"] == "example.com", "a domain is lowercased too")
check(skips["message"] == "AbC@MessageId",
      "a message id is NOT lowercased — it is an identifier, not an address")

print("what it refuses")
for scope in ("bucket", "", "SENDER"):
    try:
        store.add_calendar_skip(db, scope, "x@y.com")
        check(False, f"scope {scope!r} is refused")
    except ValueError:
        check(True, f"scope {scope!r} is refused")
try:
    store.add_calendar_skip(db, "sender", "   ")
    check(False, "an empty match is refused")
except ValueError:
    check(True, "an empty match is refused")

print("undoing it")
check(store.drop_calendar_skip(db, "sender", "NEWS@example.com") == 1,
      "undo matches whatever case you type")
check(all(s["scope"] != "sender" for s in store.load_calendar_skips(db)),
      "and it is really gone")
check(store.drop_calendar_skip(db, "sender", "never@said.com") == 0,
      "undoing something never said removes nothing")

print("it is kept apart from the tables it must not join")
store.add_calendar_skip(db, "sender", "keep@example.com")
before = len(store.load_calendar_skips(db))
store.clear_pending(db)
check(len(store.load_calendar_skips(db)) == before,
      "clear_pending() does not touch it — pending is proposals about "
      "contacts and this is neither")
check(store.load_corrections(db) == [],
      "and it is not a bucket correction: saying 'not an invitation' is "
      "not saying 'this belongs in another pile'")

print("the history remembers both directions")
rows = [r["action"] for r in db.execute(
    "SELECT action FROM history WHERE action LIKE 'calendar-skip%'")]
check(any(a == "calendar-skip:sender" for a in rows), "saying it is logged")
check(any(a.endswith(":clear") for a in rows), "so is undoing it")

db.close()

if failures:
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1)
print("\ncalendar skips: all checks passed")
