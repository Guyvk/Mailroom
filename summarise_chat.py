#!/usr/bin/env python3
"""Summarise one WhatsApp chat with the Anthropic API.

    ./venv/bin/python summarise_chat.py --contact jackson-ebd425
    ./venv/bin/python summarise_chat.py --contact jackson-ebd425 --dry-run
    ./venv/bin/python summarise_chat.py --list

This is the ONLY script in the repo that sends message content off this
machine, and it does so for one contact at a time, when asked. Everything
else — the mail archive, the calendar, the WhatsApp index — is local.

Guards, in order:

1. The transcript passes through mailroom.redact before it is sent. That
   is the pass CLAUDE.md required before any message text reaches an API.
   It is not perfect and says so: an unlabelled secret can survive.
2. --dry-run prints exactly what would be sent, redacted, and calls
   nothing. Use it the first time.
3. The API key comes from .env only, never from the repo or an argument.
4. Nothing is written to contacts.json here. The result is printed as
   JSON; the CRM tab stores it as a local edit and apply_edits.py writes
   it behind a backup, like every other change.

What the other person said is in what gets sent. They did not agree to
that. Worth remembering when choosing which chats to run.
"""

import argparse
import json
import os
import sys
from datetime import datetime, timezone

from mailroom import whatsapp
from mailroom.redact import redact_text, summarise as fold_tally

ROOT = os.path.dirname(os.path.abspath(__file__))
CONTACTS_FILE = os.path.join(ROOT, "contacts.json")
WHATSAPP_FILE = os.path.join(ROOT, "whatsapp.json")

DEFAULT_MODEL = "claude-opus-5"
MAX_CHARS = 60000

OWN_NAMES = {"guy", "guy van koolwijk", "guy v", "gvk", "you"}

PROMPT = """You are reading a WhatsApp conversation to build a CRM profile.

The chat is between Guy van Koolwijk and one other person. Some strings
have been replaced with [REDACTED:kind] markers before you saw them —
treat those as removed, never guess what they were.

Return ONLY a JSON object, no prose around it, with these keys:

  "profile": array of 3-6 short factual bullets that make clear who this
             person is to Guy. Who they are, how they know each other,
             what they work on together, and where things stand now. Each
             bullet one sentence, no adjectives, no speculation.
  "company": their organisation, or null if never stated
  "role":    their job or what they do, or null
  "location": city or country if clearly stated, else null
  "projects": array of named projects or ventures discussed, may be empty
  "topics":  array of up to 6 recurring subjects, lowercase short phrases
  "language": main language of the conversation
  "relationship": one of "client", "collaborator", "friend", "prospect",
             "supplier", "unclear"
  "open_threads": array of things left unresolved at the end of the chat,
             may be empty

Rules. Only state what the conversation supports; use null or an empty
array rather than inferring. Do not include anything from a redaction
marker. Do not quote messages.

CONVERSATION:
"""


def load(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError) as exc:
        sys.exit(f"cannot read {os.path.basename(path)}: {exc}")


