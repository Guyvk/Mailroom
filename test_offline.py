#!/usr/bin/env python3
"""Offline checks — no network, no credentials, no mailbox access.

Exercises header decoding, multipart body extraction, quote stripping,
sent-folder discovery, and cross-account deduplication.
"""

import email
import os
import shutil
import sys
import tempfile

from mailroom import merge, normalize
from mailroom.imap_route import SENT_NAME_CANDIDATES, find_sent_mailbox

failures = []


def check(name, got, want):
    if got != want:
        failures.append(f"{name}\n    got:  {got!r}\n    want: {want!r}")


# --- encoded headers -------------------------------------------------------
check("rfc2047 base64",
      normalize.decode_hdr("=?UTF-8?B?SGVsbG8gR3V5IHZhbiBLb29sd2lqaw==?="),
      "Hello Guy van Koolwijk")
check("rfc2047 quoted-printable",
      normalize.decode_hdr("=?iso-8859-1?Q?Caf=E9_Ericeira?="),
      "Café Ericeira")
check("plain header passthrough",
      normalize.decode_hdr("Re: Boardriders x Relique Records"),
      "Re: Boardriders x Relique Records")
check("address parsing",
      normalize.addr_list('"Vera Lopes" <Vera.Lopes@boardriders.eu>, x@y.nl'),
      [{"name": "Vera Lopes", "email": "vera.lopes@boardriders.eu"},
       {"name": "", "email": "x@y.nl"}])
check("encoded display name",
      normalize.addr_list("=?UTF-8?B?RXN0aGVy?= <esther@example.nl>"),
      [{"name": "Esther", "email": "esther@example.nl"}])

# --- dates -----------------------------------------------------------------
check("date to utc",
      normalize.to_iso_utc("Tue, 11 Aug 2026 11:28:00 +0200"),
      "2026-08-11T09:28:00+00:00")
check("unparseable date", normalize.to_iso_utc("not a date"), None)

# --- message-id normalisation ---------------------------------------------
check("message id strip",
      normalize.clean_message_id("  <CAF=ABC@mail.gmail.com>  "),
      "caf=abc@mail.gmail.com")
check("thread root from references",
      normalize.thread_root("c@x", "b@x", "<a@x> <b@x>"), "a@x")
check("thread root falls back to self",
      normalize.thread_root("a@x", None, None), "a@x")

# --- multipart bodies ------------------------------------------------------
RAW = b"""From: Kees <kees@example.nl>
To: Guy <guyvankool@gmail.com>
Subject: =?UTF-8?B?SG9zdGluZw==?=
Date: Thu, 13 Aug 2026 09:15:00 +0200
Message-ID: <abc123@example.nl>
MIME-Version: 1.0
Content-Type: multipart/alternative; boundary="B"

--B
Content-Type: text/plain; charset=utf-8

Thnx Guy,

DirectAdmin login werkt nog.

On Tue, 11 Aug 2026 at 11:28, Guy <guyvankool@gmail.com> wrote:
> Check de inlog gegevens hieronder
> Antagonist deb105048
--B
Content-Type: text/html; charset=utf-8

<p>Thnx Guy,</p>
--B--
"""

msg = email.message_from_bytes(RAW)
plain, html = normalize.extract_bodies(msg)
check("prefers text/plain", plain.startswith("Thnx Guy,"), True)
check("captures html too", "<p>Thnx Guy" in html, True)
check("strips quoted chain",
      normalize.strip_quotes(plain),
      "Thnx Guy,\n\nDirectAdmin login werkt nog.")
check("quoted secret not in stripped body",
      "deb105048" in normalize.strip_quotes(plain), False)
check("raw body keeps everything", "deb105048" in plain, True)

