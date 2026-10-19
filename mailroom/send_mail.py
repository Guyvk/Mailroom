"""Send a reply. THE ONLY MODULE IN THIS REPO THAT SENDS MAIL.

This exists because the digest became somewhere to work rather than only
to read, and answering a message from a different app than the one that
sorted it is most of the reason a triage tool stops being used.

It was added on request (2026-08-19) after the read-only guarantee had
already been opened once, deliberately, for marking read. That guarantee
is now smaller again, and README and CLAUDE.md say so plainly rather than
claiming something that is no longer true.

What it does, and nothing else:

  Gmail   users().messages().send, scope gmail.send.
  IMAP    SMTP submission over TLS, credentials from .env, followed by an
          IMAP APPEND of that same message into the account's Sent folder
          (see `file_to_sent`, added 2026-09-05). Gmail needs no equivalent
          because its send files the copy itself.

It cannot delete, trash, archive, move, label, or create a draft. It sends
one message that you wrote and pressed send on, to recipients taken from
the message being replied to, and files a copy of that one message where
your mail client will show it. There is no bulk path and no scheduling.

Three things it always does, because a reply that gets these wrong is
worse than no reply:

1. Threads properly. In-Reply-To and References are set from the original,
   so the answer lands in the conversation instead of starting a new one.
2. Sends from the account that received it. Replying to a business address
   from a personal Gmail is a real mistake and an invisible one.
3. Never invents a recipient. To/Cc come from the original message's
   Reply-To or From, never from anything a model or a heuristic produced.

Two sends are not replies and get `build_message` instead: the intake
welcome (to the address the person typed) and Write on a notification
(2026-10-19: to the contact's primary email as the store holds it). Both
are exactly one recipient chosen before this module is reached, never by
a model and never typed on the page.

The caller is responsible for the human having actually seen and approved
the text. Nothing in here should ever be reached without that.
"""

import base64
import email
import html as html_module
import imaplib
import re
import smtplib
import ssl
import time
from email.message import EmailMessage
from email.utils import (formataddr, formatdate, make_msgid, parseaddr,
                         parsedate_to_datetime)

from googleapiclient.errors import HttpError

from . import config, mark_read

SMTP_TIMEOUT = 30


class SendError(RuntimeError):
    """Something the caller should show the reader, verbatim."""


# ---------------------------------------------------------------------------
# Links, and the one source they are rendered from.
#
# The reply box holds one thing: text with [words](url) where a link goes.
# Neither recipient ever sees that syntax — both renderings below are
# derived from it at send time:
#
#     box     Grab a slot [here](https://bit.ly/Meet-Guy).
#     plain   Grab a slot here <https://bit.ly/Meet-Guy>.
#     html    Grab a slot <a href="...">here</a>.
#
# **One source, two renderings, generated together.** That is the whole
# rule. The moment the HTML is authored separately from the text, they
# drift, and they drift invisibly: you cannot see which of the two any
# given recipient was shown. Anything added here must extend both
# functions or neither.
#
# The plain part is not a fallback, it is the truthful copy: a reader with
# images and HTML off sees exactly the words and exactly the addresses.
# That is also why the URL survives into it rather than being dropped —
# "click here" with no here is what a phishing mail looks like.

# Everything up to the closing bracket, whatever it is. This used to
# insist on a URL with no spaces, and a URL WITH one — a paste that caught
# a trailing word, most likely — simply did not match, so the raw
# [words](url) went out in the mail. **Brackets must never reach a
# recipient**, so the pattern matches anything shaped like a link and the
# decisions about it are made below, where they can be seen.
LINK_RE = re.compile(r"\[([^\]\n]+)\]\(([^)\n]*)\)")

# Only these may become an href. A draft is written by a model from a
# message a stranger sent, so "what can end up in an anchor" is a question
# with an attacker in it: javascript:, data: and file: are not links.
SAFE_SCHEME_RE = re.compile(r"^(?:https?|mailto):", re.I)


def clean_url(url):
    """The address as it should appear, or "" if there is nothing usable.

    Spaces are the interesting case. A URL cannot contain one, so a space
    here means a paste picked up a neighbouring word or the address was
    typed with a slip. Encoding it keeps the link a link — the alternative,
    refusing to match, is what put literal brackets in a real reply.
    """
    url = (url or "").strip()
    if not url:
        return ""
    return re.sub(r"\s+", "%20", url)


