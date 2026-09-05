#!/usr/bin/env python3
"""The Sent list reads the journal, and the x hides without deleting.

    ./venv/bin/python test_sent_list.py

The list in Settings is the answer to "did that actually go?", which
before it had only the thirty-second countdown toast. Two things have to
stay true or it is worse than nothing:

  * a queued reply has not gone yet and is not on it, and one you pulled
    back with Undo is not either — you cancelled that on purpose, and a
    line for it would be noise;
  * a send that FAILED is on it, marked as failed. It was written to the
    journal and then filtered out of the only screen that showed it, so
    the single durable record of a failure never reached a reader — the
    mail did not go and nothing anywhere said so (2026-09-05);
  * a send that went but could not be filed into the account's Sent
    folder says so too, because "did that go?" and "will I find it in my
    mail app?" are two questions and this list is where both are asked;
  * the x hides a line and deletes nothing. outbox.json is the only
    record that mail left this machine, and it is also what makes Undo
    put back the row that was there rather than invent one.

Runs against a scratch journal in a temp directory, never data/.
"""

import json
import os
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import serve

failures = []


def check(ok, label):
    print(("  ok   " if ok else "  FAIL ") + label)
    if not ok:
        failures.append(label)


def stamp(days_ago):
    return (datetime.now(timezone.utc)
            - timedelta(days=days_ago)).isoformat(timespec="seconds")


# A journal with one of everything, so the filter is exercised rather than
# assumed: a fresh send, an old one, a queued one, a cancelled one, a
# failed one, and one already hidden.
JOURNAL = [
    {"id": "aaa", "status": "queued", "to": ["q@example.com"],
     "subject": "Re: queued", "account": "personal",
     "from": "you@example.com", "at": stamp(0)},
    {"id": "aaa", "status": "sent", "to": ["q@example.com"],
     "subject": "Re: queued", "account": "personal",
     "from": "you@example.com", "at": stamp(0)},
    {"id": "bbb", "status": "sent", "to": ["old@example.com"],
     "subject": "Re: too old", "account": "personal",
     "from": "you@example.com", "at": stamp(9)},
    {"id": "ccc", "status": "queued", "to": ["never@example.com"],
     "subject": "Re: never went", "account": "personal",
     "from": "you@example.com", "at": stamp(1)},
    {"id": "ccc", "status": "cancelled", "at": stamp(1)},
    {"id": "ddd", "status": "failed", "to": ["bounce@example.com"],
     "subject": "Re: refused", "account": "personal",
     "from": "you@example.com", "at": stamp(1), "error": "nope"},
    {"id": "eee", "status": "sent", "to": ["hidden@example.com"],
     "subject": "Re: already put away", "account": "personal",
     "from": "you@example.com", "at": stamp(2), "hidden": True},
    # No "from": written before the address was journalled. It must still
    # name the mailbox, resolved from the roster.
    {"id": "fff", "status": "sent", "to": ["older@example.com"],
     "subject": "Re: no from field", "account": "personal",
     "at": stamp(3)},
]

tmp = tempfile.mkdtemp(prefix="mailroom-sent-")
serve.OUTBOX_FILE = os.path.join(tmp, "data", "outbox.json")
os.makedirs(os.path.dirname(serve.OUTBOX_FILE))
with open(serve.OUTBOX_FILE, "w", encoding="utf-8") as handle:
    json.dump(JOURNAL, handle)

