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

from mailroom import classify, config, envfile, roster, store    # noqa: E402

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


# --- the roster editor ----------------------------------------------------
#
# accounts.yaml is read by the fetcher, the digest and the endpoint. One
# that will not parse stops all three, and it is a tracked file whose
# comments are its documentation — so the checks are about what survives a
# write as much as about what a write refuses.

roster_path = os.path.join(scratch, "accounts.yaml")
ROSTER_SOURCE = """# Account roster. No credentials live here.
defaults:
  sent_limit: 2000

accounts:
  - key: personal
    address: someone@gmail.com
    route: gmail
    label: Personal (Gmail)
"""
with open(roster_path, "w", encoding="utf-8") as handle:
    handle.write(ROSTER_SOURCE)

config.ROOT = scratch
roster.ROOT = scratch

stored = roster.add_account({"address": "info@example.com", "route": "imap",
                             "label": "Business (IMAP)", "key": "business"},
                            path=roster_path)
check("the account is stored under its key", stored["key"], "business")
text = open(roster_path, encoding="utf-8").read()
ok("the file's comment survives", "# Account roster" in text, text)
ok("the existing account survives", "someone@gmail.com" in text, text)
ok("the new one is there", "info@example.com" in text, text)
check("it parses back through the real loader",
      sorted(a["key"] for a in config.load_roster()), ["business", "personal"])

imap = next(a for a in config.load_roster() if a["key"] == "business")
check("an IMAP entry carries a port", imap["port"], 993)
ok("and a host placeholder", "host" in imap, repr(imap))

# The key becomes token_<key>.json and MAILROOM_IMAP_<KEY>_*. Anything that
# would turn into a path or a variable name nobody intended is refused.
for bad in ("../evil", "has space", "9leading", "", "a" * 40, "with.dot",
            "with/slash"):
    try:
        roster.add_account({"address": "x@example.com", "route": "imap",
                            "key": bad, "label": "x"}, path=roster_path)
        failures.append(f"add_account should refuse the key {bad!r}")
    except roster.RosterError:
        pass

# Case is normalised rather than refused: the key is lowercase by
# convention, MAILROOM_IMAP_<KEY>_* uppercases it anyway, and the stored
# value is handed back so the page shows what was actually written.
cased = roster.add_account({"address": "cased@example.com", "route": "imap",
                            "key": "MixedCase", "label": "x"},
                           path=roster_path)
check("a key is normalised to lowercase", cased["key"], "mixedcase")

try:
    roster.add_account({"address": "again@example.com", "route": "imap",
                        "key": "business", "label": "dup"}, path=roster_path)
    failures.append("add_account should refuse a duplicate key")
except roster.RosterError as exc:
    ok("a duplicate key says so", "already" in str(exc), str(exc))

try:
    roster.add_account({"address": "not-an-address", "route": "imap",
                        "key": "nope", "label": "x"}, path=roster_path)
    failures.append("add_account should refuse a malformed address")
except roster.RosterError:
    pass

try:
    roster.add_account({"address": "x@example.com", "route": "pop3",
                        "key": "nope", "label": "x"}, path=roster_path)
    failures.append("add_account should refuse an unknown route")
except roster.RosterError:
    pass

# The rule from CLAUDE.md: a credential in the roster makes load_roster
# reject the whole file, so this must never be the way one gets in.
try:
    roster.add_account({"address": "x@example.com", "route": "imap",
                        "key": "leaky", "label": "x",
                        "password": "hunter2"}, path=roster_path)
    failures.append("add_account should refuse a credential in the roster")
except roster.RosterError as exc:
    ok("it points at .env instead", ".env" in str(exc), str(exc))

# A value that would end the entry early and turn the rest into something
# else. Quoting handles most of it; these are refused outright.
try:
    roster.add_account({"address": "x@example.com", "route": "imap",
                        "key": "sneaky",
                        "label": 'x"\n  - key: injected'}, path=roster_path)
    failures.append("add_account should refuse a quote in a label")
except roster.RosterError:
    pass

check("nothing malformed was written",
      sorted(a["key"] for a in config.load_roster()),
      ["business", "mixedcase", "personal"])

# A roster that no longer parses has to be put back, not left behind.
before = open(roster_path, encoding="utf-8").read()
real_load = config.load_roster
config.load_roster = lambda: (_ for _ in ()).throw(
    config.ConfigError("pretend the write produced something unreadable"))
