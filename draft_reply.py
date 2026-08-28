#!/usr/bin/env python3
"""Draft one reply to one archived message with the Anthropic API.

    ./venv/bin/python draft_reply.py --id '<message-id>'
    ./venv/bin/python draft_reply.py --id '<message-id>' --dry-run
    ./venv/bin/python draft_reply.py --id '<message-id>' --tone warm

This is the second script in the repo that sends message content off this
machine, after summarise_chat.py, and it follows the same rules. It is
worth being explicit about why a draft is allowed here at all, because
the page has said "never auto-drafted" from the beginning and that
sentence stays true:

  Nothing calls this on its own. It runs when someone presses a button on
  one message, and what comes back lands in the reply box as text to edit.
  It is not stored, not queued, and not sent — sending is send_mail.py,
  still needs the whole message and the recipient on screen, and still
  refuses anything without an explicit confirmation. A draft is a
  suggestion in a text box, which is the same standing the four canned
  scaffolds have always had.

Guards, in order:

1. The message passes through mailroom.redact before it is sent. That is
   the pass CLAUDE.md requires before any message text reaches an API.
   It is best-effort and says so: an unlabelled secret can survive, and
   the tally of what was removed is returned with the draft so the reader
   can see a redaction happened.
2. --dry-run prints exactly what would be sent, redacted, and calls
   nothing. Use it the first time.
3. The API key comes from .env only, never from the repo or an argument.
4. Only the message being replied to is sent. Not the thread, not the
   archive, not the CRM record, not another mailbox. One message.
5. Nothing is written anywhere. No file, no mailbox, no draft folder.

The sender's words are in what gets sent. They did not agree to that.
Worth remembering when choosing which mail to draft a reply to.
"""

import argparse
import json
import os
import sys

from mailroom.redact import redact_text
# One code path for the key, the call and the tolerant parse. Two copies
# of this drift, and the one that drifts is the one nobody is looking at.
from summarise_chat import (SummariseError, call_model, extract_json,
                            api_key)                        # noqa: F401

ROOT = os.path.dirname(os.path.abspath(__file__))
MESSAGES_FILE = os.path.join(ROOT, "data", "messages.json")

DEFAULT_MODEL = "claude-opus-5"
# Enough for a long mail, short of a whole newsletter. A reply to
# something past this length is answering the top of it anyway.
MAX_BODY = 6000

TONES = {
    "neutral": "plain and businesslike",
    "warm": "warm and personal, but not effusive",
    "brief": "as short as the question allows, one or two sentences",
}

# The four openings the page has always offered, as instructions rather
# than as constants. Same four intentions; the words now come from the
# message instead of from a fixed sentence, which is the whole point —
# "Thanks for this, received and noted" answered every mail identically.
#
# Each one still says what NOT to do, because the failure mode of a stance
# is overshooting it: an acknowledgement that accepts, a decline that
# explains itself into a negotiation.
INTENTS = {
    "ack": "Acknowledge what they sent and say it is noted, referring to "
           "what it actually was. Commit to nothing, propose nothing, and "
           "do not offer to do anything.",
    "yes": "Agree to what they asked. Say what you are agreeing to, in "
           "their terms, so it is clear you read it. Do not invent a date, "
           "a price or a scope they did not state — leave any of those as "
           "a gap.",
    "more": "Ask for what you would actually need before picking this up, "
            "drawn from what is missing in their message rather than a "
            "general request for detail. One or two specific questions, "
            "not a list.",
    "no": "Decline, warmly and briefly. Name what you are declining so it "
          "does not read as a form reply. Give no reason you cannot "
          "support from the message, and do not soften it into a maybe.",
}

