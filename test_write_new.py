#!/usr/bin/env python3
"""Write, on an opportunity: a new message to one contact.

    ./venv/bin/python test_write_new.py

Asked for 2026-10-19, the first send that is not a reply. What must hold:

  * the recipient is the contact's primary email as the STORE holds it —
    the page names a contact, never an address, and the address the page
    showed must match or nothing is sent;
  * exactly one recipient, no Cc, no threading headers;
  * confirm:true, an account from the roster, a subject and a body are all
    required;
  * it queues like a reply: journalled, cancellable, Send now.

Scratch database, scratch contacts file, scratch journal. Nothing is sent:
deliver_new and preflight are stubbed.
"""

import json
import os
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

TMP = tempfile.mkdtemp(prefix="mailroom-write-")
os.environ["MAILROOM_DB"] = os.path.join(TMP, "scratch.db")
os.environ["MAILROOM_CONTACTS"] = os.path.join(TMP, "contacts.json")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mailroom import send_mail, store                       # noqa: E402
import serve                                                # noqa: E402

failures = []


def check(ok, label):
    print(("  ok   " if ok else "  FAIL ") + label)
    if not ok:
        failures.append(label)


print("build_message")
message = send_mail.build_message("ada@example.com", "  Catching  up ",
                                  "Hello [site](https://x.nl)", "Guy",
                                  "guy@x.nl", html=True)
check(message["To"] == "ada@example.com", "one recipient")
check(message["Cc"] is None and message["Bcc"] is None, "no cc, no bcc")
check(message["In-Reply-To"] is None and message["References"] is None,
      "no threading headers: it is not a reply")
check(message["Subject"] == "Catching up", "the subject as written, tidied")
check(message.is_multipart(), "a link with html on gives an HTML part")
plain = send_mail.build_message("ada@example.com", "s", "no links", "",
                                "guy@x.nl", html=True)
check(not plain.is_multipart(), "no link means no second part")
for bad in ["a@x.nl, b@x.nl", "Ada <a@x.nl>", "", "nope"]:
    try:
        send_mail.build_message(bad, "s", "b", "", "guy@x.nl")
        check(False, f"refuses {bad!r}")
    except send_mail.SendError:
        check(True, f"refuses {bad!r}")
welcome = send_mail.build_welcome("ada@example.com", "", "Hi", "", "g@x.nl")
check(welcome["Subject"] == "Hello", "the welcome still falls back to Hello")

db = store.open_db()
store.put_contact(db, {"id": "c-1", "display_name": "Ada",
                       "email": "Ada@Example.com"})
store.put_contact(db, {"id": "c-2", "display_name": "No Mail", "email": ""})
db.commit()
db.close()

print("contact_address")
check(serve.contact_address("c-1") == "Ada@Example.com",
      "the primary email, from the store")
for cid, label in [("c-2", "a contact with no email"),
                   ("nobody", "a contact not in the store")]:
    try:
        serve.contact_address(cid)
        check(False, f"refuses {label}")
    except send_mail.SendError:
        check(True, f"refuses {label}")

serve.OUTBOX_FILE = os.path.join(TMP, "data", "outbox.json")
serve.SEND_DELAY = 3600          # only the button can fire it
serve.preflight = lambda account: None
SENT = []
serve.deliver_new = lambda to, account, subject, text, html=False: (
    SENT.append((to, account["key"], subject, text, html)) or {"filed": True})

httpd = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
BASE = f"http://127.0.0.1:{httpd.server_address[1]}"
threading.Thread(target=httpd.serve_forever, daemon=True).start()


def call(path, body):
    request = Request(BASE + path, data=json.dumps(body).encode(),
                      headers={"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=10) as response:
            return response.status, json.load(response)
    except HTTPError as exc:
        return exc.code, json.load(exc)


GOOD = {"contact_id": "c-1", "account": "personal", "to": "ada@example.com",
        "subject": "Catching up", "body": "Hi Ada", "confirm": True}

print("what the route refuses")
for change, code, label in [
        ({"confirm": None}, 400, "no confirm:true"),
        ({"subject": "  "}, 400, "no subject"),
        ({"body": ""}, 400, "no body"),
        ({"to": "someone@else.com"}, 409,
         "an address that is not the contact's"),
        ({"to": None}, 409, "no address shown at all"),
        ({"contact_id": "nobody"}, 404, "a contact not in the store"),
        ({"contact_id": "c-2"}, 404, "a contact with no email"),
        ({"account": "nosuch"}, 400, "an account not in the roster")]:
    status, answer = call("/mail/write", dict(GOOD, **change))
    check(status == code and not answer.get("ok"),
          f"{label} → {code} (got {status})")
check(SENT == [] and not os.path.exists(serve.OUTBOX_FILE),
      "nothing refused was queued or journalled")

print("what it sends")
status, answer = call("/mail/write", dict(GOOD, cc=["x@evil.com"],
                                          html=True))
check(status == 200 and answer.get("ok"), "a good one is queued")
check(answer["to"] == ["Ada@Example.com"],
      "to the store's address, as the store spells it")
check(answer["cc"] == [], "a cc in the body is ignored, not sent")
check(answer["subject"] == "Catching up", "with the subject written")
with open(serve.OUTBOX_FILE, encoding="utf-8") as handle:
    log = json.load(handle)
check(log[-1]["status"] == "queued" and "Hi Ada" not in json.dumps(log),
      "journalled as queued, without a word of the body")
check(serve.send_now(answer["queued_id"]) is True, "Send now fires it")
check(SENT == [("Ada@Example.com", "personal", "Catching up", "Hi Ada",
                True)], "delivered once, to the contact, from the pick")
with open(serve.OUTBOX_FILE, encoding="utf-8") as handle:
    check(json.load(handle)[-1]["status"] == "sent", "journalled as sent")

again = call("/mail/write", GOOD)[1]
check(serve.cancel_send(again["queued_id"]) is True, "Undo stops one")
check(len(SENT) == 1, "and it did not go")

httpd.shutdown()
print()
print("FAILED: " + ", ".join(failures) if failures else "all passed")
sys.exit(1 if failures else 0)
