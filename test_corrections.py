#!/usr/bin/env python3
"""Checks for bucket corrections and the credentials form.

Both are new writes, and both are the kind where a quiet mistake is
expensive: a correction that does not survive an apply_edits run is a
classifier that forgets, and a credentials route that hands a password
back is a leak. Everything here runs against temporary files — no real
mailbox, no real .env, no real contact.

    ./venv/bin/python test_corrections.py
"""

import http.client
import json
import os
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

scratch = tempfile.mkdtemp(prefix="mailroom-corrections-")
os.environ["MAILROOM_DB"] = os.path.join(scratch, "store.db")
os.environ["MAILROOM_CONTACTS"] = os.path.join(scratch, "contacts.json")

from mailroom import classify, envfile, store                    # noqa: E402

failures = []


def check(name, got, want):
    if got != want:
        failures.append(f"{name}\n    got:  {got!r}\n    want: {want!r}")


def ok(name, condition, detail=""):
    if not condition:
        failures.append(f"{name}{(chr(10) + '    ' + detail) if detail else ''}")


def message(address, subject="Hello", message_id="<m1@example.com>",
            snippet=""):
    return {"message_id": message_id, "subject": subject, "snippet": snippet,
            "from": [{"name": "", "email": address}]}


# --- the store ------------------------------------------------------------

db = store.open_db()

store.save_correction(db, "sender", "News@Example.COM", "music",
                      was="reading", subject="New release")
rows = store.load_corrections(db)
check("one correction is stored", len(rows), 1)
check("an address is normalised on the way in", rows[0]["match"],
      "news@example.com")
check("it keeps what it replaced", rows[0]["was"], "reading")

# Correcting the same thing twice is a change of mind, not a second
# opinion: two rows would leave the classifier picking between them.
store.save_correction(db, "sender", "news@example.com", "events")
rows = store.load_corrections(db)
check("correcting the same sender replaces the row", len(rows), 1)
check("the newer answer is the one kept", rows[0]["bucket"], "events")

store.save_correction(db, "message", "<m1@example.com>", "money")
store.save_correction(db, "domain", "example.com", "product")
check("each scope is its own row", len(store.load_corrections(db)), 3)

try:
    store.save_correction(db, "everything", "x", "money")
    failures.append("save_correction should refuse an unknown scope")
except ValueError:
    pass

try:
    store.save_correction(db, "sender", "   ", "money")
    failures.append("save_correction should refuse an empty match")
except ValueError:
    pass

# The whole point of the table: apply_edits.py clears proposals, and a
# correction is not a proposal. It has to still be there afterwards.
store.save_pending(db, "edit", "someone-1234", {"notes": "hi"})
store.clear_pending(db)
check("a correction survives apply_edits clearing the pending set",
      len(store.load_corrections(db)), 3)

check("history records the correction", db.execute(
    "SELECT count(*) FROM history WHERE action LIKE 'correction:%'"
).fetchone()[0], 4)

removed = store.drop_correction(db, "domain", "EXAMPLE.COM")
check("dropping normalises the match too", removed, 1)
check("and the row is gone", len(store.load_corrections(db)), 2)
check("history keeps the fact that it existed", db.execute(
    "SELECT count(*) FROM history WHERE action LIKE 'correction:%:clear'"
).fetchone()[0], 1)


# --- the classifier -------------------------------------------------------

classify.set_correspondents({})
classify.set_corrections([])

# A newsletter domain, so the rules have a confident answer to override.
ordinary = message("hello@substack.com", "Weekly reading")
check("without a correction the rules decide",
      classify.classify(ordinary)[0], "reading")

classify.set_corrections([
    {"scope": "domain", "match": "substack.com", "bucket": "music"},
])
check("a domain correction beats a content rule",
      classify.classify(ordinary)[0], "music")

classify.set_corrections([
    {"scope": "domain", "match": "substack.com", "bucket": "music"},
    {"scope": "sender", "match": "hello@substack.com", "bucket": "events"},
])
check("a sender correction beats a domain one",
      classify.classify(ordinary)[0], "events")

classify.set_corrections([
    {"scope": "domain", "match": "substack.com", "bucket": "music"},
    {"scope": "sender", "match": "hello@substack.com", "bucket": "events"},
    {"scope": "message", "match": "<m1@example.com>", "bucket": "money"},
])
check("a message correction beats both",
      classify.classify(ordinary)[0], "money")
check("and it says so in the reason",
      classify.classify(ordinary)[1], "you filed this message here")

# A correction outranks the hand-kept live-thread list too. That list is
# the strongest rule in the file, and it is still a rule.
classify.PEOPLE = {"friend@example.com": "a thread"}
classify.set_corrections([
    {"scope": "sender", "match": "friend@example.com", "bucket": "reading"},
])
check("a correction outranks even the live-thread list",
      classify.classify(message("friend@example.com",
                                message_id="<m9@x>"))[0], "reading")
