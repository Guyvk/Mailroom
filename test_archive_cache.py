#!/usr/bin/env python3
"""The send path must not re-read 56 MB, and must not serve stale mail.

    ./venv/bin/python test_archive_cache.py

data/messages.json is 56 MB and json.load of it costs well over a second.
That was paid on every send and every Handled press, before the reply was
even queued — so pressing Send looked for several seconds like nothing had
happened. The headers are cached instead.

A cache on the one path that chooses who receives mail has to be right
about staleness, so that is most of what is tested here: a fetch landing
must invalidate it, and the second read must be the same object rather
than a fresh parse.
"""

import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import serve                                            # noqa: E402

failures = []


def check(ok, label):
    print(("  ok   " if ok else "  FAIL ") + label)
    if not ok:
        failures.append(label)


def message(mid, direction="inbox", **extra):
    record = {"message_id": mid, "direction": direction,
              "subject": "S " + mid, "unread": True,
              "from": [{"name": "A", "email": "a@b.com"}],
              "cc": [{"name": "C", "email": "c@d.com"}],
              "body_text": "x" * 5000,          # the bulk, and not wanted
              "seen_in": [{"account_key": "personal", "direction": direction,
                           "source_id": "g-" + mid}]}
    record.update(extra)
    return record


TMP = tempfile.mkdtemp(prefix="mailroom-cache-")
serve.MESSAGES_FILE = os.path.join(TMP, "messages.json")


def write(messages, fetched_at="2026-08-31T07:00:00+00:00"):
    with open(serve.MESSAGES_FILE, "w", encoding="utf-8") as handle:
        json.dump({"fetched_at": fetched_at, "messages": messages}, handle)
    # mtime has nanosecond resolution here, but be explicit rather than
    # depend on the test running slower than the clock.
    time.sleep(0.01)


serve._ARCHIVE.update(stamp=None, by_id={}, messages=[], fetched_at=None)

print("what it holds")
write([message("a"), message("b")])
by_id, messages, fetched = serve.archive_headers()
check(sorted(by_id) == ["a", "b"], "every message is indexed by id")
check(fetched == "2026-08-31T07:00:00+00:00", "fetched_at comes back")
check("body_text" not in by_id["a"],
      "the body is left out — it is all of the size and none of the use")
for field in ("from", "cc", "subject", "seen_in", "direction", "unread"):
    check(field in by_id["a"], f"{field} is kept — the send path needs it")

print("it really is cached")
first, _, _ = serve.archive_headers()
second, _, _ = serve.archive_headers()
check(first is second, "a second read returns the same object, not a reparse")

print("and it goes stale the moment the archive does")
write([message("a"), message("b"), message("c")])
by_id, _, _ = serve.archive_headers()
check(sorted(by_id) == ["a", "b", "c"],
      "a fetch landing is picked up — no send answers from old mail")

write([message("a")], fetched_at="2026-08-31T13:00:00+00:00")
by_id, _, fetched = serve.archive_headers()
check(sorted(by_id) == ["a"], "a message that has gone is gone")
check(fetched == "2026-08-31T13:00:00+00:00", "the new fetch time is picked up")

print("the inbox copy is the one a reply answers")
write([message("dup", direction="sent"), message("dup", direction="inbox")])
by_id, _, _ = serve.archive_headers()
check(by_id["dup"]["direction"] == "inbox",
      "an id held twice resolves to the inbox copy, not the sent one")
write([message("dup", direction="inbox"), message("dup", direction="sent")])
by_id, _, _ = serve.archive_headers()
check(by_id["dup"]["direction"] == "inbox",
      "and does so whichever order they appear in")

print("when the file is unusable")
with open(serve.MESSAGES_FILE, "w", encoding="utf-8") as handle:
    handle.write("{not json")
try:
    serve.archive_headers()
    check(False, "an unreadable archive raises rather than serving stale")
except serve.mark_read.MarkError:
    check(True, "an unreadable archive raises rather than serving stale")

print("priming never raises")
check(serve.warm_archive().join(5) is None, "warm_archive returns quietly")

if failures:
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1)
print("\narchive cache: all checks passed")