def api_key():
    """From .env only. Never an argument, never the repo."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if key:
        return key
    path = os.path.join(ROOT, ".env")
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line.startswith("ANTHROPIC_API_KEY="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return None


def chat_for(contact_id, chats):
    for chat in chats:
        if contact_id in (chat.get("contact_ids") or []):
            return chat
    return None


class SummariseError(RuntimeError):
    """Something the caller should show the reader, verbatim."""


def extract_json(text):
    """Parse the model's reply, tolerantly.

    Three attempts, cheapest first: the whole reply, the inside of a fenced
    block, then the outermost {...}. A model asked for bare JSON usually
    returns bare JSON, but "usually" is not a thing to build an error
    message around — and the previous version reported only "model did not
    return JSON", which says nothing about which of these failed.
    """
    text = (text or "").strip()
    if not text:
        raise SummariseError("the model returned an empty reply")

    try:
        return json.loads(text)
    except ValueError:
        pass

    if "```" in text:
        parts = text.split("```")
        if len(parts) >= 2:
            block = parts[1]
            if block.lower().startswith("json"):
                block = block[4:]
            try:
                return json.loads(block.strip())
            except ValueError:
                pass

    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except ValueError:
            pass

    raise SummariseError(
        "the model did not return JSON. It said:\n\n" + text[:600])


def call_model(prompt_body, model=DEFAULT_MODEL, max_tokens=2000):
    """One API call. Raises SummariseError with something readable.

    No assistant prefill: it is the usual way to force a JSON-shaped reply,
    but this model rejects a conversation that does not end with a user
    turn. The tolerant parse in extract_json() covers the same ground from
    the other side.
    """
    key = api_key()
    if not key:
        raise SummariseError(
            "no ANTHROPIC_API_KEY in .env. Add a line:\n"
            "  ANTHROPIC_API_KEY=sk-ant-...")
    try:
        import anthropic
    except ImportError:
        raise SummariseError("the anthropic package is not installed:\n"
                             "  ./venv/bin/pip install anthropic")

    client = anthropic.Anthropic(api_key=key)
    try:
        response = client.messages.create(
            model=model, max_tokens=max_tokens,
            messages=[{"role": "user", "content": prompt_body}])
    except Exception as exc:                    # network, auth, quota
        raise SummariseError(f"{type(exc).__name__}: {exc}")

    reply = "".join(part.text for part in response.content
                    if getattr(part, "type", "") == "text")

    if response.stop_reason == "max_tokens":
        raise SummariseError(
            f"the model's reply was cut off at {max_tokens} tokens, so the "
            f"JSON is incomplete. Try again, or raise max_tokens.")

    return extract_json(reply), response


def summarise(chat, model=DEFAULT_MODEL):
    """Redact, send, parse. The one path both the CLI and serve.py use."""
    clean, tally, trimmed, total = build_payload(chat)
    profile, response = call_model(PROMPT + clean, model=model)
    profile["_meta"] = {
        "source": "whatsapp",
        "chat": chat["title"],
        "messages_read": total,
        "trimmed": trimmed,
        "redacted": fold_tally([tally]),
        "model": model,
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    return profile


def build_payload(chat):
    """Redacted transcript plus the tally of what was removed."""
    text = whatsapp.read_export(chat["path"])
    if not text:
        sys.exit(f"cannot read the export at {chat['path']}")
    parsed = whatsapp.parse(text)
    body, trimmed = whatsapp.transcript(parsed["messages"], MAX_CHARS)
    clean, tally = redact_text(body)
    return clean, tally, trimmed, len(parsed["messages"])


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--contact", help="contact id from contacts.json")
    parser.add_argument("--list", action="store_true",
                        help="show contacts that have a chat, and exit")
    parser.add_argument("--dry-run", action="store_true",
                        help="print what would be sent; call nothing")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    args = parser.parse_args()

    chats = load(WHATSAPP_FILE)["chats"]

    if args.list:
        store = load(CONTACTS_FILE)
        labels = {c["id"]: (c.get("display_name") or c.get("company") or c["id"])
                  for c in store.get("contacts") or []}
        for chat in chats:
            for cid in chat.get("contact_ids") or []:
                print(f"  {cid:34} {labels.get(cid, '?')[:24]:24} "
                      f"{chat['facts']['messages_total']:5} msgs")
        return

    if not args.contact:
        sys.exit("need --contact <id>, or --list to see the options")

    chat = chat_for(args.contact, chats)
    if not chat:
        sys.exit(f"no indexed chat matches contact {args.contact}.\n"
                 f"  Run import_whatsapp.py first, or --list to see what has one.")

    clean, tally, trimmed, total = build_payload(chat)
    removed = fold_tally([tally])

    print(f"chat: {chat['title']}  ({total} messages)", file=sys.stderr)
    print(f"sending: {len(clean)} chars"
          f"{' (trimmed to the most recent part)' if trimmed else ''}",
          file=sys.stderr)
    print(f"redacted before sending: {removed or 'nothing matched'}",
          file=sys.stderr)

    if args.dry_run:
        print("\n----- exactly what would be sent, after redaction -----")
        print(PROMPT + clean)
        print("----- end. nothing was sent. -----")
        return

    try:
        profile = summarise(chat, model=args.model)
    except SummariseError as exc:
        sys.exit(str(exc))
    print(json.dumps(profile, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
