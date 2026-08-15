#!/usr/bin/env python3
"""Fold edits exported from the CRM tab back into contacts.json.

    ./venv/bin/python apply_edits.py mailroom-edits.json --dry-run
    ./venv/bin/python apply_edits.py mailroom-edits.json

The page cannot write to contacts.json — it opens from a file:// URL with
no server — so edits accumulate in localStorage and leave via "Export
edits". This is the other half of that loop.

Deliberately cautious, because this is the only script in the repo that
writes to a store the pipeline also generates:

- Dry run by default is NOT assumed; pass --dry-run to preview. But every
  run prints a field-by-field diff before touching anything, and a
  timestamped backup is written first.
- Only the fields the page can edit are accepted. An export naming
  anything else is refused rather than partially applied.
- An unknown contact id is refused. Ids are content-derived, so an
  unknown one means the export came from a different import and applying
  it would write edits onto the wrong people.
- Nothing here touches data/ or any mailbox.
"""

import argparse
import json
import os
import shutil
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.abspath(__file__))
CONTACTS_FILE = os.path.join(ROOT, "contacts.json")

# Must match EDITABLE_FIELDS in build_app.py. Anything outside this set is
# refused: the page has no way to produce it, so its presence means the
# export was hand-edited or came from another tool.
EDITABLE = {"display_name", "email", "company", "discipline", "kind",
            "stage", "notes", "phone", "links", "confirmed"}

# Written back under a different name than the page uses.
FIELD_MAP = {"first_seen": "first_seen_iso", "last_seen": "last_seen_iso"}


def load(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError) as exc:
        sys.exit(f"cannot read {path}: {exc}")


def describe(value):
    if isinstance(value, list):
        return ", ".join(str(v) for v in value) or "(empty)"
    if value is None or value == "":
        return "(empty)"
    return str(value)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("export", help="mailroom-edits.json from the CRM tab")
    parser.add_argument("--dry-run", action="store_true",
                        help="show the diff and exit without writing")
    args = parser.parse_args()

    payload = load(args.export)
    edits = payload.get("edits")
    if not isinstance(edits, dict):
        sys.exit(f"{args.export} has no 'edits' object — is it an export?")

    store = load(CONTACTS_FILE)
    contacts = store.get("contacts") or []
    by_id = {c.get("id"): c for c in contacts}

    unknown = [cid for cid in edits if cid not in by_id]
    if unknown:
        sys.exit(f"refusing to apply: {len(unknown)} contact id(s) are not in "
                 f"{os.path.basename(CONTACTS_FILE)}.\n"
                 f"  Ids are derived from the source rows, so an unknown id "
                 f"means this export came from a different import.\n"
                 f"  First few: {', '.join(unknown[:3])}")

    bad_fields = sorted({f for fields in edits.values() for f in fields}
                        - EDITABLE)
    if bad_fields:
        sys.exit(f"refusing to apply: export contains non-editable field(s): "
                 f"{', '.join(bad_fields)}")

    changes = []
    for cid, fields in edits.items():
        contact = by_id[cid]
        for field, new in fields.items():
            target = FIELD_MAP.get(field, field)
            old = contact.get(target)
            if old != new:
                changes.append((cid, contact, target, old, new))

    if not changes:
        print("nothing to apply — the store already matches the export")
        return

    label_of = lambda c: (c.get("display_name") or c.get("company")
                          or c.get("id"))
    print(f"{len(changes)} change(s) across "
          f"{len({c[0] for c in changes})} contact(s):\n")
    last = None
    for cid, contact, field, old, new in changes:
        if cid != last:
            print(f"  {label_of(contact)}  [{cid}]")
            last = cid
        print(f"      {field}: {describe(old)}  ->  {describe(new)}")

    if args.dry_run:
        print("\ndry run — nothing written")
        return

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = f"{CONTACTS_FILE}.{stamp}.bak"
    shutil.copy2(CONTACTS_FILE, backup)
    os.chmod(backup, 0o600)

    for _, contact, field, _, new in changes:
        contact[field] = new
        # setdefault is wrong here: populate_contacts.py writes the key with
        # a null value, so the key exists and setdefault never fires. Test
        # the value, not the key.
        if field == "confirmed" and new and not contact.get("confirmed_at"):
            contact["confirmed_at"] = datetime.now().astimezone().isoformat()

    store["contacts"] = contacts
    with open(CONTACTS_FILE, "w", encoding="utf-8") as handle:
        json.dump(store, handle, indent=2, ensure_ascii=False)
    os.chmod(CONTACTS_FILE, 0o600)

    print(f"\napplied. backup at {os.path.basename(backup)}")
    print("re-run build_app.py to regenerate the page, then use "
          "'Discard all' in Settings to clear the local copies.")


if __name__ == "__main__":
    main()
