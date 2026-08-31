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
import html as html_module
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
