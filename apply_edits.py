#!/usr/bin/env python3
"""Fold changes made in the CRM tab into the contact store.

    ./venv/bin/python apply_edits.py --dry-run     # what the page is holding
    ./venv/bin/python apply_edits.py
    ./venv/bin/python apply_edits.py mailroom-edits.json    # a file instead

With no argument this reads the pending set from data/mailroom.db, which
is where the page now writes every change as it is made. A downloaded
mailroom-edits.json still works and is read through the same code path —
the two are the same shape on purpose, so there is one applier and not
two.

The store is the database. contacts.json is regenerated from it at the end
of a run and is what build_app.py and crm_lookup.py read; nothing that
consumes it had to change when the store moved.

Four kinds of change, applied in this order:

  added    whole contact records typed in by hand
  edits    field changes against an existing record
  merges   several records combined into one, the others removed
  deleted  records removed outright

Order matters. Additions land first so a merge or an edit can name one.
Merges run after edits so they combine the corrected values. Deletions
run last, because a record deleted outright should not also be merged.

Deliberately cautious, because this is the only script in the repo that
writes to a store the pipeline also generates:

- Every run prints the full diff before touching anything, and a
  timestamped backup is written first.
- Only fields the page can edit are accepted in `edits`. An export naming
  anything else is refused rather than partially applied.
- An unknown contact id is refused everywhere it appears. Ids are
  content-derived, so an unknown one means the export came from a
  different import and applying it would write onto the wrong people.
- Anything that removes a record — a merge or a deletion — requires
  typing "delete" (or --yes). An edit can be edited back; a removed
  record only exists in the backup.
- Nothing here touches any mailbox.
- The whole pre-change record of anything removed goes to the `history`
  table before it goes, so a mistaken delete is recoverable from the
  database itself and not only from the .bak beside it.

The merge rules mirror unionInto() in build_app.py, which computes the
same union for display. This side is authoritative.
"""

import argparse
import json
import os
import shutil
import sys
from datetime import datetime

# `store` is taken as a local name in main(), for the loaded contact set.
from mailroom import store as crm_store

ROOT = os.path.dirname(os.path.abspath(__file__))
# One definition of where the generated file lives, so a test pointing the
# store somewhere else moves the backup with it.
CONTACTS_FILE = crm_store.CONTACTS_FILE

# One definition, in the store, shared with the write-through route:
# since 2026-09-11 an edit to an existing contact is applied the moment
# it is typed (store.apply_edit), and this script sees `edits` only from
# an export file or a pending set written before then. Must match
# EDITABLE_FIELDS in build_app.py; test_addresses.py checks.
EDITABLE = crm_store.EDITABLE
FIELD_MAP = crm_store.FIELD_MAP

# Scalars a merge may fill on the primary, but never overwrite.
FILL_SCALARS = ("display_name", "company", "location", "discipline", "stage")


def load(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError) as exc:
        sys.exit(f"cannot read {path}: {exc}")


def describe(value):
    if isinstance(value, list):
        # A list of records — the candidate addresses — reads as its
        # addresses. Printing the whole dicts is a wall of text in the one
        # place someone is meant to check the change before it happens.
        parts = [(v.get("email") or "(no address)") if isinstance(v, dict)
                 else str(v) for v in value]
        return ", ".join(parts) or "(empty)"
    if value is None or value == "":
        return "(empty)"
    return str(value)


def label_of(contact):
    return (contact.get("display_name") or contact.get("company")
            or contact.get("id"))


def lower(value):
    return str(value or "").lower()


def uniq(values):
    seen, out = set(), []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            out.append(value)
    return out


def union_meetings(a, b):
    if not a:
        return b or None
    if not b:
        return a
    dates = sorted(set((a.get("dates") or []) + (b.get("dates") or [])))
    return {
        "source": a.get("source") or b.get("source"),
        "matched_via": a.get("matched_via") or b.get("matched_via"),
        "matched_address": a.get("matched_address") or b.get("matched_address"),
        "count": len(dates),
        "first": dates[0] if dates else None,
        "last": dates[-1] if dates else None,
        "dates": dates,
        "cancelled": (a.get("cancelled") or 0) + (b.get("cancelled") or 0),
    }


