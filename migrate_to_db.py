#!/usr/bin/env python3
"""Load contacts.json into data/mailroom.db, once.

    ./venv/bin/python migrate_to_db.py --check     # round-trip, write nothing
    ./venv/bin/python migrate_to_db.py             # create the database

After this, the database is the store and contacts.json is generated from
it by store.export_json(). Everything that reads contacts.json —
build_app.py, crm_lookup.py, export_review_csv.py — is unaffected and was
not changed.

--check is the important half. It loads the file into a throwaway
in-memory database, exports it again and compares, contact by contact,
against what it read. A store that cannot give back exactly what it was
given is not one to move 251 hand-curated contacts into, so the migration
refuses to run if the round-trip is not exact.
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mailroom import store                              # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))
CONTACTS_FILE = os.path.join(ROOT, "contacts.json")


def load_file():
    try:
        with open(CONTACTS_FILE, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError) as exc:
        sys.exit(f"cannot read contacts.json: {exc}")


def fill(db, payload):
    for key in ("version", "built_at", "import", "imports"):
        if key in payload:
            store.set_meta(db, key, payload[key])
    for contact in payload["contacts"]:
        store.put_contact(db, contact)
    db.commit()


def round_trip(payload):
    """Load and re-export in memory. Returns a list of differences."""
    db = store.open_db(":memory:")
    fill(db, payload)
    got = store.all_contacts(db)
    want = payload["contacts"]

    problems = []
    if len(got) != len(want):
        problems.append(f"count: got {len(got)}, want {len(want)}")
    for a, b in zip(want, got):
        if a != b:
            keys = sorted(set(a) | set(b))
            for key in keys:
                if a.get(key) != b.get(key):
                    problems.append(
                        f"{a.get('id')}: {key}\n"
                        f"      want {a.get(key)!r}\n"
                        f"      got  {b.get(key)!r}")
        if list(a) != list(b):
            problems.append(f"{a.get('id')}: key order changed")
    db.close()
    return problems


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true",
                        help="verify the round-trip and exit")
    parser.add_argument("--force", action="store_true",
                        help="replace an existing database")
    args = parser.parse_args()

    payload = load_file()
    contacts = payload.get("contacts")
    if not isinstance(contacts, list):
        sys.exit("contacts.json has no 'contacts' list")

    print(f"contacts.json: {len(contacts)} contacts")
    problems = round_trip(payload)
    if problems:
        print(f"\nround-trip is NOT lossless — {len(problems)} difference(s):")
        for line in problems[:20]:
            print(f"  {line}")
        sys.exit("\nrefusing to migrate.")
    print("round-trip: exact, all fields and key order preserved")

    if args.check:
        print("\n--check — nothing written")
        return

    if os.path.exists(store.DB_FILE) and not args.force:
        sys.exit(f"\n{os.path.relpath(store.DB_FILE, ROOT)} already exists. "
                 f"--force replaces it.")

    db = store.open_db()
    store.log(db, "migrate", "import_from_json", None,
              {"contacts": len(contacts), "source": "contacts.json"})
    fill(db, payload)
    count = db.execute("SELECT count(*) c FROM contacts").fetchone()["c"]
    db.close()
    print(f"\nwrote {os.path.relpath(store.DB_FILE, ROOT)} — {count} contacts")
    print("contacts.json is now generated from it, and is left as it is.")


if __name__ == "__main__":
    main()