def render_plain(body):
    """The text part. [words](url) becomes words <url>.

    Angle brackets because that is the convention every mail client
    linkifies, and because it keeps the address visible next to the words
    that promised it.

    Three outcomes and none of them shows a bracket: a usable address
    becomes a link, an address we will not link becomes plain text beside
    the words, and no address at all leaves just the words.
    """
    def one(match):
        text, url = match.group(1), clean_url(match.group(2))
        if not url:
            return text
        if not SAFE_SCHEME_RE.match(url):
            return f"{text} ({url})"   # shown, never linked
        return f"{text} <{url}>"
    return LINK_RE.sub(one, body)


def render_html(body):
    """The HTML part, from the same text.

    Escaped first and substituted second, never the other way round: a
    reply quoting `<div>` or an address with an & in it must not be able
    to write markup into the message. Newlines become <br> rather than
    relying on white-space:pre-wrap, because a client that strips the
    style attribute would otherwise run the whole reply into one line.
    """
    escaped = html_module.escape(body, quote=True)

    def one(match):
        text, url = match.group(1), clean_url(match.group(2))
        # The URL is escaped text at this point; unescape only to judge
        # the scheme, never to emit.
        if not url:
            return text
        if not SAFE_SCHEME_RE.match(html_module.unescape(url)):
            return f"{text} ({url})"   # shown as text, never an anchor
        return f'<a href="{url}">{text}</a>'

    linked = LINK_RE.sub(one, escaped)
    return ("<div>" + linked.replace("\n", "<br>\n") + "</div>")


def smtp_settings(account, env):
    """SMTP host/port for an IMAP account, from .env.

    Kept separate from the IMAP settings rather than guessed from them: the
    submission host is often not the mailbox host, and a wrong guess here
    fails at the moment someone presses send on a real message.
    """
    prefix = "MAILROOM_SMTP_" + account["key"].upper().replace("-", "_")
    host = env.get(f"{prefix}_HOST")
    if not host:
        raise SendError(
            f"{account['key']}: no SMTP server configured. Add to .env:\n"
            f"  {prefix}_HOST=smtp.example.com\n"
            f"  {prefix}_PORT=587\n"
            f"The mailbox password already there is reused for sending.")
    return {
        "host": host,
        "port": int(env.get(f"{prefix}_PORT") or 587),
    }


def reply_recipients(original):
    """Who a reply goes to. Reply-To wins over From, per RFC 5322.

    Only ever the original's own headers. Nothing here accepts an address
    from a caller, so no generated text can redirect a reply.
    """
    people = original.get("reply_to") or original.get("from") or []
    to = [p.get("email") for p in people if p.get("email")]
    if not to:
        raise SendError("the original message has no address to reply to")
    return to


def reply_cc(original, wanted):
    """Which addresses this reply may cc. Only ones already on the message.

    The rule above is unchanged and this is why it is worded the way it
    is: recipients come from the archived original and nowhere else. A
    caller may *narrow* that list — the tick boxes in the page do exactly
    that — and may not add to it. Nothing here accepts an address that is
    not already in the original's own To or Cc header, so no caller,
    heuristic or model can put a new person on a reply.

    To as well as Cc since 2026-09-25, the way Reply All works: Nelson
    wrote to Rieko and cc'd Guy, and a reply that could keep only the Cc
    line went to Nelson alone. The others on To go out as Cc.

    An address that is not on the message is refused rather than dropped:
    sending to fewer people than the page just showed you is its own bad
    surprise, and a silent drop is how you find out weeks later.
    """
    allowed = {}
    for person in (original.get("to") or []) + (original.get("cc") or []):
        email = (person.get("email") or "").strip()
        if email:
            allowed.setdefault(email.lower(), email)

    keep, refused = [], []
    for address in wanted or []:
        key = str(address).strip().lower()
        if key not in allowed:
            refused.append(str(address))
        elif allowed[key] not in keep:
            keep.append(allowed[key])
    if refused:
        raise SendError(
            "not on the message being replied to, so they cannot be cc'd: "
            + ", ".join(refused))
    return keep


