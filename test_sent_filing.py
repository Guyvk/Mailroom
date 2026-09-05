#!/usr/bin/env python3
"""The copy of a sent mail, filed where you will actually find it.

    ./venv/bin/python test_sent_filing.py

SMTP is submission and nothing else: it hands a message to a server for
delivery and never files a copy. So a reply sent from an IMAP account was
delivered to its recipient and left no trace anywhere the sender could
see — confirmed on 2026-09-05 against two real sends, both present in the
recipient's mailbox and absent from the sender's Sent folder. Gmail has no
such gap; users().messages().send files the copy itself.

This is the third mailbox write in the project and the narrowest, so what
is checked here is that it stays narrow and that it cannot lie:

  * it appends ONE message, into a Sent folder, flagged \\Seen;
  * it picks the Sent folder the mail client is actually using — both of
    these accounts carry two, and on the business account the one named
    plainly "Sent" was last written to in 2022 while "Sent Messages" is
    live. Filing into the stale one would satisfy the code and still leave
    nothing where anybody looks;
  * the mailbox name is QUOTED. imaplib.append does not quote it, and
    every folder this files into has a space in it, so unquoted the server
    reads "Messages" as the flag list;
  * a filing failure is NOT a send failure. The mail has already gone;
    saying otherwise is the worse of the two lies.

No network: a fake IMAP server records what it was asked to do.
"""

import os
import sys
import tempfile

os.environ.setdefault("MAILROOM_DB", tempfile.mktemp(suffix=".db"))
os.environ.setdefault("MAILROOM_CONTACTS", tempfile.mktemp(suffix=".json"))

from email.message import EmailMessage

from mailroom import send_mail

failures = []


def check(ok, label):
    print(("  ok   " if ok else "  FAIL ") + label)
    if not ok:
        failures.append(label)


class FakeIMAP:
    """Just enough IMAP to answer the three questions this code asks."""

    def __init__(self, boxes, newest):
        # boxes: list of names as the server would LIST them
        # newest: {name: (count, date header or None)}
        self.boxes = boxes
        self.newest = newest
        self.appended = []
        self.logged_out = False
        self.selected = None

    def login(self, user, password):
        return ("OK", [b"welcome"])

    def list(self):
        out = []
        for name in self.boxes:
            out.append(b'(\\HasNoChildren \\UnMarked) "." "%s"'
                       % name.encode())
        return ("OK", out)

    def select(self, name, readonly=False):
        assert readonly, "the Sent folder is only ever EXAMINEd to choose it"
        self.selected = name.strip('"')
        count = self.newest.get(self.selected, (0, None))[0]
        return ("OK", [str(count).encode()])

    def fetch(self, num, spec):
        date = self.newest.get(self.selected, (0, None))[1]
        if date is None:
            return ("NO", [None])
        return ("OK", [(b"1 (BODY[HEADER]",
                        b"Date: " + date.encode() + b"\r\n\r\n")])

    def append(self, mailbox, flags, date_time, message):
        self.appended.append({"mailbox": mailbox, "flags": flags,
                              "message": message})
        return ("OK", [b"[APPENDUID 1 2] Append completed"])

    def logout(self):
        self.logged_out = True


def message():
    msg = EmailMessage()
    msg["Subject"] = "Re: something"
    msg["To"] = "them@example.com"
    msg["From"] = "you@example.com"
    msg.set_content("the body")
    return msg


print("choosing the folder that is actually in use")

# The real shape of the business account: two candidates, one live.
live = FakeIMAP(
    ["INBOX", "Drafts", "Sent Messages", "Sent", "Trash", "Junk"],
    {"Sent Messages": (481, "Tue, 1 Sep 2026 11:14:42 +0100"),
     "Sent": (24, "Mon, 31 Oct 2022 11:08:55 +0000")})
check(send_mail.find_sent_mailbox(live) == "Sent Messages",
      "the folder with the most recent mail wins, not the tidiest name")

# Reversed dates: the decision must follow the evidence, not the spelling.
flipped = FakeIMAP(
    ["Sent Messages", "Sent"],
    {"Sent Messages": (2, "Mon, 31 Oct 2022 11:08:55 +0000"),
     "Sent": (900, "Tue, 1 Sep 2026 11:14:42 +0100")})
check(send_mail.find_sent_mailbox(flipped) == "Sent",
      "and it follows the dates when they point the other way")

check(send_mail.find_sent_mailbox(live, "Pinned") == "Pinned",
      "an explicit MAILROOM_IMAP_<KEY>_SENT beats the search")

empty = FakeIMAP(["INBOX", "Drafts", "Archive"], {})
try:
    send_mail.find_sent_mailbox(empty)
    check(False, "no Sent folder anywhere raises FilingError")
