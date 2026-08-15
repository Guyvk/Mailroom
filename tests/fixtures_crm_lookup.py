#!/usr/bin/env python3
"""Synthetic fixtures for the CRM lookup module.

Every contact here is invented. No real contact data is pasted into this
file — contacts.json and crm_matches.json are gitignored precisely because
they describe real people, and a fixture that copied them would defeat
that.

The suite is in two halves, and the second matters more.

Cases 1-9 are *folding*: addresses that differ on paper but reach one
mailbox, which must resolve to the same record. Cases 10-18 are
*separation*: addresses that look similar but belong to different people,
which must never collapse. Getting the first half wrong loses a match.
Getting the second half wrong fuses two people into one contact and
attributes one person's correspondence to another — a failure that is
silent, and that the earlier merge work in this project treated as the
worst outcome available.

Run directly:  ./venv/bin/python tests/fixtures_crm_lookup.py
"""

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mailroom import crm_lookup  # noqa: E402
from mailroom.crm_lookup import normalise  # noqa: E402

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append((name, detail))


# ---------------------------------------------------------------------------
# normalise(): folding — these pairs must produce the same key
# ---------------------------------------------------------------------------
SAME = [
    ("1 case is irrelevant",
     "Guy@Example.COM", "guy@example.com"),
    ("2 surrounding whitespace",
     "  guy@example.com  ", "guy@example.com"),
    ("3 display-name wrapper",
     "Guy van Koolwijk <guy@example.com>", "guy@example.com"),
    ("4 plus tag, generic domain",
     "guy+crm@example.com", "guy@example.com"),
    ("5 plus tag with punctuation",
     "guy+news.letter@example.com", "guy@example.com"),
    ("6 gmail dots are ignored by the provider",
     "j.a.n.s.e.n@gmail.com", "jansen@gmail.com"),
    ("7 gmail dots and a tag together",
     "j.jansen+shop@gmail.com", "jjansen@gmail.com"),
    ("8 googlemail folds dots too",
     "j.jansen@googlemail.com", "jjansen@googlemail.com"),
    ("9 wrapper plus tag plus case",
     "Guy <Guy+X@Example.com>", "guy@example.com"),
]

# ---------------------------------------------------------------------------
# normalise(): separation — these pairs must stay distinct
# ---------------------------------------------------------------------------
DIFFERENT = [
    ("10 dots are significant outside gmail",
     # The load-bearing case. Two colleagues at one firm.
     "a.jansen@firm.nl", "ajansen@firm.nl"),
    ("11 dots significant at a company domain",
     "j.smith@example.com", "jsmith@example.com"),
    ("12 different domains, same local part",
     "guy@example.com", "guy@example.org"),
    ("13 gmail vs a lookalike domain",
     "jjansen@gmail.com", "jjansen@gmail.com.attacker.net"),
    ("14 different people, similar names",
     "jan@example.com", "jann@example.com"),
    ("15 subdomain is not the parent domain",
     "guy@mail.example.com", "guy@example.com"),
    ("16 googlemail is not rewritten to gmail",
     # Google treats these as one account; this module deliberately does
     # not, because collapsing domains is a larger claim than collapsing
     # local parts. Documented limit, asserted so it cannot drift silently.
     "jjansen@gmail.com", "jjansen@googlemail.com"),
    ("17 tag is not the whole local part",
     "sales+eu@example.com", "eu@example.com"),
    ("18 hyphen is not a dot",
     "a-jansen@gmail.com", "ajansen@gmail.com"),
]

# ---------------------------------------------------------------------------
# normalise(): degenerate input must not produce an empty or absurd key
# ---------------------------------------------------------------------------
DEGENERATE = [
    ("19 tag-only local part keeps something", "+tag@example.com"),
    ("20 dot-only local part keeps something", "...@gmail.com"),
    ("21 not an address at all", "not-an-address"),
    ("22 empty string", ""),
]


# ---------------------------------------------------------------------------
# lookup(): against a synthetic store
# ---------------------------------------------------------------------------
SYNTHETIC_CONTACTS = {
    "version": 1,
    "contacts": [
        {
            "id": "jans-fixture-1",
            "email": "j.jansen@gmail.com",
            "alternate_emails": ["jansen.work+crm@example.org"],
            "display_name": "Jan Jansen",
            "company": "Fixture BV",
            "discipline": "music",
            "notes": "synthetic fixture contact",
            "confirmed": True,
            "match_confidence": "high",
            "first_seen_iso": "2024-01-02",
            "last_seen_iso": "2026-01-02",
            "unconfirmed_candidates": [],
            "source": {"rows": []},
        },
        {
            "id": "ajansen-fixture-2",
            # Same surname, dotted, at a NON-gmail domain: a different person.
            "email": "a.jansen@firm.nl",
            "alternate_emails": [],
            "display_name": "Ana Jansen",
            "company": "Firm NL",
            "confirmed": False,
            "match_confidence": "medium",
            "unconfirmed_candidates": [],
            "source": {"rows": []},
        },
        {
            "id": "guess-fixture-3",
            "email": None,
            "alternate_emails": [],
            "display_name": "Unresolved Person",
            "company": None,
            "confirmed": False,
            "match_confidence": "low",
            "unconfirmed_candidates": [
                {"email": "maybe@example.com", "confidence": "low",
                 "first_seen": "2025-05-05", "last_seen": "2025-06-06"},
            ],
            "source": {"rows": []},
        },
        {
            "id": "unreachable-fixture-4",
            "email": None,
            "alternate_emails": [],
            "display_name": "No Address At All",
            "confirmed": False,
            "match_confidence": "none",
            "unconfirmed_candidates": [],
            "source": {"rows": []},
        },
    ],
}

