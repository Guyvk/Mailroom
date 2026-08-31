#!/usr/bin/env python3
"""A mark that did not land is found again, and a fresh press is not.

    ./venv/bin/python test_unmarked.py

Handled is pressed once. When the write fails — no token yet, the server
down, the endpoint unreachable — nothing ever tried again: the only report
was a toast gone in thirty seconds, and two messages sat unread from 19
August until they were found by hand on the 31st.

/mail/unmarked is what finds them. The rule that makes it safe rather than
noisy is the timestamp: `unread` in the archive is only as fresh as the
last fetch, so a message handled SINCE that fetch is expected to still
read unread and must not be re-sent. Only one handled BEFORE it, and still
unread in it, is a write that genuinely missed.

Runs against a scratch archive and a scratch database. Nothing here reads
data/messages.json or the real store.
"""

import json
import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="mailroom-unmarked-")
# Both, before anything imports the store: a test that sets only one of
# them writes into real contacts.
os.environ["MAILROOM_DB"] = os.path.join(TMP, "scratch.db")
os.environ["MAILROOM_CONTACTS"] = os.path.join(TMP, "scratch-contacts.json")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import serve                                            # noqa: E402
from mailroom import store                              # noqa: E402

failures = []


def check(ok, label):
    print(("  ok   " if ok else "  FAIL ") + label)
    if not ok:
        failures.append(label)


FETCHED = "2026-08-31T07:00:00+00:00"
BEFORE = "2026-08-30T09:00:00+00:00"     # handled before that fetch
AFTER = "2026-08-31T11:45:00+00:00"      # handled since that fetch


def message(mid, unread, direction="inbox"):
    return {"message_id": mid, "subject": mid, "unread": unread,
            "direction": "inbox",
            "seen_in": [{"account_key": "personal", "direction": direction,
                         "source_id": "g-" + mid}]}


ARCHIVE = {"fetched_at": FETCHED, "messages": [
    # The one that matters: handled before the fetch, still unread in it.
    message("missed", True),
    # Handled before the fetch and read in it — the write landed.
    message("landed", False),
    # Handled since the fetch. Still unread here because the snapshot is
    # older than the press, NOT because anything failed.
    message("just-pressed", True),
    # Unread and never handled at all. Ordinary mail.
    message("untouched", True),
    # Handled, unread, but only ever seen in a sent folder: there is no
    # inbox copy to mark.
    message("sent-only", True, direction="sent"),
]}

serve.MESSAGES_FILE = os.path.join(TMP, "messages.json")
with open(serve.MESSAGES_FILE, "w", encoding="utf-8") as handle:
    json.dump(ARCHIVE, handle)

db = store.open_db()
for key, when in [("missed", BEFORE), ("landed", BEFORE),
                  ("just-pressed", AFTER), ("sent-only", BEFORE)]:
    db.execute("INSERT INTO pending (kind, key, payload, updated_at) "
               "VALUES ('handled', ?, 'true', ?)", (key, when))
db.commit()
db.close()

print("which messages need marking again")
found = serve.unmarked_handled()
check(found == ["missed"], f"only the write that missed: {found}")
check("just-pressed" not in found,
      "a press since the last fetch is not re-sent (the snapshot is old)")
check("landed" not in found, "a message the mailbox says is read is left alone")
check("untouched" not in found, "unread mail that was never handled is not ours")
check("sent-only" not in found, "no inbox copy means nothing to mark")

print("when it cannot answer")
with open(serve.MESSAGES_FILE, "w", encoding="utf-8") as handle:
    handle.write("{not json")
try:
    serve.unmarked_handled()
    check(False, "an unreadable archive raises MarkError")
except serve.mark_read.MarkError:
    check(True, "an unreadable archive raises MarkError")

with open(serve.MESSAGES_FILE, "w", encoding="utf-8") as handle:
    json.dump({"messages": ARCHIVE["messages"]}, handle)   # no fetched_at
check(serve.unmarked_handled() == [],
      "an archive with no fetch time claims nothing rather than everything")

if failures:
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1)
print("\nunmarked: all checks passed")