PROMPT = """You are drafting a reply that Guy van Koolwijk will edit and
send himself from his own mail client. You are not sending anything.

Some strings in the message below were replaced with [REDACTED:kind]
markers before you saw them. Treat those as removed. Never guess what
they were, never refer to them, and never reproduce the marker in the
reply.

Write the reply in {language_name}. Match the register of the message you
are answering. The tone should be {tone}.
{intent}
Rules, all of them load-bearing:

- Answer only what the message actually asks or says. If it asks a
  question you cannot answer from the message alone, write the reply so
  that Guy fills in the answer, and mark the gap as [...].
- Invent nothing. No dates, no prices, no commitments, no names, no
  facts that are not in the message. If the sender proposes a time, you
  may acknowledge it, but you may not accept on Guy's behalf — leave the
  decision as a gap for him.
- Do not apologise on his behalf, and do not thank anyone twice.
- No subject line, no "Dear Sir/Madam", no signature block beyond the
  sign-off. Greeting, body, sign-off. Three short paragraphs at most.
- Sign off as Guy.
- Plain text. No markdown, no bullet characters, no headings.

Return ONLY a JSON object, no prose around it:

  "reply":    the full draft, greeting and sign-off included, with real
              newlines
  "language": "nl" or "en", whichever you wrote in
  "gaps":     array of short notes on anything you left for Guy to fill
              in, may be empty
  "unanswerable": true if the message does not actually need a reply
              (a receipt, a no-reply notification, a newsletter), else
              false

The message:

---
From: {sender}
Subject: {subject}
---

{body}
"""

LANGUAGE_NAMES = {"nl": "Dutch", "en": "English"}

# All four openings in one call rather than four.
#
# The page wants them ready before anything is pressed, so the cost of
# doing this the obvious way is four requests per message on every load.
# One request returning four short replies is a quarter of that, and the
# model reads the message once instead of four times — which also makes
# the four consistent with each other, since they are written together.
OPENINGS_PROMPT = """You are drafting four alternative replies that Guy van
Koolwijk will pick between, edit, and send himself. You are not sending
anything.

Some strings in the message below were replaced with [REDACTED:kind]
markers before you saw them. Treat those as removed, never guess what they
were, and never reproduce a marker in any reply.

Write all four in {language_name}, matching the register of the message.
Each one is a complete short reply: greeting, one or two sentences,
sign-off as Guy. Plain text, no markdown, no subject line.

The four, and what each must and must not do:

  "ack"  — Acknowledge what they sent, referring to what it actually was.
           Commit to nothing, propose nothing, offer nothing.
  "yes"  — Agree to what they asked, saying what you are agreeing to in
           their terms so it is clear you read it. Do not invent a date, a
           price or a scope they did not state; leave any of those as
           [...] for Guy to fill in.
  "more" — Ask for what you would actually need before picking this up,
           drawn from what is missing in their message. One or two
           specific questions, not a general request for detail.
  "no"   — Decline, warmly and briefly. Name what you are declining so it
           does not read as a form reply. Give no reason you cannot
           support from the message, and do not soften it into a maybe.

Invent nothing anywhere. No facts, names, dates or commitments that are
not in the message.

Return ONLY a JSON object, no prose around it:

  "ack": "...", "yes": "...", "more": "...", "no": "...",
  "language": "nl" or "en",
  "unanswerable": true if this message plainly needs no reply at all
                  (a receipt, a no-reply notification, a newsletter),
                  else false

The message:

---
From: {sender}
Subject: {subject}
---

{body}
"""


def load_messages(path=MESSAGES_FILE):
    """The archive. Raises SummariseError with something readable."""
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle).get("messages", [])
    except FileNotFoundError:
        raise SummariseError(
            f"no archive at {os.path.relpath(path, ROOT)}. "
            f"Run fetch_mail.py first.")
    except ValueError as exc:
        raise SummariseError(f"{os.path.relpath(path, ROOT)} will not "
                             f"parse: {exc}")


def message_for(message_id, messages):
    """By Message-ID, then source id, then the raw <...> form.

    Three keys because the page has three names for the same message and
    has already sent the wrong one once. Accepting all of them is cheaper
    than a caller having to know which is which.
    """
    for key in ("message_id", "source_id", "message_id_raw"):
        for message in messages:
            if message.get(key) == message_id:
                return message
    return None


def sender_of(message):
    """A name to address, never an address.

    `from` in the archive is a list of {name, email}; the greeting wants
    the name, and the address would be redacted out of the body anyway,
    so sending it here would only put it back.
    """
    people = message.get("from") or []
    if isinstance(people, str):                 # older records
        return people.split("<", 1)[0].strip().strip('"') or "(unknown)"
    for person in people:
        name = (person.get("name") or "").strip().strip('"')
        if name:
            return name
    return "(unknown sender)"