def reply_subject(original):
    subject = (original.get("subject") or "").strip()
    if not subject:
        return "Re:"
    return subject if re.match(r"^re:", subject, re.I) else f"Re: {subject}"


def build_reply(original, body, from_name, from_address, to=None, cc=None,
                html=False):
    """Assemble the MIME message.

    Plain text always. An HTML alternative as well when `html` is set and
    the body actually contains a link — a multipart message for text with
    no links in it is two copies of the same thing and a worse deal for
    every plain-text reader.

    Both parts come from `body` through render_plain/render_html, so there
    is no path where one is edited and the other is not. The plain part is
    first, which is what multipart/alternative means by least-preferred:
    clients that render HTML take the second.
    """
    message = EmailMessage()
    message["From"] = (formataddr((from_name, from_address)) if from_name
                       else from_address)
    message["To"] = ", ".join(to or reply_recipients(original))
    if cc:
        message["Cc"] = ", ".join(cc)
    message["Subject"] = reply_subject(original)
    message["Date"] = formatdate(localtime=True)
    domain = from_address.split("@")[-1] if "@" in from_address else None
    message["Message-ID"] = make_msgid(domain=domain)

    # Threading. Without these the reply starts a new conversation in every
    # client, which looks to the recipient like you ignored them and wrote
    # separately about the same thing.
    parent = original.get("message_id_raw") or original.get("message_id")
    if parent:
        bare = f"<{parent.strip('<>')}>"
        message["In-Reply-To"] = bare
        refs = original.get("references") or ""
        message["References"] = (f"{refs} {bare}".strip() if refs else bare)

    plain = render_plain(body)
    message.set_content(plain)
    if html and LINK_RE.search(body):
        message.add_alternative(render_html(body), subtype="html")
    return message


def build_welcome(to_address, subject, body, from_name, from_address):
    """A welcome mail to someone who filled in the intake form.

    The one message here that is not a reply, so it gets its own builder
    and its own narrowness: exactly one recipient, no Cc, no Bcc, and no
    threading headers to borrow. Who that recipient is was decided by the
    person typing their own address into the form — welcome.py passes it
    and nothing else — and never by a caller, a model or the page. The
    body is Guy's template with the person's first name in it, rendered
    through the same render_plain / render_html pair as a reply, so the
    links follow the same rules (allowlisted schemes, escape first).
    """
    return build_message(to_address,
                         " ".join(str(subject or "").split()) or "Hello",
                         body, from_name, from_address, html=True)


def single_address(address):
    """One bare address, or SendError. No list, no name, no brackets."""
    address = str(address or "").strip()
    if (not re.fullmatch(r"[^@\s,;<>\"]+@[^@\s,;<>\"]+\.[^@\s,;<>\"]+",
                         address)):
        raise SendError(f"not a single usable address: {address!r}")
    return address


def build_message(to_address, subject, body, from_name, from_address,
                  html=False):
    """A new message to one person: not a reply, so no threading headers.

    Shared by the welcome mail and Write on a notification (2026-10-19).
    Who `to_address` is was decided before this is called — the address a
    person typed into the form, or a contact's own primary email read from
    the store — and this only insists that it is exactly one address. No
    Cc, no Bcc. The body goes through render_plain / render_html like a
    reply's, with the HTML part only when there is a link to make one.
    """
    to_address = single_address(to_address)
    message = EmailMessage()
    message["From"] = (formataddr((from_name, from_address)) if from_name
                       else from_address)
    message["To"] = to_address
    message["Subject"] = " ".join(str(subject or "").split())
    message["Date"] = formatdate(localtime=True)
    domain = from_address.split("@")[-1] if "@" in from_address else None
    message["Message-ID"] = make_msgid(domain=domain)
    message.set_content(render_plain(body))
    if html and LINK_RE.search(body):
        message.add_alternative(render_html(body), subtype="html")
    return message