SYNTHETIC_MATCHES = {"matches": []}

LOOKUPS = [
    # (name, query, expected id-ish assertion)
    ("23 exact resolved address", "j.jansen@gmail.com", "Jan Jansen", True),
    ("24 gmail dots folded on lookup", "jjansen@gmail.com", "Jan Jansen", True),
    ("25 gmail dots folded, different spelling",
     "j.j.a.n.s.e.n@gmail.com", "Jan Jansen", True),
    ("26 display-name wrapper on lookup",
     "Jan Jansen <j.jansen@gmail.com>", "Jan Jansen", True),
    ("27 alternate address with a tag",
     "jansen.work@example.org", "Jan Jansen", True),
    ("28 non-gmail dots NOT folded",
     # Must find Ana, and must NOT find her via the undotted spelling.
     "a.jansen@firm.nl", "Ana Jansen", False),
    ("29 candidate tier still resolves",
     "maybe@example.com", "Unresolved Person", False),
]


def run():
    for name, left, right in SAME:
        check(f"{name}: folds together", normalise(left) == normalise(right),
              f"{normalise(left)!r} != {normalise(right)!r}")

    for name, left, right in DIFFERENT:
        check(f"{name}: stays distinct", normalise(left) != normalise(right),
              f"both normalised to {normalise(left)!r} — two people merged")

    for name, value in DEGENERATE:
        key = normalise(value)
        if value:
            check(f"{name}: key is not empty", bool(key),
                  "normalise() returned an empty key for non-empty input")
        else:
            check(f"{name}: empty in, empty out", key == "")

    # --- lookup against a synthetic store -----------------------------------
    tmp = tempfile.mkdtemp(prefix="crm-fixture-")
    contacts_path = os.path.join(tmp, "contacts.json")
    matches_path = os.path.join(tmp, "crm_matches.json")
    with open(contacts_path, "w") as handle:
        json.dump(SYNTHETIC_CONTACTS, handle)
    with open(matches_path, "w") as handle:
        json.dump(SYNTHETIC_MATCHES, handle)

    real_contacts, real_matches = (crm_lookup.CONTACTS_FILE,
                                   crm_lookup.MATCHES_FILE)
    crm_lookup.CONTACTS_FILE = contacts_path
    crm_lookup.MATCHES_FILE = matches_path
    crm_lookup._cache = {"stamp": None, "index": None}
    try:
        for name, query, expected_name, expect_confirmed in LOOKUPS:
            hit = crm_lookup.lookup(query)
            check(f"{name}: found", hit is not None, "lookup returned None")
            if hit:
                check(f"{name}: right person",
                      hit["name"] == expected_name,
                      f"got {hit['name']!r}, wanted {expected_name!r}")
                check(f"{name}: confirmed flag preserved",
                      hit["confirmed"] is expect_confirmed,
                      f"confirmed was {hit['confirmed']!r}")

        # The separation case that matters, end to end.
        undotted = crm_lookup.lookup("ajansen@firm.nl")
        check("30 undotted non-gmail address does NOT hit Ana",
              undotted is None,
              "dot-folding leaked outside gmail and merged two contacts")

        miss = crm_lookup.lookup("nobody@example.net")
        check("31 unknown address returns None", miss is None)

        check("32 empty query returns None", crm_lookup.lookup("") is None)

        check("33 unreachable contacts counted",
              crm_lookup.unreachable_count() == 1,
              f"got {crm_lookup.unreachable_count()}")

        # Folding must not inflate the index: the two Jansen addresses plus
        # the alternate plus the candidate = 4 distinct keys.
        check("34 index size is exact",
              crm_lookup.indexed_count() == 4,
              f"got {crm_lookup.indexed_count()} keys, wanted 4")

        # A returned record must never be a live reference into the cache.
        first = crm_lookup.lookup("j.jansen@gmail.com")
        first["name"] = "MUTATED"
        second = crm_lookup.lookup("j.jansen@gmail.com")
        check("35 records are copies, not cache references",
              second["name"] == "Jan Jansen",
              "mutating a result corrupted the cached index")

        missing = os.path.join(tmp, "gone.json")
        crm_lookup.CONTACTS_FILE = missing
        crm_lookup._cache = {"stamp": None, "index": None}
        try:
            crm_lookup.lookup("j.jansen@gmail.com")
            check("36 missing store raises, not returns None", False,
                  "a missing store was reported as 'no match'")
        except crm_lookup.CrmDataUnavailable:
            check("36 missing store raises, not returns None", True)
    finally:
        crm_lookup.CONTACTS_FILE = real_contacts
        crm_lookup.MATCHES_FILE = real_matches
        crm_lookup._cache = {"stamp": None, "index": None}
        for path in (contacts_path, matches_path):
            if os.path.exists(path):
                os.remove(path)
        os.rmdir(tmp)

    for name, detail in FAILS:
        print(f"FAIL  {name}" + (f"\n      {detail}" if detail else ""))
    print(f"\n{len(PASSES)} passed, {len(FAILS)} failed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(run())
