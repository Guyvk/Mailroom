#!/usr/bin/env python3
"""Offline checks — no network, no credentials, no mailbox access.

Exercises header decoding, multipart body extraction, quote stripping,
sent-folder discovery, and cross-account deduplication.
"""

import email
import sys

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

# --- report ----------------------------------------------------------------
if failures:
    print(f"FAILED ({len(failures)}):\n")
    for f in failures:
        print("  " + f)
    sys.exit(1)
print("all offline checks passed")