classify.PEOPLE = {}

# Rubbish in the table must not take the classifier down with it.
classify.set_corrections([{"scope": "nonsense", "match": "x", "bucket": "y"},
                          {"scope": "sender", "match": "", "bucket": "money"},
                          {"scope": "sender", "match": "a@b.com"}])
check("malformed rows are ignored rather than raising",
      classify.classify(message("a@b.com", "Weekly reading",
                                "<m2@x>"))[0], "unsorted")
classify.set_corrections([])


# --- the .env editor ------------------------------------------------------

env_path = os.path.join(scratch, ".env")
with open(env_path, "w", encoding="utf-8") as handle:
    handle.write("# a comment worth keeping\n"
                 "MAILROOM_IMAP_BUSINESS_HOST=old.example.com\n"
                 "\n"
                 "# another one\n"
                 "ANTHROPIC_API_KEY=sk-not-a-real-key\n")

envfile.update({"MAILROOM_IMAP_BUSINESS_HOST": "imap.example.com"},
               path=env_path)
text = open(env_path, encoding="utf-8").read()
ok("the comment survives an edit", "# a comment worth keeping" in text, text)
ok("the other comment survives too", "# another one" in text, text)
ok("the new value is written", "MAILROOM_IMAP_BUSINESS_HOST=imap.example.com"
   in text, text)
ok("the old value is gone", "old.example.com" not in text, text)
ok("an untouched key is untouched",
   "ANTHROPIC_API_KEY=sk-not-a-real-key" in text, text)

check("the file is not world-readable",
      oct(os.stat(env_path).st_mode & 0o777), "0o600")

# Nothing but "is it set" leaves this module for a secret.
state = envfile.status(["ANTHROPIC_API_KEY", "MAILROOM_IMAP_BUSINESS_HOST"],
                       path=env_path)
check("a secret reports as set", state["ANTHROPIC_API_KEY"]["set"], True)
check("a secret reports its length",
      state["ANTHROPIC_API_KEY"]["length"], len("sk-not-a-real-key"))
ok("a secret never carries its value",
   "value" not in state["ANTHROPIC_API_KEY"], repr(state))
check("a non-secret does carry its value",
      state["MAILROOM_IMAP_BUSINESS_HOST"]["value"], "imap.example.com")

envfile.update({"MAILROOM_SMTP_BUSINESS_HOST": "smtp.example.com"},
               path=env_path)
ok("a key the file did not have is appended",
   "MAILROOM_SMTP_BUSINESS_HOST=smtp.example.com"
   in open(env_path, encoding="utf-8").read())

check("an unchanged value is not a write",
      envfile.update({"MAILROOM_SMTP_BUSINESS_HOST": "smtp.example.com"},
                     path=env_path), [])

envfile.update({"MAILROOM_SMTP_BUSINESS_HOST": None}, path=env_path)
ok("null removes the assignment",
   "MAILROOM_SMTP_BUSINESS_HOST" not in open(env_path, encoding="utf-8").read())

# A newline in a value would split one assignment into two lines, the
# second of which is whatever the reader makes of it.
try:
    envfile.update({"ANTHROPIC_API_KEY": "one\nMAILROOM_IMAP_BUSINESS_USER=me"},
                   path=env_path)
    failures.append("update should refuse a newline in a value")
except envfile.EnvError:
    pass

try:
    envfile.update({"not a key": "x"}, path=env_path)
    failures.append("update should refuse a key that is not a variable name")
except envfile.EnvError:
    pass

ok("a refused write leaves the file as it was",
   "sk-not-a-real-key" in open(env_path, encoding="utf-8").read())

# A value whose spacing matters survives the round trip.
envfile.update({"MAILROOM_IMAP_BUSINESS_PASSWORD": " pad ded "}, path=env_path)
check("leading and trailing spaces survive",
      envfile.read(env_path)["MAILROOM_IMAP_BUSINESS_PASSWORD"], " pad ded ")


# --- the routes -----------------------------------------------------------

import serve                                                     # noqa: E402

envfile.ENV_FILE = env_path
serve.envfile.ENV_FILE = env_path

roster = os.path.join(scratch, "accounts.yaml")
with open(roster, "w", encoding="utf-8") as handle:
    handle.write(
        "accounts:\n"
        "  - key: business\n"
        "    address: someone@example.com\n"
        "    route: imap\n"
        "    label: Business (IMAP)\n"
        "  - key: personal\n"
        "    address: someone@gmail.com\n"
        "    route: gmail\n"
        "    label: Personal (Gmail)\n")
serve.config.ROOT = scratch
serve.config.ENV_FILE = env_path

httpd = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
port = httpd.server_address[1]
threading.Thread(target=httpd.serve_forever, daemon=True).start()