# --- attachments are skipped ----------------------------------------------
RAW_ATTACH = b"""From: a@b.nl
Subject: invoice
Content-Type: multipart/mixed; boundary="C"

--C
Content-Type: text/plain

See attached.
--C
Content-Type: application/pdf; name="x.pdf"
Content-Disposition: attachment; filename="x.pdf"

JVBERi0xLjQK
--C--
"""
plain2, _ = normalize.extract_bodies(email.message_from_bytes(RAW_ATTACH))
check("attachment excluded from body", plain2.strip(), "See attached.")

# --- html fallback ---------------------------------------------------------
check("html stripped to text",
      normalize.html_to_text("<div>Hi<br>there</div><script>x=1</script>"),
      "Hi\nthere")
check("entities decoded",
      normalize.html_to_text("<p>Tom &amp; Jerry&nbsp;here</p>"),
      "Tom & Jerry here")

# --- signature stripping ---------------------------------------------------
check("dutch signature stripped",
      normalize.strip_quotes("Hoi Guy,\n\nZie bijlage.\n\nVerstuurd vanaf mijn iPhone"),
      "Hoi Guy,\n\nZie bijlage.")
check("over-eager cut falls back to original",
      normalize.strip_quotes("On Tue, 11 Aug 2026 at 11:28, Guy wrote:"),
      "On Tue, 11 Aug 2026 at 11:28, Guy wrote:")

# --- sent folder discovery -------------------------------------------------
class FakeConn:
    def __init__(self, lines):
        self.lines = lines

    def list(self):
        return "OK", [l.encode() for l in self.lines]


cases = [
    (['(\\HasNoChildren \\Sent) "." "Weird.Name"'], "Weird.Name", "special-use flag wins"),
    (['(\\HasNoChildren) "." "INBOX"', '(\\HasNoChildren) "." "Sent Items"'],
     "Sent Items", "Sent Items by name"),
    (['(\\HasNoChildren) "." "Verzonden"'], "Verzonden", "dutch name"),
    (['(\\HasNoChildren) "." "INBOX.Sent"'], "INBOX.Sent", "inbox-prefixed"),
]
for lines, expected, label in cases:
    got, _how = find_sent_mailbox(FakeConn(lines))
    check(f"sent folder: {label}", got, expected)

try:
    find_sent_mailbox(FakeConn(['(\\HasNoChildren) "." "INBOX"',
                                '(\\HasNoChildren) "." "Archief"']))
    failures.append("sent folder: missing folder should raise, but did not")
except Exception as e:
    check("missing sent folder names what exists", "Archief" in str(e), True)

# --- deduplication ---------------------------------------------------------
def rec(account, direction, mid, body="body text", unread=False):
    return normalize.build_record(
        account={"key": account, "address": f"{account}@x", "route": "gmail",
                 "label": account},
        direction=direction, message_id=mid, thread_id=mid,
        headers={"subject": "s", "date": "Tue, 11 Aug 2026 11:28:00 +0000"},
        body_text_raw=body, body_html="", unread=unread)


merged = merge.dedupe([
    rec("personal", "sent", "dup@x", "the full body here"),
    rec("business", "inbox", "dup@x", "short", unread=True),
    rec("music_g", "inbox", "unique@x"),
])
check("dedupe collapses", len(merged), 2)
dup = next(m for m in merged if m["message_id"] == "dup@x")
check("dedupe keeps richest body", dup["body_text"], "the full body here")
check("dedupe records both sightings", dup["duplicate_count"], 2)
check("dedupe flags self-mail", dup["is_self_mail"], True)

# The sent copy is richest, so it wins the body — but it must not drag the
# message out of the inbox with it. This assertion used to read "unread only
# if unread everywhere", which counted the Sent copy and therefore marked
# every self-addressed message read on arrival. A copy in your own Sent
# folder is read by definition; it says nothing about whether you have read
# the one that arrived.
check("self-mail stays inbox mail", dup["direction"], "inbox")
check("unread where it arrived", dup["unread"], True)

