#!/usr/bin/env python3
"""Fold Calendly meetings into contacts.json.

    ./venv/bin/python merge_meetings.py --dry-run
    ./venv/bin/python merge_meetings.py

Reads meetings.json (from build_meetings.py) and contacts.json. Adds a
`meetings` block to contacts you have actually met, and creates contacts
for people who are not in the CRM at all.

Backs up contacts.json to a timestamped .bak before writing. Never touches
data/, the calendar store, or any mailbox.

How a meeting is attached to an existing contact
------------------------------------------------
resolved   the address is the contact's primary or an alternate. Certain.
candidate  the address is one of the contact's unconfirmed candidates AND
           no other met person lands in the same candidate pool. The
           meeting is strong evidence — they booked the time and typed
           the address themselves — so the block is attached and the
           candidate is marked as corroborated. `email` is still NOT set:
           accepting it stays a human decision, taken in the CRM tab.

Contacts whose candidate pool is hit by more than one met person are
skipped entirely and listed in the report. contacts.json has at least one
contact ("Jeroen") whose candidates span three different people at one
company; attaching all of their meetings to it would fuse three humans
into one record. A wrong merge is worse than a missed one — it is silent,
and it attributes one person's history to another.

New contacts carry the address as `email` because it is not a guess: the
person typed it into a booking form. `confirmed` stays false regardless,
since no human has reviewed the record.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import sys

from mailroom import store as crm_store
import unicodedata
from collections import defaultdict
from datetime import datetime, timezone

from mailroom.crm_lookup import normalise

ROOT = os.path.dirname(os.path.abspath(__file__))
CONTACTS_FILE = crm_store.CONTACTS_FILE
MEETINGS_FILE = os.path.join(ROOT, "meetings.json")
REPORT_FILE = os.path.join(ROOT, "meetings_review.md")

IMPORT_TAG = "calendar-calendly-2026-08"

GENERIC_LOCAL = {"info", "hello", "contact", "team", "support", "admin",
                 "office", "bookings", "hi", "mail"}


def slug(text):
    text = "".join(c for c in unicodedata.normalize("NFKD", text or "")
                   if not unicodedata.combining(c))
    return re.sub(r"[^a-zA-Z0-9]+", "-", text.lower()).strip("-") or "contact"


def load(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError) as exc:
        sys.exit(f"cannot read {os.path.basename(path)}: {exc}")


def meetings_block(person, via):
    return {
        "source": "calendly",
        "matched_via": via,
        "matched_address": person["email"],
        "count": person["meeting_count"],
        "first": person["first_met"],
        "last": person["last_met"],
        "dates": person["meeting_dates"],
        "cancelled": person["cancelled_count"],
    }


def new_contact(person):
    base = slug(person["name"] or person["email"].split("@")[0])
    digest = hashlib.sha1(person["email"].encode()).hexdigest()[:6]
    local = person["email"].split("@")[0].lower()
    return {
        "id": f"{base}-{digest}",
        "email": person["email"],
        "alternate_emails": [],
        "display_name": person["name"],
        "company": None,          # not inferred from the domain — that is a guess
        "kind": "unknown" if local in GENERIC_LOCAL else "person",
        "discipline": None,
        "phone": [],
        "links": [],
        "confirmed": False,
        "confirmed_at": None,
        "match_confidence": "high",
        "match_evidence": [
            f"booked {person['meeting_count']} Calendly "
            f"{'meeting' if person['meeting_count'] == 1 else 'meetings'} "
            f"between {person['first_met']} and {person['last_met']}",
            "address supplied by the person in the booking form",
        ],
        "unconfirmed_candidates": [],
        "notes": "",
        "stage": None,
        "source": {"import": IMPORT_TAG, "rows": []},
        "first_seen_iso": person["first_met"],
        "last_seen_iso": person["last_met"],
        "message_count": 0,
        "same_company_others": [],
        "meetings": meetings_block(person, "new"),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    people = load(MEETINGS_FILE)["people"]
    db = crm_store.open_db()
    contacts = crm_store.all_contacts(db)
    meta = {r["key"]: json.loads(r["value"])
            for r in db.execute("SELECT key, value FROM meta")
            if r["key"] in ("import", "imports")}
    by_id = {c["id"]: c for c in contacts}

    resolved_owner = defaultdict(list)
    candidate_owner = defaultdict(list)
    for contact in contacts:
        for address in ([contact.get("email")]
                        + list(contact.get("alternate_emails") or [])):
            if address:
                resolved_owner[normalise(address)].append(contact["id"])
        for cand in contact.get("unconfirmed_candidates") or []:
            if cand.get("email"):
                candidate_owner[normalise(cand["email"])].append(contact["id"])

    # Which contacts have more than one met person in their candidate pool?
    pool = defaultdict(list)
    for person in people:
        key = normalise(person["email"])
        if key in resolved_owner:
            continue
        for cid in candidate_owner.get(key, []):
            pool[cid].append(person)
    ambiguous = {cid for cid, ps in pool.items() if len(ps) > 1}

    attached_resolved, attached_candidate, created, skipped = [], [], [], []

    for person in people:
        key = normalise(person["email"])

        owners = resolved_owner.get(key)
        if owners:
            for cid in owners:
                by_id[cid]["meetings"] = meetings_block(person, "resolved")
                attached_resolved.append((cid, person))
            continue

        owners = [c for c in candidate_owner.get(key, [])]
        clean = [c for c in owners if c not in ambiguous]
        if clean:
            for cid in clean:
                contact = by_id[cid]
                contact["meetings"] = meetings_block(person, "candidate")
                for cand in contact.get("unconfirmed_candidates") or []:
                    if normalise(cand.get("email") or "") == key:
                        cand["corroborated_by_meetings"] = person["meeting_count"]
                attached_candidate.append((cid, person))
            continue

        if owners:                      # every owner was ambiguous
            skipped.append((owners, person))
            continue

        created.append(new_contact(person))

    report(attached_resolved, attached_candidate, created, skipped, by_id,
           ambiguous, pool)

    if args.dry_run:
        print("\ndry run — nothing written")
        return

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = f"{CONTACTS_FILE}.{stamp}.bak"
    shutil.copy2(CONTACTS_FILE, backup)
    os.chmod(backup, 0o600)

    crm_store.set_meta(db, "imports",
                       sorted(set((meta.get("imports") or [])
                                  + [meta.get("import"), IMPORT_TAG])
                              - {None}))
    crm_store.log(db, "merge_meetings", "merge", None,
                  {"created": len(created), "contacts": len(contacts)})
    crm_store.replace_all(db, contacts + created, actor="merge_meetings")
    crm_store.export_json(db)
    db.close()

    print(f"\nwrote the store  ({len(contacts) + len(created)} contacts), "
          f"and contacts.json from it")
    print(f"backup at {os.path.basename(backup)}")
    print(f"review file: {os.path.basename(REPORT_FILE)}")
    print("re-run build_app.py to see them in the CRM tab.")


def report(res, cand, created, skipped, by_id, ambiguous, pool):
    print(f"  meetings attached to existing contacts")
    print(f"    via a resolved address    {len(res)}")
    print(f"    via a corroborated guess  {len(cand)}")
    print(f"  new contacts created        {len(created)}")
    print(f"      with a name             {sum(1 for c in created if c['display_name'])}")
    print(f"      address only            {sum(1 for c in created if not c['display_name'])}")
    print(f"  skipped as ambiguous        {len(skipped)}")

    lines = ["# Meetings merged into the CRM", "",
             f"Generated {datetime.now(timezone.utc).isoformat()} "
             f"from `meetings.json`.", "",
             "Nothing here sets a contact's `email` from a guess. Meetings "
             "attached via a candidate address are marked as such.", ""]

    if skipped:
        lines += ["## Needs your decision — not merged", "",
                  "These CRM contacts have several *different* people in "
                  "their candidate list, and you have met more than one of "
                  "them. Attaching the meetings would fuse two or more "
                  "humans into one record, so nothing was written. Split "
                  "them by hand in the CRM tab.", ""]
        for cid in sorted(ambiguous):
            contact = by_id[cid]
            lines.append(f"### `{cid}` — {contact.get('display_name') or '(unnamed)'}")
            lines.append("")
            for person in pool[cid]:
                lines.append(f"- **{person['name'] or '(no name)'}** "
                             f"`{person['email']}` — {person['meeting_count']} "
                             f"meetings, {person['first_met']} to {person['last_met']}")
            lines.append("")

    if cand:
        lines += ["## Attached via a corroborated guess", "",
                  "The address was one of the contact's unconfirmed "
                  "candidates, and it is the only one you have met. The "
                  "meeting corroborates it. `email` is still null — accept "
                  "it in the CRM tab if you agree.", ""]
        for cid, person in sorted(cand, key=lambda x: -x[1]["meeting_count"]):
            contact = by_id[cid]
            lines.append(f"- `{cid}` **{contact.get('display_name') or '?'}** "
                         f"← `{person['email']}` "
                         f"({person['meeting_count']} meetings, "
                         f"last {person['last_met']})")
        lines.append("")

    if res:
        lines += ["## Attached to a known address", ""]
        for cid, person in sorted(res, key=lambda x: -x[1]["meeting_count"]):
            contact = by_id[cid]
            lines.append(f"- `{cid}` **{contact.get('display_name') or '?'}** "
                         f"— {person['meeting_count']} meetings, "
                         f"{person['first_met']} to {person['last_met']}")
        lines.append("")

    nameless = [c for c in created if not c["display_name"]]
    if nameless:
        lines += ["## New contacts with no name", "",
                  "The calendar had no display name and the title could not "
                  "be attributed unambiguously. The address is real; the "
                  "name needs filling in.", ""]
        for contact in nameless:
            lines.append(f"- `{contact['email']}` — "
                         f"{contact['meetings']['count']} meetings, "
                         f"last {contact['meetings']['last']}")
        lines.append("")

    with open(REPORT_FILE, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines))
    os.chmod(REPORT_FILE, 0o600)


if __name__ == "__main__":
    main()