def request(method, path, payload=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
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
    status, data = request("POST", "/mail/reclassify", {
        "scope": "sender", "match": "News@Example.com", "bucket": "money",
        "was": "reading", "subject": "An invoice"})
    check("a correction is accepted", status, 200)
    ok("it answers with the whole set", isinstance(data.get("corrections"),
                                                   list), repr(data))

    status, data = request("GET", "/mail/corrections")
    check("the corrections read back", status, 200)
    stored = {(c["scope"], c["match"]): c["bucket"]
              for c in data.get("corrections", [])}
    check("the address was normalised", stored.get(("sender",
                                                    "news@example.com")),
          "money")

    status, data = request("POST", "/mail/reclassify", {
        "scope": "sender", "match": "news@example.com", "bucket": "nonsense"})
    check("an unknown bucket is refused", status, 400)
    ok("and it says which ones are real", "expected one of"
       in data.get("error", ""), repr(data))

    status, data = request("POST", "/mail/reclassify", {
        "scope": "everything", "match": "x", "bucket": "money"})
    check("an unknown scope is refused", status, 400)

    status, data = request("POST", "/mail/reclassify", {
        "scope": "sender", "match": "", "bucket": "money"})
    check("an empty match is refused", status, 400)

    status, data = request("POST", "/mail/reclassify", {
        "scope": "sender", "match": "news@example.com", "clear": True})
    check("a correction can be cleared", status, 200)
    check("and it is gone", data.get("cleared"), True)

    # --- credentials ------------------------------------------------------

    status, data = request("GET", "/settings/credentials")
    check("the credentials read back", status, 200)
    blob = json.dumps(data)
    ok("no password is ever in the answer", "pad ded" not in blob, blob[:400])
    ok("no API key is ever in the answer", "sk-not-a-real-key" not in blob,
       blob[:400])

    fields = {f["name"]: f for a in data["accounts"] for f in a["fields"]}
    ok("the IMAP account has a password field",
       "MAILROOM_IMAP_BUSINESS_PASSWORD" in fields, repr(sorted(fields)))
    check("and it is marked as a secret",
          fields["MAILROOM_IMAP_BUSINESS_PASSWORD"]["secret"], True)
    check("and reports as stored",
          fields["MAILROOM_IMAP_BUSINESS_PASSWORD"]["set"], True)
    check("a host carries its value so it can be edited",
          fields["MAILROOM_IMAP_BUSINESS_HOST"]["value"], "imap.example.com")

    gmail = next(a for a in data["accounts"] if a["route"] == "gmail")
    check("a Gmail account offers no .env boxes", gmail["fields"], [])
    ok("it reports its tokens instead", "tokens" in gmail, repr(gmail))

    status, data = request("POST", "/settings/credentials", {
        "values": {"MAILROOM_IMAP_BUSINESS_USER": "someone@example.com"}})
    check("a credential is saved", status, 200)
    check("it says what changed", data.get("saved"),
          ["MAILROOM_IMAP_BUSINESS_USER"])
    check("and it is in the file",
          envfile.read(env_path)["MAILROOM_IMAP_BUSINESS_USER"],
          "someone@example.com")
    check("and in the running process, so a test uses it",
          os.environ.get("MAILROOM_IMAP_BUSINESS_USER"), "someone@example.com")

    # The allowlist is the whole guard: without it this is a route for
    # setting arbitrary environment variables read by everything else.
    status, data = request("POST", "/settings/credentials", {
        "values": {"PATH": "/tmp/evil"}})
    check("a key outside the roster is refused", status, 400)
    check("and PATH is untouched", "PATH" in envfile.read(env_path), False)

    status, data = request("POST", "/settings/credentials", {"values": {}})
    check("an empty save is refused", status, 400)

    # Saving a host must not wipe the password sitting next to it: the page
    # omits an untouched secret rather than sending an empty string.
    status, data = request("POST", "/settings/credentials", {
        "values": {"MAILROOM_IMAP_BUSINESS_HOST": "imap2.example.com"}})
    check("changing the host is accepted", status, 200)
    check("the password is still there",
          envfile.read(env_path)["MAILROOM_IMAP_BUSINESS_PASSWORD"],
          " pad ded ")

    status, data = request("POST", "/settings/test-credentials",
                           {"account": "nope"})
    check("testing an unknown account is a 404", status, 404)

    status, data = request("POST", "/settings/test-credentials",
                           {"account": "personal"})
    check("testing a Gmail account answers without a network call", status, 200)
    ok("and says what the tokens look like", "token" in data.get("detail", ""),
       repr(data))
finally:
    httpd.shutdown()
    db.close()


# --- report ---------------------------------------------------------------
if failures:
    print(f"{len(failures)} check(s) failed:\n")
    for failure in failures:
        print(f"  {failure}\n")
    sys.exit(1)
print("corrections and credentials: all checks passed")