# Two inboxes, read in one: still the old rule, unchanged.
two_inboxes = merge.dedupe([
    rec("personal", "inbox", "both@x", "body", unread=True),
    rec("business", "inbox", "both@x", "body", unread=False),
])[0]
check("read in one inbox is read", two_inboxes["unread"], False)

# Nothing arrived: a genuinely sent-only message stays sent.
sent_only = merge.dedupe([rec("personal", "sent", "out@x", "body")])[0]
check("sent-only stays sent", sent_only["direction"], "sent")
check("non-duplicate not flagged",
      next(m for m in merged if m["message_id"] == "unique@x")["is_self_mail"],
      False)

# --- schema completeness ---------------------------------------------------
required = {"account_key", "message_id", "thread_id", "direction", "from", "to",
            "cc", "subject", "date", "body_text", "unread"}
missing = required - set(rec("personal", "inbox", "a@x"))
check("schema has all required fields", missing, set())

# --- a revoked Gmail grant -------------------------------------------------
#
# The failure this covers is not "the token expired" — that is normal and
# refreshes silently. It is Google rejecting the refresh outright, which is
# what happens when access is revoked, or when the OAuth app is still in
# "Testing" and the seven-day cap runs out.
#
# A revoked token is still an expired token with a refresh token on it, so
# the refresh branch used to be taken forever and the consent flow was
# unreachable. Unattended, that has to say what to run; interactively, it
# has to re-authorise rather than dying.

from google.auth.exceptions import RefreshError                  # noqa: E402
from mailroom import gmail_route                                 # noqa: E402


class RevokedCreds:
    """Credentials Google will not refresh. No network, no real token."""
    valid = False
    expired = True
    refresh_token = "no-longer-accepted"

    def refresh(self, request):
        raise RefreshError("invalid_grant: Token has been expired or revoked.")


account = {"key": "personal", "address": "someone@example.com",
           "route": "gmail"}

token_dir = tempfile.mkdtemp(prefix="mailroom-token-")
fake_token = os.path.join(token_dir, "token_personal.json")
with open(fake_token, "w") as handle:
    handle.write("{}")

real_from_file = gmail_route.Credentials.from_authorized_user_file
real_token_path = gmail_route.token_path
gmail_route.Credentials.from_authorized_user_file = staticmethod(
    lambda *a, **k: RevokedCreds())
gmail_route.token_path = lambda key: fake_token

try:
    # Unattended: it must name the command that fixes it, not surface a
    # raw invalid_grant into the digest's health pill.
    try:
        gmail_route._service(account, interactive=False)
        failures.append("a revoked grant should fail under --no-auth")
    except RuntimeError as exc:
        check("it does not retry a rejected grant",
              "no longer valid" in str(exc), True)
        check("it says which account", "someone@example.com" in str(exc), True)
        check("it says what to run",
              "fetch_mail.py --only personal" in str(exc), True)

    # Interactive: it must reach the consent flow. Getting as far as
    # "credentials.json not found" proves the refresh branch was left —
    # before this fix it raised RefreshError and never got here.
    real_credentials_file = gmail_route.CREDENTIALS_FILE
    gmail_route.CREDENTIALS_FILE = os.path.join(token_dir, "absent.json")
    try:
        gmail_route._service(account, interactive=True)
        failures.append("a revoked grant should reach the consent flow")
    except RuntimeError as exc:
        check("a revoked grant re-authorises rather than dying",
              "credentials.json not found" in str(exc), True)
    except RefreshError:
        failures.append("a revoked grant must not re-raise RefreshError "
                        "when it can ask for consent")
    finally:
        gmail_route.CREDENTIALS_FILE = real_credentials_file
finally:
    gmail_route.Credentials.from_authorized_user_file = real_from_file
    gmail_route.token_path = real_token_path
    shutil.rmtree(token_dir, ignore_errors=True)


# --- a mailbox added and not followed through ------------------------------
# Adding an account to accounts.yaml and never signing into it left the
# fetch reporting FAILED, the archive marked incomplete and the digest
# showing a red "1 of 6 accounts did not fetch" — for a mailbox that had
# simply not been set up yet. Unfinished is not broken.