def dispatch(account, message, env):
    """Send a built message from `account`, and file the copy where SMTP
    leaves none. Returns (sent_id, filed, filed_to, filing_error).

    The one delivery path for a reply and a welcome alike, so the rule
    below lives in one place.
    """
    if account.get("route") == "gmail":
        sent_id = send_gmail(account, message)
        # Gmail's own send files the copy into SENT. Nothing to append.
        return sent_id, True, "SENT", None

    creds = config.imap_credentials(account)
    settings = smtp_settings(account, env)
    sent_id = send_smtp(account, creds, settings, message)

    # THE MAIL HAS GONE. Nothing from here on may raise out of this
    # function: a message that was delivered and then failed to be filed
    # is a send that succeeded, and reporting it as a failure would be the
    # worse of the two lies. Hence the bare except as well as FilingError
    # — an unforeseen fault filing the copy must not rewrite what we say
    # about the delivery.
    try:
        filed_to = file_to_sent(account, creds, message,
                                env.get(config.env_prefix(account["key"])
                                        + "_SENT"))
        return sent_id, True, filed_to, None
    except FilingError as exc:
        return sent_id, False, None, str(exc)
    except Exception as exc:                    # noqa: BLE001 — see above
        return sent_id, False, None, f"unexpected error filing the copy: {exc}"


def send_gmail(account, message, interactive=False):
    """users().messages().send. Returns the new message's id.

    The credential comes from mark_read, which raises MarkError. Translated
    here rather than left to escape: a caller of this module should only
    ever have to catch SendError.
    """
    try:
        service = mark_read._service(account, interactive=interactive)
    except mark_read.MarkError as exc:
        raise SendError(str(exc))
    raw = base64.urlsafe_b64encode(message.as_bytes()).decode()
    try:
        sent = service.users().messages().send(
            userId="me", body={"raw": raw}).execute()
    except HttpError as exc:
        raise SendError(f"{account['key']}: Gmail refused to send it: {exc}")
    return sent.get("id")


def send_smtp(account, creds, settings, message):
    """SMTP submission. STARTTLS on 587, implicit TLS on 465."""
    context = ssl.create_default_context()
    host, port = settings["host"], settings["port"]
    try:
        if port == 465:
            server = smtplib.SMTP_SSL(host, port, timeout=SMTP_TIMEOUT,
                                      context=context)
        else:
            server = smtplib.SMTP(host, port, timeout=SMTP_TIMEOUT)
    except OSError as exc:
        raise SendError(f"{account['key']}: cannot reach {host}:{port} — {exc}")
    try:
        if port != 465:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
        server.login(creds["user"], creds["password"])
        server.send_message(message)
    except smtplib.SMTPAuthenticationError as exc:
        raise SendError(f"{account['key']}: the mail server rejected the "
                        f"login — {exc}")
    except (smtplib.SMTPException, OSError) as exc:
        raise SendError(f"{account['key']}: sending failed — {exc}")
    finally:
        try:
            server.quit()
        except (smtplib.SMTPException, OSError):
            pass
    return message["Message-ID"]


# ---------------------------------------------------------------------------
# Filing the sent copy. THE THIRD MAILBOX WRITE, and the narrowest of them.
#
# Asked for 2026-09-05, after a reply sent from an IMAP account on 31 August
# was delivered to its recipient and left no trace anywhere the sender could
# see it. SMTP is submission and nothing else: it hands the message to a
# server for delivery and never files a copy. Gmail has no such gap —
# users().messages().send puts the message in SENT by itself — so this is
# only ever reached for the IMAP accounts.
#
# What makes it safe to add to a two-write invariant:
#
#   * It appends ONE message: the exact bytes just accepted by the SMTP
#     server, into the Sent folder, flagged \Seen. Nothing is read back,
#     nothing is deleted, moved, flagged or labelled, and no other message
#     is touched.
#   * It runs only AFTER delivery has succeeded. It cannot cause a send.
#   * If it fails, THE SEND STILL SUCCEEDED. That is why FilingError does
#     not inherit from SendError: a caller that treats a filing failure as
#     a send failure would tell you a mail did not go when it did, which is
#     the worse of the two lies. The journal records `filed: false` and the
#     reason instead.

class FilingError(RuntimeError):
    """The mail went; the copy of it did not. Never a send failure."""


# Server-side names for "Sent", across the mail clients that have touched
# these mailboxes. Deliberately a closed list: a pattern like /sent/i also
# matches "Sent by newsletter" and would file a reply into a folder nobody
# reads.
SENT_NAMES = re.compile(
    r"^(?:inbox[./])?"
    r"(?:sent(?:\s+(?:messages|items|mail))?"
    r"|verzonden(?:\s+items)?"
    r"|gesendet(?:\s+objekte)?)$", re.I)