def build_prompt(message, language="en", tone="neutral", intent=None):
    """The exact bytes that would leave this machine, and the tally of what
    was removed to make them. Returns (prompt, tally).

    Redaction happens here rather than in the caller so that no path to
    the API exists that has not been through it.
    """
    body = message.get("body_text") or message.get("snippet") or ""
    body = body[:MAX_BODY]
    body, tally = redact_text(body)
    subject, subject_hits = redact_text(message.get("subject") or "")
    for kind, count in subject_hits.items():
        tally[kind] = tally.get(kind, 0) + count

    stance = INTENTS.get(intent)
    prompt = PROMPT.format(
        language_name=LANGUAGE_NAMES.get(language, "English"),
        tone=TONES.get(tone, TONES["neutral"]),
        intent=(f"\nThe reply must take this position: {stance}\n"
                if stance else ""),
        sender=sender_of(message),
        subject=subject or "(no subject)",
        body=body or "(no body stored)")
    return prompt, tally


def draft(message, language="en", tone="neutral", model=DEFAULT_MODEL,
          intent=None):
    """One draft. Returns a dict the page can render as-is."""
    prompt, tally = build_prompt(message, language, tone, intent)
    result, _response = call_model(prompt, model=model, max_tokens=1200)

    text = (result.get("reply") or "").strip()
    if not text:
        raise SummariseError("the model returned no reply text")
    # A marker in the draft would be pasted into a real mail. The prompt
    # forbids it; this is the check that it was obeyed.
    if "[REDACTED:" in text:
        raise SummariseError(
            "the draft repeated a redaction marker, so it was discarded. "
            "Try again, or write this one by hand.")

    return {
        "reply": text,
        "language": result.get("language") or language,
        "gaps": result.get("gaps") or [],
        "unanswerable": bool(result.get("unanswerable")),
        "redacted": tally,
        "model": model,
        "intent": intent or "",
    }


def openings(message, language="en", model=DEFAULT_MODEL):
    """The four openings for one message, in one call.

    Same guards as draft(): redaction happens in the prompt builder, and a
    reply that echoes a marker back is dropped rather than returned. A
    dropped one falls back to nothing — the page has its canned sentence
    for that slot and will use it.
    """
    body = message.get("body_text") or message.get("snippet") or ""
    body, tally = redact_text(body[:MAX_BODY])
    subject, subject_hits = redact_text(message.get("subject") or "")
    for kind, count in subject_hits.items():
        tally[kind] = tally.get(kind, 0) + count

    prompt = OPENINGS_PROMPT.format(
        language_name=LANGUAGE_NAMES.get(language, "English"),
        sender=sender_of(message),
        subject=subject or "(no subject)",
        body=body or "(no body stored)")

    result, _response = call_model(prompt, model=model, max_tokens=1600)

    out = {}
    for key in ("ack", "yes", "more", "no"):
        text = (result.get(key) or "").strip()
        if text and "[REDACTED:" not in text:
            out[key] = text
    if not out:
        raise SummariseError("the model returned no usable openings")

    return {
        "openings": out,
        "language": result.get("language") or language,
        "unanswerable": bool(result.get("unanswerable")),
        "redacted": tally,
        "model": model,
    }


def main():
    parser = argparse.ArgumentParser(
        description="Draft a reply to one archived message.")
    parser.add_argument("--id", required=True,
                        help="Message-ID or source id of the message")
    parser.add_argument("--language", default="en", choices=["en", "nl"])
    parser.add_argument("--tone", default="neutral", choices=sorted(TONES))
    parser.add_argument("--intent", default=None, choices=sorted(INTENTS),
                        help="the position the reply should take")
    parser.add_argument("--openings", action="store_true",
                        help="all four openings in one call")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--dry-run", action="store_true",
                        help="print what would be sent and call nothing")
    args = parser.parse_args()

    try:
        messages = load_messages()
        message = message_for(args.id, messages)
        if not message:
            raise SummariseError(f"no archived message with id {args.id}")

        if args.dry_run:
            prompt, tally = build_prompt(message, args.language,
                                         args.tone, args.intent)
            print(prompt)
            print("\n--- removed before sending ---")
            print(json.dumps(tally, indent=2) if tally else "nothing matched")
            return 0

        result = (openings(message, args.language, args.model)
                  if args.openings
                  else draft(message, args.language, args.tone, args.model,
                             args.intent))
    except SummariseError as exc:
        sys.stderr.write(f"draft_reply: {exc}\n")
        return 1

    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
