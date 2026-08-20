#!/usr/bin/env python3
"""Write contacts.json from the merged CRM set and the match results.

Every merged record becomes a contact, resolved or not. An address is only
written when the match was high confidence and stood alone; everything else
keeps email = null and carries its candidates in unconfirmed_candidates, so
the gaps can be filled later without re-running the matcher.

confirmed stays false throughout: no human has reviewed these yet. The
matcher never sets it.

No pipeline logic. `stage` is copied through and nothing reads it.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import unicodedata
from collections import defaultdict
from datetime import datetime, timezone

from mailroom import store as crm_store

ROOT = os.path.dirname(os.path.abspath(__file__))
MERGED_FILE = os.path.join(ROOT, "contacts_merged.json")
MATCHES_FILE = os.path.join(ROOT, "crm_matches.json")
OUT_FILE = crm_store.CONTACTS_FILE

IMPORT_TAG = "gvk-crm-sheet-2026-08"


def slug(text):
    text = "".join(c for c in unicodedata.normalize("NFKD", text or "")
                   if not unicodedata.combining(c))
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text.lower()).strip("-")
    return text or "contact"


def make_id(match):
    base = slug(match.get("contact_name") or match.get("company") or "contact")
    refs = ",".join(f"{s['source_tab']}:{s['source_row']}"
                    for s in match["sources"])
    digest = hashlib.sha1(refs.encode()).hexdigest()[:6]
    return f"{base}-{digest}"


def norm_company(name):
    if not name:
        return None
    text = "".join(c for c in unicodedata.normalize("NFKD", name)
                   if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]", "", text.lower()) or None


def kind_for(match):
    if match["path"] == "person":
        return "person"
    if match["path"] == "organisation":
        return "organisation"
    # Neither a usable name nor a company — a bare note row like "Mykonos".
    return "unknown"


def main(force=False):
    with open(MERGED_FILE) as f:
        merged = {tuple((s["source_tab"], s["source_row"]) for s in r["sources"]): r
                  for r in json.load(f)["records"]}
    with open(MATCHES_FILE) as f:
        matches = json.load(f)["matches"]

    contacts = []
    for match in matches:
        key = tuple((s["source_tab"], s["source_row"]) for s in match["sources"])
        record = merged.get(key, {})

        resolved = match["resolved_email"]
        winner = next((c for c in match["candidates"]
                       if c["email"] == resolved), None) if resolved else None

        contacts.append({
            "id": make_id(match),
            "email": resolved,
            "alternate_emails": [e for e in record.get("email", [])
                                 if e.lower() != (resolved or "").lower()],
            "display_name": match["contact_name"],
            "company": match["company"],
            "kind": kind_for(match),
            "discipline": match["discipline"],
            "phone": record.get("phone", []),
            "links": record.get("links", []),

            "confirmed": False,
            "confirmed_at": None,
            "match_confidence": match["confidence"],
            "match_evidence": winner["evidence"] if winner else [],
            # Kept so the unresolved ones can be filled in later without
            # re-running the matcher against the mail index.
            "unconfirmed_candidates": [
                {"email": c["email"], "confidence": c["confidence"],
                 "message_count": c["message_count"],
                 "first_seen": c["first_seen"], "last_seen": c["last_seen"],
                 "display_names": c["display_names"],
                 "accounts": c["accounts"], "evidence": c["evidence"]}
                for c in match["candidates"] if c["email"] != resolved
            ],

            "notes": match["status_text"] or "",
            "stage": match["stage"],
            "source": {"import": IMPORT_TAG,
                       "rows": match["sources"]},

            "first_seen_iso": winner["first_seen"] if winner else None,
            "last_seen_iso": winner["last_seen"] if winner else None,
            "message_count": winner["message_count"] if winner else 0,
            "same_company_others": [],
        })

    # Cross-link people sharing a company, since the store is flat.
    by_company = defaultdict(list)
    for contact in contacts:
        token = norm_company(contact["company"])
        if token:
            by_company[token].append(contact)
    for group in by_company.values():
        if len(group) < 2:
            continue
        for contact in group:
            contact["same_company_others"] = [
                other["id"] for other in group if other["id"] != contact["id"]]

    db = crm_store.open_db()

    # This rebuilds the whole set from the import, so running it against a
    # store someone has worked in throws that work away. It is a first-run
    # script; anything else is almost certainly a mistake worth stopping
    # for. The count is of contacts a human has touched — confirmed, or
    # carrying notes the importer never writes.
    worked = db.execute(
        "SELECT count(*) c FROM contacts "
        "WHERE confirmed = 1 OR (notes IS NOT NULL AND notes != '')"
    ).fetchone()["c"]
    if worked and not force:
        db.close()
        sys.exit(
            f"refusing to rebuild: {worked} contact(s) in the store are "
            f"confirmed or carry notes.\n"
            f"  This script replaces every record from the import, so that "
            f"work would be lost.\n"
            f"  --force if that is really what you want. The previous set "
            f"stays in the history table either way.")

    crm_store.set_meta(db, "version", 1)
    crm_store.set_meta(db, "built_at",
                       datetime.now(timezone.utc).isoformat())
    crm_store.set_meta(db, "import", IMPORT_TAG)
    crm_store.replace_all(db, contacts, actor="populate_contacts")
    crm_store.export_json(db)
    db.close()

    report(contacts)


def report(contacts):
    from collections import Counter
    total = len(contacts)
    with_email = sum(1 for c in contacts if c["email"])
    print(f"wrote contacts.json — {total} contacts")
    print(f"  with an address        {with_email}")
    print(f"  awaiting an address    {total - with_email}")
    print(f"  confirmed by a human   "
          f"{sum(1 for c in contacts if c['confirmed'])}")
    print(f"  with phone             {sum(1 for c in contacts if c['phone'])}")
    print(f"  cross-linked by company "
          f"{sum(1 for c in contacts if c['same_company_others'])}")
    print("\n  by kind:      " + ", ".join(
        f"{k}={v}" for k, v in Counter(c["kind"] for c in contacts).most_common()))
    print("  by confidence: " + ", ".join(
        f"{k}={v}" for k, v in
        Counter(c["match_confidence"] for c in contacts).most_common()))
    print("  candidates retained for later: " + str(
        sum(len(c["unconfirmed_candidates"]) for c in contacts)))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--force", action="store_true",
                    help="rebuild even if the store holds hand-curated work")
    main(force=ap.parse_args().force)