except send_mail.FilingError as exc:
    check("MAILROOM_IMAP" in str(exc),
          "no Sent folder anywhere raises FilingError, naming the way out")

print("what it will and will not call a Sent folder")
for name in ["Sent", "Sent Messages", "Sent Items", "sent mail",
             "INBOX.Sent", "Verzonden items", "Gesendet"]:
    check(bool(send_mail.SENT_NAMES.match(name)), f"recognises {name!r}")
for name in ["Sent by newsletter", "Presentations", "Unsent", "Sentinel",
             "INBOX", "Drafts", "Archive/Sent 2019"]:
    check(not send_mail.SENT_NAMES.match(name), f"refuses {name!r}")

print("the append itself")
server = FakeIMAP(["Sent Messages"],
                  {"Sent Messages": (10, "Tue, 1 Sep 2026 11:14:42 +0100")})
send_mail.imaplib.IMAP4_SSL = lambda *a, **k: server
creds = {"host": "mail.example.com", "port": 993,
         "user": "u", "password": "p"}
filed_to = send_mail.file_to_sent({"key": "business"}, creds, message())

check(filed_to == "Sent Messages", "it reports the folder it filed into")
check(len(server.appended) == 1, "exactly one message is appended")
got = server.appended[0]
check(got["mailbox"] == '"Sent Messages"',
      f"the mailbox name is quoted: {got['mailbox']!r}")
check(got["flags"] == r"(\Seen)",
      "filed as already read — you wrote it, it is not new mail to you")
check(b"the body" in got["message"] and b"Re: something" in got["message"],
      "the bytes appended are the message that was sent")
check(server.logged_out, "and the connection is closed afterwards")

print("a filing failure is not a send failure")


class RefusingIMAP(FakeIMAP):
    def append(self, *a, **k):
        return ("NO", [b"[OVERQUOTA] Mailbox is full"])


refuser = RefusingIMAP(
    ["Sent Messages"], {"Sent Messages": (1, "Tue, 1 Sep 2026 11:14:42 +0100")})
send_mail.imaplib.IMAP4_SSL = lambda *a, **k: refuser
try:
    send_mail.file_to_sent({"key": "business"}, creds, message())
    check(False, "a refused APPEND raises")
except send_mail.FilingError as exc:
    check("OVERQUOTA" in str(exc), "a refused APPEND raises FilingError")
except Exception as exc:                        # noqa: BLE001
    check(False, f"a refused APPEND raised the wrong type: {type(exc)}")

check(not issubclass(send_mail.FilingError, send_mail.SendError),
      "FilingError is NOT a SendError — the mail went, only the copy did not")

print("what deliver() reports back")

import serve
from mailroom import config

original = {"subject": "Hi", "from": [{"email": "them@example.com"}],
            "message_id": "m1"}
imap_account = {"key": "business", "address": "you@example.com",
                "route": "imap"}
gmail_account = {"key": "personal", "address": "you@gmail.com",
                 "route": "gmail"}

config.imap_credentials = lambda acct: creds
send_mail.smtp_settings = lambda acct, env: {"host": "h", "port": 587}
send_mail.send_smtp = lambda acct, c, st, msg: "<smtp-id>"
send_mail.send_gmail = lambda acct, msg: "<gmail-id>"

send_mail.file_to_sent = lambda acct, c, msg, override=None: "Sent Messages"
out = serve.deliver(original, imap_account, "hello")
check(out["filed"] is True and out["filed_to"] == "Sent Messages",
      "an IMAP send reports where its copy was filed")
check(out["filing_error"] is None, "and no filing error")


def refuse(acct, c, msg, override=None):
    raise send_mail.FilingError("mailbox is full")


send_mail.file_to_sent = refuse
out = serve.deliver(original, imap_account, "hello")
check(out["sent_id"] == "<smtp-id>",
      "a filing failure still returns the id of a mail that WENT")
check(out["filed"] is False, "it reports the copy was not filed")
check("full" in (out["filing_error"] or ""),
      "and says why, so the Sent list can show it")


def explode(acct, c, msg, override=None):
    raise ValueError("something nobody foresaw")


send_mail.file_to_sent = explode
try:
    out = serve.deliver(original, imap_account, "hello")
    check(out["filed"] is False and "unexpected" in (out["filing_error"] or ""),
          "an unforeseen fault filing the copy still does not undo the send")
except Exception as exc:                        # noqa: BLE001
    check(False, f"an unforeseen filing fault escaped deliver(): {exc!r}")

out = serve.deliver(original, gmail_account, "hello")
check(out["filed"] is True and out["filed_to"] == "SENT",
      "Gmail files its own copy and is reported as filed")

if failures:
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1)
print("\nsent filing: all checks passed")