httpd = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
PORT = httpd.server_address[1]
threading.Thread(target=httpd.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{PORT}"


def call(path, body=None):
    """(status, parsed JSON) for one request."""
    request = Request(BASE + path)
    if body is not None:
        request.data = json.dumps(body).encode()
        request.add_header("Content-Type", "application/json")
    try:
        with urlopen(request, timeout=10) as response:
            return response.status, json.load(response)
    except HTTPError as exc:
        return exc.code, json.load(exc)


print("what the list shows")
status, answer = call("/mail/sent")
check(status == 200 and answer.get("ok"), "GET /mail/sent answers 200")
check(answer.get("days") == 7, "the window is seven days")
ids = [row["id"] for row in answer["sent"]]
check(ids == ["aaa", "ddd", "fff"],
      f"sends and failures inside the window, newest first: {ids}")

by_id = {row["id"]: row for row in answer["sent"]}
check(by_id["aaa"]["subject"] == "Re: queued", "the subject is on the line")
check(by_id["aaa"]["to"] == ["q@example.com"], "the recipient is on the line")
check(by_id["aaa"]["from"] == "you@example.com", "the sender is on the line")
check(by_id["fff"]["from"] == "guyvankool@gmail.com",
      "a row with no from field resolves the address from the roster")
check("body" not in json.dumps(answer) and "text" not in by_id["aaa"],
      "no message body is anywhere in the answer")
check(by_id["aaa"]["status"] == "sent", "a send says it was sent")
check(by_id["ddd"]["status"] == "failed", "a failure is on the list, as failed")
check(by_id["ddd"].get("error"), "and it carries the reason it failed")
check("ccc" not in by_id,
      "a reply you pulled back yourself is still not listed")

print("the x, and the undo")
status, answer = call("/mail/sent/hide", {"id": "aaa", "hidden": True})
check(status == 200 and answer.get("hidden") is True, "hiding answers 200")
check([r["id"] for r in call("/mail/sent")[1]["sent"]] == ["ddd", "fff"],
      "the hidden line is gone from the list")

log = json.load(open(serve.OUTBOX_FILE, encoding="utf-8"))
check(len(log) == len(JOURNAL), "nothing was deleted from the journal")
check(sum(1 for e in log if e["id"] == "aaa" and e.get("hidden")) == 2,
      "both rows of that send carry the flag")

status, answer = call("/mail/sent/hide", {"id": "aaa", "hidden": False})
check(status == 200 and answer.get("hidden") is False, "undo answers 200")
check([r["id"] for r in call("/mail/sent")[1]["sent"]] == ["aaa", "ddd", "fff"],
      "undo puts the line back where it was")

print("what it refuses")
check(call("/mail/sent/hide", {"hidden": True})[0] == 400, "no id is a 400")
check(call("/mail/sent/hide", {"id": "aaa"})[0] == 400,
      "a missing hidden flag is a 400")
check(call("/mail/sent/hide", {"id": "aaa", "hidden": "yes"})[0] == 400,
      "a non-boolean hidden flag is a 400")
check(call("/mail/sent/hide", {"id": "nope", "hidden": True})[0] == 404,
      "an unknown id is a 404")

print("the journal survives being unreadable")
with open(serve.OUTBOX_FILE, "w", encoding="utf-8") as handle:
    handle.write("{not json")
status, answer = call("/mail/sent")
check(status == 200 and answer["sent"] == [],
      "an unreadable journal is an empty list, not a 500")

print("send now: skipping the rest of the undo window")
# A stub in place of a real delivery: this is about the queue and the
# timer, not about a mailbox. queue_send is what Send it already built.
sent = []
serve.deliver = lambda original, account, text, cc=None, html=False: (
    sent.append(text) or {"sent_id": "x", "to": ["a@b.com"], "cc": [],
                          "subject": "s", "account": "k", "from": "f@g.com",
                          "at": "now"})
original = {"subject": "Hi", "from": [{"email": "a@b.com"}],
            "message_id": "m1"}
account = {"key": "k", "address": "f@g.com", "route": "gmail"}

serve.SEND_DELAY = 3600          # long enough that only the button can fire
queued = serve.queue_send(original, account, "hello")
check(sent == [], "queued and not yet sent")
check(serve.send_now(queued["queued_id"]) is True, "send now fires it")
check(sent == ["hello"], "and it actually went")
check(serve.send_now(queued["queued_id"]) is False,
      "a second press finds nothing — it cannot send twice")

again = serve.queue_send(original, account, "second")
check(serve.cancel_send(again["queued_id"]) is True, "undo still works")
check(serve.send_now(again["queued_id"]) is False,
      "send now cannot resurrect one that was pulled back")
check(sent == ["hello"], "and nothing further was sent")
check(serve.send_now("no-such-id") is False, "an unknown id is not a send")

httpd.shutdown()

if failures:
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1)
print("\nsent list: all checks passed")
