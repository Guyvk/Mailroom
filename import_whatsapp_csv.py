#!/usr/bin/env python3
"""Stage a WhatsApp contact-list CSV as proposals against the contact store.

    ./venv/bin/python import_whatsapp_csv.py --dry-run path/to/contacts.csv
    ./venv/bin/python import_whatsapp_csv.py path/to/contacts.csv

The CSV is the one exported by hand from a phone: three columns, `Name`,
`Phone` and `CRM Relevant Data Point` — a person, a number, and one line
about where the relationship stands. It is not a chat export, so nothing
here reads or writes the `whatsapp` block; `import_whatsapp.py` and
`merge_whatsapp.py` own that and are untouched.

**This does not write contacts.** It writes into `pending`, exactly as the
CRM tab does, and `apply_edits.py` is still what folds the result in with
its diff and its typed confirmation. Adding a fifth writer to the store
for a file that arrives once would put a second, quieter path next to the
one the whole review flow is built around. The page shows these the moment
it reloads, and Apply stays a decision someone makes on purpose.

Matching, narrowest first:

- **phone**, on the last nine digits, so `+417 900 000 00` and
  `+41 79 000 00 00` are one person and a stored country code written two
  ways does not split them.
- **full name**, two tokens or more, matched exactly.

A one-token name never matches on the name alone, however unique it looks
in the store: a row called "Sam" landing on the one contact named "Sam
Okonkwo" may well be right, and only the phone number proves it. This
mirrors merge_whatsapp.py, which treats a wrong merge as worse than a
missed one, and for the same reason — the miss is a line in the review
file, the wrong merge is two people's histories stapled together.

The pending set is matched too, not just the store. Contacts typed into
the CRM tab and not yet applied are real to the person who typed them, and
an import that could not see them would propose a duplicate of work done
an hour earlier.

An existing pending edit is **merged into, never replaced.** The page wins
a collision by design (`EDITS=Object.assign({},server.edit,EDITS)`), so a
payload written here can still lose to an open browser tab holding an
older copy of that contact. Writing the superset means what gets lost in
that race is this file's contribution, recoverable by re-running, rather
than something typed by hand that exists nowhere else.

Ids are derived from the name, number and file date rather than the clock,
so running this twice proposes the same contacts instead of a second set
of them.

Nothing here calls an API and nothing here touches a mailbox.
"""

import argparse
import csv
import json
import os
import re
import sys
import unicodedata
from datetime import datetime, date

from mailroom import store as crm_store

ROOT = os.path.dirname(os.path.abspath(__file__))
REPORT_FILE = os.path.join(ROOT, "whatsapp_contacts_review.md")

COLUMNS = ("Name", "Phone", "CRM Relevant Data Point")

# How many trailing digits decide that two numbers are one number. Nine is
# past every country code and dialling prefix in this roster while still
# being long enough that a collision would be a coincidence rather than a
# near miss.
PHONE_TAIL = 9

# Mirrors union_into() in apply_edits.py, so a note appended here reads the
# same as a note carried through a merge.
NOTE_SEPARATOR = "\n\n---\n"


# --- small helpers ---------------------------------------------------------

def digits(value):
    return re.sub(r"\D", "", str(value or ""))


def tail(value):
    """The comparable part of a phone number, or "" if there is too little."""
    only = digits(value)
    return only[-PHONE_TAIL:] if len(only) >= PHONE_TAIL else ""


def tokens(value):
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = text.encode("ascii", "ignore").decode()
    return [t for t in re.sub(r"[^a-z0-9]+", " ", text.lower()).split() if t]


def slugify(value):
    """The page's slugify(), so an id from here looks like an id from there."""
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-") or "contact"


def base36(number):
    if number == 0:
        return "0"
    alphabet = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while number:
        number, rest = divmod(number, 36)
        out = alphabet[rest] + out
    return out