import json as _json

import fetch_mail
from mailroom import config

new_account = {"key": "brandnew", "address": "nobody@example.com",
               "route": "gmail"}

empty_dir = tempfile.mkdtemp(prefix="mailroom-noauth-")
real_token_path = gmail_route.token_path
gmail_route.token_path = lambda key: os.path.join(empty_dir, f"token_{key}.json")
try:
    try:
        gmail_route._service(new_account, interactive=False)
        failures.append("an unauthorised mailbox should not fetch")
    except config.NotAuthorised as exc:
        check("a never-signed-into mailbox is NotAuthorised, not a failure",
              "has not been authorised yet" in str(exc), True)
        check("it names the mailbox", "nobody@example.com" in str(exc), True)
        check("it says what to run",
              "fetch_mail.py --only brandnew" in str(exc), True)
    except RuntimeError:
        failures.append("a mailbox with no token at all must be reported as "
                        "unfinished setup, not as a failed fetch")

    # A missing IMAP password is the same shape on the other route.
    try:
        config.imap_credentials({"key": "brandnew", "host": None, "port": 993})
        failures.append("missing IMAP credentials should raise")
    except config.NotAuthorised:
        pass
    except config.ConfigError:
        failures.append("missing IMAP credentials must raise NotAuthorised")
    check("NotAuthorised still reads as a ConfigError for older callers",
          issubclass(config.NotAuthorised, config.ConfigError), True)

    # Which of the two it is depends on whether the account ever worked.
    data_dir = tempfile.mkdtemp(prefix="mailroom-data-")
    real_data_dir = config.DATA_DIR
    config.DATA_DIR = data_dir
    fetch_mail.config.DATA_DIR = data_dir
    real_routes = fetch_mail.ROUTES.copy()

    def refuse(account, **_):
        raise config.NotAuthorised(f"{account['key']}: not authorised")

    fetch_mail.ROUTES["gmail"] = refuse
    try:
        fresh = fetch_mail.run_account(dict(new_account, label="New"), False)
        check("a mailbox with no history is waiting to be set up",
              fresh["pending_setup"], True)

        # The same refusal, for an account that has fetched before, is a
        # real failure: access that used to work has gone.
        with open(os.path.join(data_dir, "brandnew.json"), "w") as handle:
            _json.dump({"ok": True, "messages": []}, handle)
        lapsed = fetch_mail.run_account(dict(new_account, label="New"), False)
        check("a mailbox that used to fetch and now cannot is a failure",
              lapsed["pending_setup"], False)
    finally:
        fetch_mail.ROUTES.update(real_routes)
        config.DATA_DIR = real_data_dir
        fetch_mail.config.DATA_DIR = real_data_dir
        shutil.rmtree(data_dir, ignore_errors=True)
finally:
    gmail_route.token_path = real_token_path
    shutil.rmtree(empty_dir, ignore_errors=True)


# --- a write that dies must not destroy the file it was replacing ----------
# data/personal.json was corrupted on 2026-09-04 by a write that died
# part-way: 37 MB of a 106 MB file, truncated mid-string. The next fetch
# then failed on that account, and the digest silently lost its largest
# mailbox — 3,500 messages.

atomic_dir = tempfile.mkdtemp(prefix="mailroom-atomic-")
target = os.path.join(atomic_dir, "account.json")
original = {"ok": True, "messages": [1, 2, 3]}
fetch_mail.write_json_atomic(target, original)

real_dump = fetch_mail.json.dump
seen_during_write = []


def dump_and_peek(obj, fp, **kw):
    """Read the destination while the new content is being written.

    This is the actual property: the bytes never go to the destination, so
    a reader — or a crash — mid-write finds the previous file whole. The
    old code wrote straight to the path, where this peek would find a
    truncated file and fail to parse.
    """
    with open(target) as peek:
        seen_during_write.append(_json.load(peek))
    return real_dump(obj, fp, **kw)