def union_into(primary, others):
    """Combine `others` into `primary`, additively. Mirrors the JS.

    `confirmed` is never inherited — a merge is not a verification — and
    `email` is only taken when the primary has none; the rest become
    alternates so no address is lost or silently promoted.
    """
    out = dict(primary)
    seen = {lower(out.get("email"))} - {""}
    alternates = list(out.get("alternate_emails") or [])
    seen.update(lower(a) for a in alternates)

    for other in others:
        if not out.get("email") and other.get("email"):
            out["email"] = other["email"]
            seen.add(lower(other["email"]))
        for address in [other.get("email")] + list(
                other.get("alternate_emails") or []):
            if address and lower(address) not in seen:
                alternates.append(address)
                seen.add(lower(address))

        for key in FILL_SCALARS:
            if not out.get(key) and other.get(key):
                out[key] = other[key]
        if out.get("kind") in (None, "", "unknown"):
            if other.get("kind") not in (None, "", "unknown"):
                out["kind"] = other["kind"]

        out["phone"] = uniq(list(out.get("phone") or [])
                            + list(other.get("phone") or []))
        out["links"] = uniq(list(out.get("links") or [])
                            + list(other.get("links") or []))

        note = (other.get("notes") or "").strip()
        if note and note not in (out.get("notes") or ""):
            out["notes"] = "\n\n---\n".join(
                p for p in [(out.get("notes") or "").strip(), note] if p)

        out["match_evidence"] = uniq(list(out.get("match_evidence") or [])
                                     + list(other.get("match_evidence") or []))
        out["message_count"] = ((out.get("message_count") or 0)
                                + (other.get("message_count") or 0))
        out["meetings"] = union_meetings(out.get("meetings"),
                                         other.get("meetings"))

        # Candidate lists are unioned by address.
        combined, taken = [], set()
        for cand in (list(out.get("unconfirmed_candidates") or [])
                     + list(other.get("unconfirmed_candidates") or [])):
            key = lower(cand.get("email"))
            if key and key not in taken:
                taken.add(key)
                combined.append(cand)
        out["unconfirmed_candidates"] = combined

        rows = ((out.get("source") or {}).get("rows") or []) + \
               ((other.get("source") or {}).get("rows") or [])
        source = dict(out.get("source") or {})
        source["rows"] = rows
        out["source"] = source

        for key, pick in (("first_seen_iso", min), ("last_seen_iso", max)):
            values = [v for v in (out.get(key), other.get(key)) if v]
            out[key] = pick(values) if values else None

    out["alternate_emails"] = uniq(
        [a for a in alternates if lower(a) != lower(out.get("email"))])
    # Address labels survive a merge. The primary's win a collision:
    # everything else here is additive with the primary on top, and an
    # address labelled twice has to end up called one thing.
    tags = {}
    for other in others:
        tags.update(other.get("email_tags") or {})
    tags.update(out.get("email_tags") or {})
    kept = {lower(a) for a in [out.get("email")]
            + list(out.get("alternate_emails") or []) if a}
    out["email_tags"] = {a: t for a, t in tags.items() if lower(a) in kept}
    out["merged_from"] = uniq(list(out.get("merged_from") or [])
                              + [o.get("id") for o in others])
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("export", nargs="?",
                        help="a mailroom-edits.json export. Omit to apply "
                             "what the page has already written to the store.")
    parser.add_argument("--dry-run", action="store_true",
                        help="show the diff and exit without writing")
    parser.add_argument("--yes", action="store_true",
                        help="skip the typed confirmation for removals")
    parser.add_argument("--json", action="store_true",
                        help="machine-readable output, for the Apply button "
                             "in the page. The diff is data rather than "
                             "printed text, so the page can render it "
                             "itself instead of scraping a terminal format.")
    args = parser.parse_args()

    db = crm_store.open_db()
    source = args.export or os.path.relpath(crm_store.DB_FILE, ROOT)
    payload = load(args.export) if args.export else crm_store.load_pending(db)

    edits = payload.get("edits")
    if not isinstance(edits, dict):
        sys.exit(f"{source} has no 'edits' object — is it an export?")
    deleted = payload.get("deleted") or []
    added = payload.get("added") or []
    merges = payload.get("merges") or []
    for name, value in (("deleted", deleted), ("added", added),
                        ("merges", merges)):
        if not isinstance(value, list):
            sys.exit(f"{source}: '{name}' is not a list")

    contacts = crm_store.all_contacts(db)
    by_id = {c.get("id"): c for c in contacts}

    # --- additions, first, so later stages can reference them ------------
    new_records = []
    for record in added:
        cid = record.get("id")
        if not cid:
            sys.exit("refusing to apply: an added contact has no id")
        if cid in by_id:
            sys.exit(f"refusing to apply: added contact id {cid} already "
                     f"exists in the store")
        if not (record.get("display_name") or record.get("email")):
            sys.exit(f"refusing to apply: added contact {cid} has neither a "
                     f"name nor an address")
        clean = {k: v for k, v in record.items() if not k.startswith("_")}
        clean.setdefault("source", {"import": "hand-entry", "rows": []})
        clean["confirmed"] = bool(clean.get("confirmed"))
        new_records.append(clean)
        by_id[cid] = clean

    # --- referential checks ---------------------------------------------
    referenced = list(edits) + list(deleted)
    for merge in merges:
        referenced.append(merge.get("into"))
        referenced += list(merge.get("from") or [])
    unknown = [cid for cid in referenced if cid not in by_id]
    if unknown:
        sys.exit(f"refusing to apply: {len(unknown)} contact id(s) are not in "
                 f"{os.path.basename(CONTACTS_FILE)}.\n"
                 f"  Ids are derived from the source rows, so an unknown id "
                 f"means this export came from a different import.\n"
                 f"  First few: {', '.join(str(u) for u in unknown[:3])}")

    bad_fields = sorted({f for fields in edits.values() for f in fields}
                        - EDITABLE)
    if bad_fields:
        sys.exit(f"refusing to apply: export contains non-editable field(s): "
                 f"{', '.join(bad_fields)}")

    absorbed = {cid for m in merges for cid in (m.get("from") or [])}
    overlap = absorbed & set(deleted)
    if overlap:
        sys.exit(f"refusing to apply: {len(overlap)} contact(s) are both "
                 f"merged and deleted. Resolve that in the CRM tab first.")

    # --- field edits -----------------------------------------------------
    changes = []
    for cid, fields in edits.items():
        contact = by_id[cid]
        for field, new in fields.items():
            target = FIELD_MAP.get(field, field)
            if contact.get(target) != new:
                changes.append((cid, contact, target, new))

    removals = [by_id[cid] for cid in deleted if cid in by_id]
    changes = [c for c in changes if c[0] not in set(deleted)]

    if not (changes or removals or new_records or merges):
        if args.json:
            print(json.dumps({"ok": True, "empty": True, "counts":
                              {"added": 0, "changes": 0, "merges": 0,
                               "removals": 0}}, ensure_ascii=False))
        else:
            print("nothing to apply — the store already matches the export")
        return

    # The same diff the block below prints, as data. Built here so the two
    # cannot drift: one set of numbers, two ways of showing it.
    plan = {
        "added": [{"id": r["id"], "label": label_of(r),
                   "email": r.get("email") or ""} for r in new_records],
        "changes": [{"id": cid, "label": label_of(contact), "field": field,
                     "from": describe(contact.get(field)),
                     "to": describe(new)}
                    for cid, contact, field, new in changes],
        "merges": [{"into": m["into"], "label": label_of(by_id[m["into"]]),
                    "absorbs": [{"id": cid, "label": label_of(by_id[cid]),
                                 "email": by_id[cid].get("email") or ""}
                                for cid in (m.get("from") or [])]}
                   for m in merges],
        "removals": [{"id": r.get("id"), "label": label_of(r),
                      "email": r.get("email") or ""} for r in removals],
        "source": source,
    }
    plan["counts"] = {k: len(plan[k]) for k in
                      ("added", "changes", "merges", "removals")}
    # Removals and absorbed merges are what the typed confirmation exists
    # for. The page has to know before it opens a dialog, not after.
    plan["needs_confirmation"] = bool(
        absorbed | {c.get("id") for c in removals})

    if args.json and args.dry_run:
        print(json.dumps(dict(plan, ok=True, dry_run=True), ensure_ascii=False))
        return

    # --- report ----------------------------------------------------------
    # Skipped entirely under --json: the page renders the diff from `plan`,
    # and printing it here as well would put prose in front of the JSON.
    if new_records and not args.json:
        print(f"{len(new_records)} contact(s) to ADD:\n")
        for record in new_records:
            print(f"  + {label_of(record)}  [{record['id']}]"
                  f"  {record.get('email') or 'no address'}")
        print()

    if changes and not args.json:
        print(f"{len(changes)} field change(s) across "
              f"{len({c[0] for c in changes})} contact(s):\n")
        last = None
        for cid, contact, field, new in changes:
            if cid != last:
                print(f"  {label_of(contact)}  [{cid}]")
                last = cid
            print(f"      {field}: {describe(contact.get(field))}"
                  f"  ->  {describe(new)}")
        print()

    if merges and not args.json:
        total = sum(len(m.get("from") or []) for m in merges)
        print(f"{len(merges)} merge(s), absorbing {total} record(s):\n")
        for merge in merges:
            primary = by_id[merge["into"]]
            print(f"  {label_of(primary)}  [{merge['into']}]  keeps")
            for cid in merge.get("from") or []:
                other = by_id[cid]
                print(f"      absorbs {label_of(other)}  [{cid}]"
                      f"  {other.get('email') or 'no address'}")
        print("\n  Absorbed records are removed. Addresses become alternates, "
              "notes are concatenated, nothing is discarded.")
        print()

    if removals and not args.json:
        print(f"{len(removals)} contact(s) to DELETE:\n")
        for contact in removals:
            count = (contact.get("meetings") or {}).get("count")
            extra = f", {count} meetings" if count else ""
            print(f"  - {label_of(contact)}  [{contact.get('id')}]"
                  f"  {contact.get('email') or 'no address'}{extra}")
        print()

    if (removals or merges) and not args.json:
        print("  Removals are irreversible outside the backup written below.")

    if args.dry_run:
        print("\ndry run — nothing written")
        return

    gone = absorbed | {c.get("id") for c in removals}
    # --json is the page, which has already shown the diff and taken the
    # same typed confirmation. It still has to say so explicitly: without
    # --yes this refuses rather than falling through to input(), which
    # would hang an endpoint with nothing to type into it.
    if gone and args.json and not args.yes:
        print(json.dumps({"ok": False, "needs_confirmation": True,
                          "error": "removals need an explicit confirmation"},
                         ensure_ascii=False))
        sys.exit(2)
    if gone and not args.yes:
        answer = input(f"\nremove {len(gone)} record(s)? type 'delete' to "
                       f"confirm: ").strip().lower()
        if answer != "delete":
            sys.exit("aborted — nothing written")

    # --- write -----------------------------------------------------------
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = f"{CONTACTS_FILE}.{stamp}.bak"
    shutil.copy2(CONTACTS_FILE, backup)
    os.chmod(backup, 0o600)

    contacts = contacts + new_records

    for _, contact, field, new in changes:
        contact[field] = new
        # setdefault is wrong here: populate_contacts.py writes the key with
        # a null value, so the key exists and setdefault never fires.
        if field == "confirmed" and new and not contact.get("confirmed_at"):
            contact["confirmed_at"] = datetime.now().astimezone().isoformat()

    for merge in merges:
        primary = by_id[merge["into"]]
        others = [by_id[cid] for cid in (merge.get("from") or [])
                  if cid in by_id]
        primary.update(union_into(primary, others))

    if gone:
        contacts = [c for c in contacts if c.get("id") not in gone]

    # One transaction: a failure here leaves the previous contact set
    # whole rather than half-replaced. The removals are recorded in
    # `history` before they happen, so nothing is gone for good.
    for contact_id in gone:
        crm_store.delete_contact(db, contact_id, actor="apply_edits")
    crm_store.log(db, "apply_edits", "apply", None,
                  {"added": len(new_records), "edits": len(changes),
                   "merges": len(merges), "removed": len(gone),
                   "source": source})
    crm_store.replace_all(db, contacts, actor="apply_edits")
    # A merged-away record's opportunities go with it onto the one kept,
    # or they would point at nobody — a project typed on the phone with a
    # form entry that is then folded into an existing contact (2026-10-02).
    for merge in merges:
        crm_store.move_opportunities(db, merge.get("from") or [],
                                     merge["into"], actor="apply_edits")
    crm_store.export_json(db)

    # Only once the store has taken them. Clearing first would lose the
    # proposals if the write failed, which is the one outcome this file
    # is careful about everywhere else.
    if not args.export:
        crm_store.clear_pending(db)
    db.close()

    if args.json:
        print(json.dumps(dict(plan, ok=True, dry_run=False, applied=True,
                              contacts=len(contacts),
                              backup=os.path.basename(backup)),
                         ensure_ascii=False))
        return

    print(f"\napplied. {len(new_records)} added, {len(changes)} field "
          f"change(s), {len(merges)} merge(s), {len(gone)} record(s) removed.")
    print(f"{len(contacts)} contacts now. backup at {os.path.basename(backup)}")
    print("contacts.json regenerated from the store.")
    if not args.export:
        print("the page's pending set is cleared. Any open tab drops its "
              "copy on reload — it does not need clearing by hand.")
    print("re-run build_app.py to regenerate the page.")


if __name__ == "__main__":
    main()
