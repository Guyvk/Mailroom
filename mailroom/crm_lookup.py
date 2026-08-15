"""Read-only lookup of one CRM record by email address.

Reads contacts.json and crm_matches.json from disk and answers a single
question: given an email address, what does the CRM know about it?

Read-only in the strong sense — this module opens no network connection,
fetches nothing, and never writes to data/ or to the JSON stores. It is a
view over what the pipeline already produced.

What is indexable
-----------------
Only addresses the matcher actually resolved: contact["email"] and any
contact["alternate_emails"]. As of the 2026-08 import that is 39 of 175
contacts.

contact["unconfirmed_candidates"] is deliberately NOT indexed. Those are
competing guesses the matcher could not decide between (197 addresses across
55 contacts), and contacts.schema.json is explicit that "confirmed" is set
only after a human accepts a match. Surfacing a candidate in a UI would
assert a match nobody accepted.

Because nothing has been confirmed yet, every record returned carries
confirmed=False. Callers must render that, not hide it.
"""

import json
import os

from .config import ROOT

CONTACTS_FILE = os.path.join(ROOT, "contacts.json")
MATCHES_FILE = os.path.join(ROOT, "crm_matches.json")


class CrmDataUnavailable(RuntimeError):
    """A store is missing or unreadable. Distinct from 'no match'."""


_cache = {"stamp": None, "index": None}


def _stamp():
    """Mtime+size of both stores, so an edit on disk invalidates the cache."""
    out = []
    for path in (CONTACTS_FILE, MATCHES_FILE):
        try:
            st = os.stat(path)
        except OSError as exc:
            raise CrmDataUnavailable(f"cannot stat {os.path.basename(path)}: {exc}")
        out.append((st.st_mtime_ns, st.st_size))
    return tuple(out)


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as exc:
        raise CrmDataUnavailable(f"cannot read {os.path.basename(path)}: {exc}")


def normalise(email):
    """Lowercase bare address. Accepts 'Name <a@b.c>' and stray whitespace."""
    if not email:
        return ""
    text = str(email).strip()
    if "<" in text and ">" in text:
        text = text[text.rfind("<") + 1:text.rfind(">")]
    return text.strip().strip("<>").strip().lower()


def _status_by_row(matches):
    """(source_tab, source_row) -> status_text, for note fallback.

    Keyed on provenance rather than name+company: names repeat across tabs and
    company is often null, but a row coordinate is unique.
    """
    out = {}
    for match in matches.get("matches", []):
        text = (match.get("status_text") or "").strip()
        if not text:
            continue
        for src in match.get("sources") or []:
            key = (src.get("source_tab"), src.get("source_row"))
            if key not in out:
                out[key] = text
    return out


def _role(contact):
    """No 'role' field exists in the schema — derive one, most specific first.

    discipline is a controlled enum, stage is a free-text sheet attribute.
    Neither is invented: both are returned verbatim or not at all.
    """
    for key in ("discipline", "stage"):
        value = (contact.get(key) or "").strip()
        if value:
            return value
    return None


def _note(contact, status_by_row):
    note = (contact.get("notes") or "").strip()
    if note:
        return note
    for src in (contact.get("source") or {}).get("rows") or []:
        key = (src.get("source_tab"), src.get("source_row"))
        if key in status_by_row:
            return status_by_row[key]
    return None


def _record(contact, status_by_row):
    return {
        "name": contact.get("display_name") or None,
        "role": _role(contact),
        "company": contact.get("company") or None,
        "first_seen": contact.get("first_seen_iso"),
        "last_seen": contact.get("last_seen_iso"),
        "note": _note(contact, status_by_row),
        # Provenance. Never drop these — see module docstring.
        "email": contact.get("email"),
        "confirmed": bool(contact.get("confirmed")),
        "match_confidence": contact.get("match_confidence") or "none",
    }


def _build():
    contacts = _read(CONTACTS_FILE)
    matches = _read(MATCHES_FILE)
    status_by_row = _status_by_row(matches)

    index = {}
    for contact in contacts.get("contacts", []):
        record = _record(contact, status_by_row)
        addresses = [contact.get("email")] + list(contact.get("alternate_emails") or [])
        for address in addresses:
            key = normalise(address)
            # First writer wins: contacts.json has no duplicate resolved
            # addresses today, and silently overwriting would hide it if that
            # ever changes.
            if key and key not in index:
                index[key] = record
    return index


def _index():
    stamp = _stamp()
    if _cache["stamp"] != stamp:
        _cache["index"] = _build()
        _cache["stamp"] = stamp
    return _cache["index"]


def lookup(email):
    """Return the CRM record for `email`, or None if nothing resolved to it.

    Raises CrmDataUnavailable if a store is missing or unreadable — that is a
    different condition from "no match" and callers should not conflate them.
    """
    key = normalise(email)
    if not key:
        return None
    record = _index().get(key)
    return dict(record) if record else None


def indexed_count():
    """How many addresses are answerable. Carries no contact data."""
    return len(_index())


if __name__ == "__main__":
    import sys

    if len(sys.argv) != 2:
        print(f"usage: {sys.argv[0]} <email>\nindexed addresses: "
              f"{indexed_count()}")
        raise SystemExit(2)
    hit = lookup(sys.argv[1])
    print(json.dumps(hit, indent=2, ensure_ascii=False) if hit else "null")