fetch_mail.json.dump = dump_and_peek
try:
    fetch_mail.write_json_atomic(target, {"ok": True, "messages": [9]})
finally:
    fetch_mail.json.dump = real_dump

check("the destination is untouched while the new content is written",
      seen_during_write, [original])
with open(target) as handle:
    check("and holds the new content afterwards",
          _json.load(handle), {"ok": True, "messages": [9]})

# A write that dies must leave the previous file whole, and no litter.
def dump_then_die(*a, **k):
    a[1].write('{"ok": true, "messages": [9')
    raise KeyboardInterrupt("killed mid-write")


fetch_mail.json.dump = dump_then_die
try:
    try:
        fetch_mail.write_json_atomic(target, {"ok": True, "messages": [9]})
        failures.append("a write that dies should propagate, not swallow")
    except KeyboardInterrupt:
        pass
finally:
    fetch_mail.json.dump = real_dump

with open(target) as handle:
    check("a killed write leaves the previous file intact",
          _json.load(handle), {"ok": True, "messages": [9]})
check("it leaves no temp file behind",
      [f for f in os.listdir(atomic_dir) if f.startswith(".tmp-")], [])
shutil.rmtree(atomic_dir, ignore_errors=True)


# --- a failed account must not lose the mail it already had ----------------
# The other half of the same incident: `personal` failed, contributed no
# records, and was simply absent from the merged file rather than falling
# back to its last good fetch.

roster = [{"key": "alpha", "address": "a@x.nl", "route": "gmail"},
          {"key": "beta", "address": "b@x.nl", "route": "gmail"}]


def result(key, ok, records, error=None, pending=False):
    return {"key": key, "label": key, "address": f"{key[0]}@x.nl",
            "route": "gmail", "ok": ok, "records": records, "meta": {},
            "error": error, "pending_setup": pending}


history = {"beta": {"key": "beta", "label": "beta", "address": "b@x.nl",
                    "route": "gmail", "ok": True, "records": [{"id": "old"}],
                    "meta": {}, "error": None,
                    "from_previous_run": "2026-09-03T12:00:00"}}
real_load_previous = fetch_mail.load_previous
fetch_mail.load_previous = lambda acct: history.get(acct["key"])
try:
    quiet = lambda *a, **k: None

    merged = fetch_mail.merge_accounts(
        roster,
        [result("alpha", True, [{"id": "new"}]),
         result("beta", False, [], "BrokenPipeError: [Errno 32] Broken pipe")],
        progress=quiet)
    check("every roster account appears exactly once",
          [m["key"] for m in merged], ["alpha", "beta"])
    beta = merged[1]
    check("a failed account keeps its last good mail",
          beta["records"], [{"id": "old"}])
    check("but is still reported as not having fetched", beta["ok"], False)
    check("and keeps the reason", "BrokenPipe" in str(beta["error"]), True)

    # An unauthorised account has no history to keep, and must stay
    # unfinished rather than being promoted to a failure.
    merged = fetch_mail.merge_accounts(
        roster,
        [result("alpha", True, []),
         result("beta", False, [], "not authorised", pending=True)],
        progress=quiet)
    history.pop("beta")
    merged = fetch_mail.merge_accounts(
        roster,
        [result("alpha", True, []),
         result("beta", False, [], "not authorised", pending=True)],
        progress=quiet)
    check("an unauthorised account stays unfinished, not failed",
          merged[1]["pending_setup"], True)
    check("and contributes no mail", merged[1]["records"], [])
finally:
    fetch_mail.load_previous = real_load_previous


# --- report ----------------------------------------------------------------
if failures:
    print(f"FAILED ({len(failures)}):\n")
    for f in failures:
        print("  " + f)
    sys.exit(1)
print("all offline checks passed")