_LIST_RE = re.compile(rb'^\(([^)]*)\)\s+("[^"]*"|\S+)\s+(.*)$')


def _mailbox_names(imap):
    """Every mailbox on the server, decoded, in the order it listed them."""
    try:
        typ, boxes = imap.list()
    except Exception as exc:                    # noqa: BLE001
        raise FilingError(f"could not list mailboxes: {exc}")
    if typ != "OK":
        raise FilingError(f"could not list mailboxes: {typ}")
    names = []
    for raw in boxes or []:
        if not raw:
            continue
        match = _LIST_RE.match(raw if isinstance(raw, bytes) else bytes(raw))
        if not match:
            continue
        names.append(match.group(3).decode(errors="replace").strip().strip('"'))
    return names


def find_sent_mailbox(imap, override=None):
    """Which folder the mail client is actually filing sent mail into.

    Neither of this project's IMAP servers advertises SPECIAL-USE, so the
    \\Sent flag cannot be asked for and the name has to be recognised. Both
    accounts carry *two* plausible folders — "Sent Messages" and "Sent" —
    and only one of them is live: on the business account "Sent" was last
    written to in October 2022 while "Sent Messages" has mail from this
    month. Filing into the stale one would satisfy the code and still leave
    nothing where anybody looks.

    So the tie is broken on evidence rather than on a preferred spelling:
    the candidate holding the most recently dated message wins, and message
    count breaks a tie in that. An explicit MAILROOM_IMAP_<KEY>_SENT always
    wins over both.
    """
    if override:
        return override

    best, best_key = None, None
    for name in _mailbox_names(imap):
        if not SENT_NAMES.match(name):
            continue
        try:
            typ, data = imap.select(f'"{name}"', readonly=True)   # EXAMINE
            if typ != "OK":
                continue
            total = int(data[0])
        except Exception:                       # noqa: BLE001
            continue
        newest = ""
        if total:
            try:
                typ, fetched = imap.fetch(
                    str(total), "(BODY.PEEK[HEADER.FIELDS (DATE)])")
                if typ == "OK" and fetched and fetched[0]:
                    header = email.message_from_bytes(fetched[0][1])
                    parsed = parsedate_to_datetime(header.get("Date") or "")
                    newest = parsed.isoformat()
            except Exception:                   # noqa: BLE001
                newest = ""
        key = (newest, total)
        if best_key is None or key > best_key:
            best, best_key = name, key

    if best is None:
        raise FilingError(
            "no Sent folder found on the server. Set "
            "MAILROOM_IMAP_<KEY>_SENT in .env to name it.")
    return best


def file_to_sent(account, creds, message, override=None):
    """APPEND the message just sent into this account's Sent folder.

    Returns the folder it was filed into. Raises FilingError, which the
    caller must not confuse with a send that failed.
    """
    host = creds.get("host")
    port = int(creds.get("port") or 993)
    try:
        server = imaplib.IMAP4_SSL(
            host, port, ssl_context=ssl.create_default_context(),
            timeout=SMTP_TIMEOUT)
    except OSError as exc:
        raise FilingError(f"cannot reach {host}:{port} — {exc}")
    try:
        try:
            server.login(creds["user"], creds["password"])
        except imaplib.IMAP4.error as exc:
            raise FilingError(f"the mail server rejected the login — {exc}")

        mailbox = find_sent_mailbox(server, override)
        # imaplib.append does NOT quote the mailbox name, and every folder
        # this files into has a space in it ("Sent Messages"). Unquoted, the
        # server reads the second word as the flag list and the APPEND fails.
        try:
            typ, data = server.append(
                f'"{mailbox}"', r"(\Seen)",
                imaplib.Time2Internaldate(time.time()),
                message.as_bytes())
        except Exception as exc:                # noqa: BLE001
            raise FilingError(f"APPEND to {mailbox!r} failed: {exc}")
        if typ != "OK":
            raise FilingError(f"APPEND to {mailbox!r} refused: {typ} {data}")
        return mailbox
    finally:
        try:
            server.logout()
        except Exception:                       # noqa: BLE001
            pass