try:
    roster.add_account({"address": "rollback@example.com", "route": "imap",
                        "key": "rollback", "label": "x"}, path=roster_path)
    failures.append("add_account should propagate a roster that will not load")
except config.ConfigError:
    pass
finally:
    config.load_roster = real_load
check("a failed write is rolled back",
      open(roster_path, encoding="utf-8").read(), before)

check("a suggested key avoids one already taken",
      roster.suggest_key("business@example.com", {"business"}), "business2")
check("a suggested key is normalised",
      roster.suggest_key("First.Last+tag@example.com"), "first_last_tag")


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
serve.roster.ROOT = scratch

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

    # --- adding a mailbox -------------------------------------------------

    serve.roster.ROOT = scratch
    status, data = request("POST", "/settings/accounts", {
        "address": "new@example.com", "route": "imap", "label": "New (IMAP)",
        "key": "newbox"})
    check("a mailbox is added", status, 200)
    check("it comes back with its key", data.get("account", {}).get("key"),
          "newbox")
    ok("and says what to do next", "Save" in data.get("next_step", ""),
       repr(data))

    status, data = request("POST", "/settings/accounts", {
        "address": "new@example.com", "route": "imap", "key": "newbox"})
    check("a duplicate is refused", status, 400)

    status, data = request("POST", "/settings/accounts", {
        "address": "x@example.com", "route": "imap", "key": "bad key"})
    check("a bad key is refused", status, 400)

    # The new mailbox's variables become writable without a restart,
    # because the allowlist is rebuilt from the roster on every request.
    status, data = request("GET", "/settings/credentials")
    keys = {f["name"] for a in data["accounts"] for f in a["fields"]}
    ok("its boxes appear at once",
       "MAILROOM_IMAP_NEWBOX_PASSWORD" in keys, repr(sorted(keys))[:200])

    status, data = request("POST", "/settings/credentials", {
        "values": {"MAILROOM_IMAP_NEWBOX_HOST": "imap.example.com"}})
    check("and they can be saved straight away", status, 200)

    # --- authorising from the page ----------------------------------------
    #
    # The consent flow itself is Google's and is stubbed: what is being
    # checked is which file each grant lands in, and that a partial grant
    # is reported rather than stored quietly as a success.

    class FakeCreds:
        def __init__(self, scopes):
            self.scopes = list(scopes)

        def to_json(self):
            return json.dumps({"token": "fake", "scopes": self.scopes})

    class FakeFlow:
        granted = None          # None means "grant exactly what was asked"
        opened = []

        def __init__(self, scopes):
            self.scopes = scopes

        @classmethod
        def from_client_secrets_file(cls, path, scopes):
            return cls(scopes)

        def run_local_server(self, **kwargs):
            FakeFlow.opened.append(tuple(self.scopes))
            return FakeCreds(FakeFlow.granted
                             if FakeFlow.granted is not None else self.scopes)

    fake_credentials = os.path.join(scratch, "credentials.json")
    with open(fake_credentials, "w") as handle:
        handle.write("{}")

    real_flow = serve.InstalledAppFlow
    real_creds_file = serve.mark_read.CREDENTIALS_FILE
    real_mr_root = serve.mark_read.ROOT
    serve.InstalledAppFlow = FakeFlow
    serve.mark_read.CREDENTIALS_FILE = fake_credentials
    serve.mark_read.ROOT = scratch
    try:
        status, data = request("POST", "/settings/authorise",
                               {"account": "personal", "kind": "read"})
        check("a read grant is accepted", status, 200)
        check("and reports itself done", data.get("ok"), True)
        ok("the read token is written",
           os.path.exists(os.path.join(scratch, "token_personal.json")),
           os.listdir(scratch))
        check("it asked for the read scope only", FakeFlow.opened[-1],
              tuple(serve.gmail_route.SCOPES))

        status, data = request("POST", "/settings/authorise",
                               {"account": "personal", "kind": "write"})
        check("a write grant is accepted", status, 200)
        # The separate file is the whole guarantee: the archiver cannot
        # pick up a write credential by accident, and deleting this one
        # file takes the capability away.
        ok("the write token is its own file",
           os.path.exists(os.path.join(scratch, "token_write_personal.json")),
           os.listdir(scratch))
        check("it asked for modify and send", set(FakeFlow.opened[-1]),
              set(serve.mark_read.WRITE_SCOPES))

        # A consent screen can hand back less than was asked for. Storing
        # that as a success means a 403 later, at the moment someone
        # presses send on a real reply.
        FakeFlow.granted = ["https://www.googleapis.com/auth/gmail.modify"]
        status, data = request("POST", "/settings/authorise",
                               {"account": "personal", "kind": "write"})
        check("a partial grant is not reported as success", data.get("ok"),
              False)
        ok("and it names what is missing", "send" in data.get("detail", ""),
           repr(data))
        FakeFlow.granted = None

        status, data = request("POST", "/settings/authorise",
                               {"account": "business", "kind": "read"})
        check("an IMAP mailbox has no consent screen", status, 400)
        ok("and it says what to do instead",
           "password" in data.get("error", ""), repr(data))

        status, data = request("POST", "/settings/authorise",
                               {"account": "nope", "kind": "read"})
        check("an unknown account is a 404", status, 404)

        status, data = request("POST", "/settings/authorise",
                               {"account": "personal", "kind": "everything"})
        check("an unknown kind is refused", status, 400)

        # Two consent windows at once is two windows with nothing saying
        # which is which, racing for the same file.
        serve._AUTH_LOCK.acquire()
        try:
            status, data = request("POST", "/settings/authorise",
                                   {"account": "personal", "kind": "read"})
            check("a second flow is refused while one is open", status, 409)
        finally:
            serve._AUTH_LOCK.release()
    finally:
        serve.InstalledAppFlow = real_flow
        serve.mark_read.CREDENTIALS_FILE = real_creds_file
        serve.mark_read.ROOT = real_mr_root

    status, data = request("POST", "/settings/test-credentials",
                           {"account": "nope"})
    check("testing an unknown account is a 404", status, 404)

    status, data = request("POST", "/settings/test-credentials",
                           {"account": "personal"})
    check("testing a Gmail account answers without a network call", status, 200)
    ok("and says what the tokens look like", "token" in data.get("detail", ""),
       repr(data))

    # Test connection tries what is typed, saved or not, and keeps it out
    # of .env and out of this process's environment — the send path reads
    # os.environ, and an untested password must never be what it finds.
    seen = []

    class FakeConn:
        def logout(self):
            pass

    def fake_connect(creds):
        seen.append(dict(creds))
        return FakeConn()

    real_connect = serve.imap_route.connect
    serve.imap_route.connect = fake_connect
    try:
        before = envfile.read(env_path)
        status, data = request("POST", "/settings/test-credentials", {
            "account": "business",
            "values": {"MAILROOM_IMAP_BUSINESS_PASSWORD": "typed-not-saved",
                       "MAILROOM_IMAP_BUSINESS_HOST": "imap.typed.example"}})
        check("a typed password can be tested", status, 200)
        check("the login used what was typed",
              (seen[-1]["password"], seen[-1]["host"]),
              ("typed-not-saved", "imap.typed.example"))
        check("it says the details are not saved", data.get("unsaved"),
              ["MAILROOM_IMAP_BUSINESS_HOST",
               "MAILROOM_IMAP_BUSINESS_PASSWORD"])
        check(".env is untouched by a test", envfile.read(env_path), before)
        ok("and the process environment never saw it",
           os.environ.get("MAILROOM_IMAP_BUSINESS_PASSWORD") != "typed-not-saved"
           and os.environ.get("MAILROOM_IMAP_BUSINESS_HOST")
               != "imap.typed.example",
           repr(os.environ.get("MAILROOM_IMAP_BUSINESS_HOST")))

        status, data = request("POST", "/settings/test-credentials", {
            "account": "business",
            "values": {"MAILROOM_IMAP_BUSINESS_PASSWORD": ""}})
        check("an empty password box tests the stored one",
              seen[-1]["password"], before["MAILROOM_IMAP_BUSINESS_PASSWORD"])
        check("and nothing is reported unsaved", data.get("unsaved"), [])

        status, data = request("POST", "/settings/test-credentials", {
            "account": "business", "values": {"PATH": "/tmp/evil"}})
        check("a key that is not this account's is refused", status, 400)
    finally:
        serve.imap_route.connect = real_connect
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
