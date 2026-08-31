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
  IMAP    SMTP submission over TLS, credentials from .env.

It cannot delete, trash, archive, move, label, or create a draft. It sends
one message that you wrote and pressed send on, to recipients taken from
the message being replied to. There is no bulk path and no scheduling.

Three things it always does, because a reply that gets these wrong is
worse than no reply:

1. Threads properly. In-Reply-To and References are set from the original,
   so the answer lands in the conversation instead of starting a new one.
2. Sends from the account that received it. Replying to a business address
   from a personal Gmail is a real mistake and an invisible one.
3. Never invents a recipient. To/Cc come from the original message's
   Reply-To or From, never from anything a model or a heuristic produced.

The caller is responsible for the human having actually seen and approved
the text. Nothing in here should ever be reached without that.
"""

import base64
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid, parseaddr

from googleapiclient.errors import HttpError

from . import mark_read

SMTP_TIMEOUT = 30


class SendError(RuntimeError):
    """Something the caller should show the reader, verbatim."""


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
    not already in the original's own Cc header, so no caller, heuristic
    or model can put a new person on a reply.

    An address that is not on the message is refused rather than dropped:
    sending to fewer people than the page just showed you is its own bad
    surprise, and a silent drop is how you find out weeks later.
    """
    allowed = {}
    for person in original.get("cc") or []:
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


def build_reply(original, body, from_name, from_address, to=None, cc=None):
    """Assemble the MIME message. Plain text only, deliberately.

    No HTML part: the archive stores body_text, replies are written as
    text, and a two-part message would mean maintaining two renderings of
    the same words with the quoting rules that come with it.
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

    message.set_content(body)
    return message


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
