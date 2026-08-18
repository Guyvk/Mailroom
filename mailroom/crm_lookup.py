"""Read-only lookup of one CRM record by email address.

Reads contacts.json and crm_matches.json from disk and answers a single
question: given an email address, what does the CRM know about it?

Read-only in the strong sense — this module opens no network connection,
fetches nothing, and never writes to data/ or to the JSON stores. It is a
view over what the pipeline already produced.

What is indexable
-----------------
Every address the pipeline knows, in two tiers:

  resolved   contact["email"] + contact["alternate_emails"] — what the
             matcher settled on. 39 addresses.
  candidate  contact["unconfirmed_candidates"] — guesses the matcher could
             not decide between. 176 further addresses across 55 contacts.

That is 210 addresses covering 94 contacts. The remaining 94 contacts carry
no address of any kind and are unreachable by email lookup at all; they need
name-based review in review_queue.md. indexed_count() and unreachable_count()
report both halves so the gap stays visible.

Provenance, and why it must be rendered
---------------------------------------
contacts.schema.json is explicit that "confirmed" is set only after a human
accepts a match, and nothing has been accepted yet — so every record returned
carries confirmed=False. Candidate-tier records additionally carry
provenance="candidate" at medium or low confidence, and competing_contacts>1
where several contacts claim the same address (20 addresses do).

A caller that drops these fields will present a guess as fact. Render them.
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


# Providers that ignore dots in the local part, so `j.smith` and `jsmith`
# reach the same mailbox. This is provider behaviour, not a general rule:
# at every other domain those are two different people, and collapsing
# them would silently fuse two contacts into one.
DOT_INSENSITIVE_DOMAINS = frozenset({"gmail.com", "googlemail.com"})


def normalise(email):
    """Canonical lookup key for an address.

    Lowercases, unwraps 'Name <a@b.c>', strips a +tag from the local part,
    and strips dots from the local part **only** at the providers listed in
    DOT_INSENSITIVE_DOMAINS.

    The asymmetry is the whole point. Plus-tagging is near-universal, so
    `guy+crm@x.com` and `guy@x.com` are one mailbox anywhere. Dot-folding is
    a Gmail quirk: applying it everywhere would merge `a.jansen@firm.nl`
    with `ajansen@firm.nl`, which are two colleagues. A wrong merge is
    worse than a missed one — it fuses two people and may never be noticed.

    Deliberately NOT done: rewriting googlemail.com to gmail.com. Google
    treats them as one account, so this leaves a known duplicate key
    unmerged. Collapsing domains is a bigger claim than collapsing local
    parts and is out of scope until asked for.

    Degenerate results are refused: if stripping would empty the local
    part (`+tag@x.com`, `...@gmail.com`), the unstripped form is kept.
    """
    if not email:
        return ""
    text = str(email).strip()
    if "<" in text and ">" in text:
        text = text[text.rfind("<") + 1:text.rfind(">")]
    text = text.strip().strip("<>").strip().lower()

    if text.count("@") != 1:
        return text                      # not an address; key it verbatim
    local, domain = text.split("@")

    if "+" in local:
        head = local.split("+", 1)[0]
        if head:
            local = head

    if domain in DOT_INSENSITIVE_DOMAINS:
        undotted = local.replace(".", "")
        if undotted:
            local = undotted

    return f"{local}@{domain}" if local else text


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


def _record(contact, status_by_row, address, provenance, confidence,
            candidate=None):
    """One answer. `address` is the key that found it, not the contact's
    primary — for a candidate hit those differ, and the caller needs the one
    it asked about."""
    return {
        # The contact's own id, so a caller that finds a record can open it
        # rather than searching for it again by address and getting a
        # different answer. The index resolves candidate and alternate
        # addresses that a naive email comparison does not.
        "id": contact.get("id"),
        "name": contact.get("display_name") or None,
        "role": _role(contact),
        "company": contact.get("company") or None,
        "first_seen": (candidate or {}).get("first_seen")
        or contact.get("first_seen_iso"),
        "last_seen": (candidate or {}).get("last_seen")
        or contact.get("last_seen_iso"),
        "note": _note(contact, status_by_row),
        # Provenance. Never drop these — see module docstring.
        "email": address,
        "confirmed": bool(contact.get("confirmed")),
        "match_confidence": confidence or "none",
        "provenance": provenance,
        "competing_contacts": 1,
    }


_RANK = {"high": 3, "medium": 2, "low": 1, "none": 0}


def _build():
    contacts = _read(CONTACTS_FILE)
    matches = _read(MATCHES_FILE)
    status_by_row = _status_by_row(matches)

    # Pass 1: gather every claim on every address, without deciding anything.
    # A claim is (tier, confidence, contact_id, contact, candidate).
    claims = {}
    unreachable = 0
    for contact in contacts.get("contacts", []):
        addresses = [contact.get("email")] + list(contact.get("alternate_emails") or [])
        candidates = contact.get("unconfirmed_candidates") or []
        if not any(addresses) and not candidates:
            unreachable += 1
        for address in addresses:
            key = normalise(address)
            if key:
                claims.setdefault(key, []).append(
                    (2, contact.get("match_confidence"), contact, None))
        for candidate in candidates:
            key = normalise(candidate.get("email"))
            if key:
                claims.setdefault(key, []).append(
                    (1, candidate.get("confidence"), contact, candidate))

    # Pass 2: strongest claim wins — resolved tier first, then confidence,
    # then contact id so the result is stable across runs. Every losing claim
    # is still counted, so an ambiguous address announces itself.
    index = {}
    for key, entries in claims.items():
        tier, confidence, contact, candidate = max(
            entries,
            key=lambda e: (e[0], _RANK.get(e[1], 0), str(e[2].get("id") or "")))
        record = _record(contact, status_by_row, key,
                         "resolved" if tier == 2 else "candidate",
                         confidence, candidate)
        record["competing_contacts"] = len({id(e[2]) for e in entries})
        index[key] = record

    _cache["unreachable"] = unreachable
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


def unreachable_count():
    """Contacts with no address of any kind — invisible to email lookup."""
    _index()
    return _cache.get("unreachable", 0)


if __name__ == "__main__":
    import sys

    if len(sys.argv) != 2:
        print(f"usage: {sys.argv[0]} <email>\nindexed addresses: "
              f"{indexed_count()}")
        raise SystemExit(2)
    hit = lookup(sys.argv[1])
    print(json.dumps(hit, indent=2, ensure_ascii=False) if hit else "null")