def hash_id(text):
    """hashId() from build_app.py, digit for digit.

    Reimplemented rather than approximated because the ids it produces sit
    next to ids the page produced, and two schemes that nearly agree are
    harder to reason about later than one that agrees exactly.
    """
    h = 0
    for char in text:
        h = (h * 31 + ord(char)) & 0xFFFFFFFF
        if h >= 2 ** 31:
            h -= 2 ** 32
    return base36(abs(h))[:6].rjust(6, "0")


def blank_contact():
    """The page's blankContact(), minus the sentinel id and the _added flag."""
    return {
        "display_name": "", "job_title": "", "email": "",
        "alternate_emails": [], "email_tags": {}, "company": "",
        "kind": "person", "discipline": "", "stage": "", "follow_up": "",
        "notes": "", "phone": [], "links": [], "confirmed": False,
        "confirmed_at": None, "match_confidence": None,
        "match_evidence": [], "candidates": [], "first_seen": None,
        "last_seen": None, "message_count": 0, "same_company_others": [],
        "source_rows": [], "meetings": None,
    }


def label_of(contact):
    return (contact.get("display_name") or contact.get("company")
            or contact.get("id"))


# --- reading the file ------------------------------------------------------

def read_rows(path):
    try:
        with open(path, encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            missing = [c for c in COLUMNS if c not in (reader.fieldnames or [])]
            if missing:
                sys.exit(f"{os.path.basename(path)} is missing column(s): "
                         f"{', '.join(missing)}\n"
                         f"  found: {', '.join(reader.fieldnames or ['(none)'])}")
            rows = [{k: (r.get(k) or "").strip() for k in COLUMNS}
                    for r in reader]
    except OSError as exc:
        sys.exit(f"cannot read {path}: {exc}")

    kept, skipped = [], []
    for index, row in enumerate(rows, start=2):   # line 1 is the header
        if not row["Name"] and not row["Phone"]:
            continue
        if not row["Name"]:
            skipped.append((index, row, "no name"))
            continue
        if not tail(row["Phone"]):
            # Without a number the only evidence left is the name, and a
            # name is what this refuses to trust on its own.
            skipped.append((index, row, "no usable phone number"))
            continue
        kept.append(row)
    return kept, skipped


def file_date(path):
    """The day the export was taken, for the note prefix.

    The modification time rather than today: re-running this next week
    should not relabel facts as though they were gathered then.
    """
    try:
        return date.fromtimestamp(os.path.getmtime(path)).isoformat()
    except OSError:
        return date.today().isoformat()


# --- matching --------------------------------------------------------------

def effective(contact, edits):
    """The contact as the page currently shows it: stored, plus its pending edit.

    Matching and appending both have to happen against this rather than
    against the stored row. One of these contacts has a pending edit that
    *clears* the notes field; appending to the stored note would quietly
    reinstate something the reader had already decided to remove.
    """
    merged = dict(contact)
    merged.update(edits.get(contact.get("id")) or {})
    return merged


def build_index(contacts, edits):
    by_phone, by_name = {}, {}
    for contact in contacts:
        current = effective(contact, edits)
        for phone in current.get("phone") or []:
            key = tail(phone)
            if key:
                by_phone.setdefault(key, []).append(contact)
        names = tokens(current.get("display_name") or "")
        if len(names) >= 2:
            by_name.setdefault(" ".join(sorted(names)), []).append(contact)
    return by_phone, by_name


def match(row, by_phone, by_name):
    """Return (contact, how) or (None, why-not)."""
    hits = by_phone.get(tail(row["Phone"])) or []
    if len(hits) == 1:
        return hits[0], "phone"
    if len(hits) > 1:
        return None, (f"{len(hits)} contacts share that number: "
                      + ", ".join(label_of(c) for c in hits))

    names = tokens(row["Name"])
    if len(names) >= 2:
        hits = by_name.get(" ".join(sorted(names))) or []
        if len(hits) == 1:
            return hits[0], "name"
        if len(hits) > 1:
            return None, (f"{len(hits)} contacts are called that: "
                          + ", ".join(c.get("id") for c in hits))
    return None, "new"


# --- building the proposals ------------------------------------------------

def note_line(row, stamp):
    """The data point, prefixed with where it came from.

    Prefixed because every other note in this store says which import it
    came from, and an unattributed line is one nobody can later date or
    discount.
    """
    return f"[WhatsApp:{stamp}] {row['CRM Relevant Data Point']}".strip()


def propose_edit(row, contact, edits, stamp):
    """What to change on a contact that already exists. {} means nothing to do."""
    current = effective(contact, edits)
    change = {}

    known = {tail(p) for p in (current.get("phone") or []) if tail(p)}
    if tail(row["Phone"]) not in known:
        change["phone"] = list(current.get("phone") or []) + [row["Phone"]]

    point = row["CRM Relevant Data Point"]
    notes = (current.get("notes") or "").strip()
    if point and point not in notes:
        line = note_line(row, stamp)
        change["notes"] = NOTE_SEPARATOR.join(p for p in (notes, line) if p)

    return change


def propose_add(row, stamp, source_name):
    record = blank_contact()
    record["id"] = ("hand-" + slugify(row["Name"]) + "-"
                    + hash_id(f"{row['Name']}|{row['Phone']}|{stamp}"))
    record["display_name"] = row["Name"]
    record["phone"] = [row["Phone"]]
    point = row["CRM Relevant Data Point"]
    record["notes"] = note_line(row, stamp) if point else ""
    # Not confirmed: nobody has looked at this record next to the person it
    # claims to be. `confirmed` means a human accepted it, and a CSV is not
    # a human. It is one toggle in the CRM tab.
    record["confirmed"] = False
    record["match_evidence"] = [f"from the WhatsApp contact list, {source_name}"]
    record["source"] = {"import": f"whatsapp-contacts-csv-{stamp}", "rows": []}
    return record


# --- output ----------------------------------------------------------------

def write_report(plan, source_name, stamp, staged):
    lines = [
        "# WhatsApp contact list, staged against the CRM", "",
        f"Generated {datetime.now().isoformat(timespec='seconds')} "
        f"from `{source_name}`.", "",
    ]
    lines += [
        "These are **proposals**, in the `pending` table, exactly like a "
        "change typed into the CRM tab. Nothing is in contacts.json until "
        "`apply_edits.py` — or **Apply** in Settings — folds them in.", "",
    ] if staged else ["Dry run — nothing was written.", ""]

    if plan["conflicts"]:
        lines += ["## Needs a decision — not staged", ""]
        for row, why in plan["conflicts"]:
            lines.append(f"- **{row['Name']}** ({row['Phone']}) — {why}")
        lines.append("")
    if plan["skipped"]:
        lines += ["## Skipped rows", ""]
        for index, row, why in plan["skipped"]:
            lines.append(f"- line {index}: {row['Name'] or '(no name)'} "
                         f"({row['Phone'] or 'no number'}) — {why}")
        lines.append("")
    if plan["edits"]:
        lines += ["## Matched an existing contact", ""]
        for row, contact, how, change in plan["edits"]:
            fields = ", ".join(sorted(change)) or "nothing new"
            lines.append(f"- **{row['Name']}** → `{contact['id']}` "
                         f"({label_of(contact)}), matched on {how} — {fields}")
        lines.append("")
    if plan["unchanged"]:
        lines += ["## Matched, already up to date", ""]
        for row, contact, how in plan["unchanged"]:
            lines.append(f"- **{row['Name']}** → `{contact['id']}` "
                         f"({label_of(contact)}), matched on {how}")
        lines.append("")
    if plan["added"]:
        lines += ["## New contacts", "",
                  "Proposed unconfirmed. Confirming one is a decision made "
                  "in the CRM tab, not something a CSV can assert.", ""]
        for row, record in plan["added"]:
            lines.append(f"- **{row['Name']}** ({row['Phone']}) — "
                         f"`{record['id']}`")
            if record["notes"]:
                lines.append(f"  - {record['notes']}")
        lines.append("")

    with open(REPORT_FILE, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines))
    os.chmod(REPORT_FILE, 0o600)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("csv_file", help="the exported contact list")
    parser.add_argument("--dry-run", action="store_true",
                        help="show the plan and write nothing")
    args = parser.parse_args()

    source_name = os.path.basename(args.csv_file)
    stamp = file_date(args.csv_file)
    rows, skipped = read_rows(args.csv_file)
    if not rows:
        sys.exit(f"{source_name}: no usable rows")

    db = crm_store.open_db()
    pending = crm_store.load_pending(db)
    edits = pending["edits"]
    tombstoned = set(pending["deleted"])

    # The store and the pending additions together: both are contacts as
    # far as anyone looking at the CRM tab is concerned.
    universe = crm_store.all_contacts(db) + list(pending["added"])
    by_phone, by_name = build_index(universe, edits)

    plan = {"edits": [], "added": [], "unchanged": [], "conflicts": [],
            "skipped": skipped}
    seen_ids = set()
    for row in rows:
        contact, how = match(row, by_phone, by_name)
        if contact is None and how != "new":
            plan["conflicts"].append((row, how))
            continue
        if contact is None:
            plan["added"].append((row, propose_add(row, stamp, source_name)))
            continue
        if contact["id"] in seen_ids:
            plan["conflicts"].append(
                (row, f"a second row also matched `{contact['id']}` "
                      f"({label_of(contact)})"))
            continue
        seen_ids.add(contact["id"])
        if contact["id"] in tombstoned:
            plan["conflicts"].append(
                (row, f"matches `{contact['id']}` ({label_of(contact)}), "
                      f"which is staged for deletion"))
            continue
        change = propose_edit(row, contact, edits, stamp)
        if change:
            plan["edits"].append((row, contact, how, change))
        else:
            plan["unchanged"].append((row, contact, how))

    print(f"  rows read            {len(rows)}")
    print(f"  new contacts         {len(plan['added'])}")
    print(f"  existing, updated    {len(plan['edits'])}")
    print(f"  existing, unchanged  {len(plan['unchanged'])}")
    print(f"  needing a decision   {len(plan['conflicts'])}")
    print(f"  rows skipped         {len(plan['skipped'])}")

    for row, contact, how, change in plan["edits"]:
        print(f"\n  {row['Name']} → {label_of(contact)} [{contact['id']}] "
              f"on {how}")
        for field in sorted(change):
            print(f"      {field}: {json.dumps(change[field], ensure_ascii=False)}")
    for row, why in plan["conflicts"]:
        print(f"\n  ? {row['Name']} — {why}")

    write_report(plan, source_name, stamp, staged=not args.dry_run)

    if args.dry_run:
        print(f"\n  review file: {os.path.basename(REPORT_FILE)}")
        print("dry run — nothing written")
        db.close()
        return

    crm_store.log(db, "import_whatsapp_csv", "stage", source_name,
                  {"added": len(plan["added"]), "edits": len(plan["edits"]),
                   "conflicts": len(plan["conflicts"])})
    for _, record in plan["added"]:
        crm_store.save_pending(db, "added", record["id"], record,
                               actor="import_whatsapp_csv")
    for _, contact, _, change in plan["edits"]:
        # Merged into whatever is already staged for this contact, not over
        # it. See the note at the top about who wins a collision.
        payload = dict(edits.get(contact["id"]) or {})
        payload.update(change)
        crm_store.save_pending(db, "edit", contact["id"], payload,
                               actor="import_whatsapp_csv")
    db.close()

    print("\nstaged in pending. Nothing is in contacts.json yet — reload the "
          "CRM tab to see it, and Apply when you want it folded in.")
    print(f"review file: {os.path.basename(REPORT_FILE)}")


if __name__ == "__main__":
    main()
