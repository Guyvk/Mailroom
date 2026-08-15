#!/usr/bin/env python3
"""Normalise the CRM sheet and deduplicate into one set of people.

Reads raw_tabs.json only — never the network, never the spreadsheet.

Writes:
  crm_normalised.json   one record per source row, per tab
  contacts_merged.json  deduplicated people
  merge_review.md       human-readable merge and conflict review

Preservation rules:
  - No cell content is dropped. Cells with no mapped role are appended to
    status_text verbatim (cell boundaries kept as " || "), listed in
    unmapped_cells, and the row is flagged parse_confidence low.
  - status_text is joined from original cells, never rewritten or summarised.
  - Section-header rows are recorded in section_rows so the losslessness
    diff can see them.

Nothing in this file branches on `stage`. It is carried as an attribute
because it is real information, and that is all.
"""

import json
import os
import re
import sys
from collections import Counter, defaultdict

from mailroom import crm_merge
from mailroom.crm_dates import find_dates
from mailroom.crm_tabs import (EMAIL_RE, TAB_COLUMNS, TAB_DISCIPLINE,
                               TAG_DISCIPLINE, cells, classify_row, harvest,
                               looks_like_note)

ROOT = os.path.dirname(os.path.abspath(__file__))
RAW_FILE = os.path.join(ROOT, "raw_tabs.json")
NORM_FILE = os.path.join(ROOT, "crm_normalised.json")
MERGED_FILE = os.path.join(ROOT, "contacts_merged.json")
REVIEW_FILE = os.path.join(ROOT, "merge_review.md")

FULL_TABS = ["WORK", "ReGen", "Web3", "SK/NL", "PLAYLISTS", "PR.co"]
EXTRACT_TABS = ["Teal Organisations", "DJ DTRH", "Web3xMusic tools"]
SKIP_TABS = ["Testimonials", "JOB"]

section_rows = []
inferred_discipline_rows = []


def normalise_generic(tab, rows):
    """Normalise a tab that follows the Company/Contact/notes grammar."""
    columns = TAB_COLUMNS[tab]
    width = max(columns) + 1
    records = []
    section = None
    year = None

    for index, row in enumerate(rows, start=1):
        if index == 1:
            continue                                  # header row
        kind, text, annotation = classify_row(row)
        if kind == "blank":
            continue
        if kind == "section":
            section = text
            section_rows.append({"tab": tab, "row": index, "kind": "section",
                                 "text": text, "annotation": annotation})
            continue
        if kind == "year":
            year = text
            section_rows.append({"tab": tab, "row": index, "kind": "year",
                                 "text": text, "annotation": annotation})
            continue

        raw = cells(row, width)
        extra = [c for c in cells(row)[width:] if c]
        found = {"email": [], "links": [], "phone": []}
        unmapped = list(extra)
        note_cells = []
        company = contact = ""
        tag = ""
        confidence = "high"

        for position, value in enumerate(raw):
            if not value:
                continue
            role = columns.get(position)
            if role == "tag":
                tag = value
            elif role == "company":
                company = value
            elif role == "contact":
                contact = value
            elif role == "email":
                # Polymorphic column: an address, or a channel like
                # "Telegram W3b Lab Lisbon group". Emails are harvested
                # below; anything else is preserved as a note.
                if not EMAIL_RE.search(value):
                    note_cells.append(value)
            elif role == "phone":
                pass                                   # harvested below
            else:
                note_cells.append(value)

        # Sometimes the whole note sits in the company cell.
        if company and looks_like_note(company):
            note_cells.insert(0, company)
            company = ""
            confidence = "low"

        status_text = " || ".join(note_cells)
        if unmapped:
            joined = " || ".join(unmapped)
            status_text = f"{status_text} || {joined}" if status_text else joined
            confidence = "low"

        for value in raw + extra:
            harvest(value, found)

        discipline, inferred = resolve_discipline(tab, tag)
        if inferred and tag:
            pass
        if not company and not contact:
            confidence = "low"
        elif confidence == "high" and not status_text:
            confidence = "medium"

        record = {
            "source_tab": tab,
            "source_row": index,
            "stage": section,
            "year": year,
            "discipline": discipline,
            "discipline_inferred": inferred,
            "company": company or None,
            "contact_name": contact or None,
            "email": found["email"],
            "phone": found["phone"],
            "links": found["links"],
            "status_text": status_text,
            "dates_mentioned": find_dates(status_text),
            "parse_confidence": confidence,
            # The tag now lives in `discipline`; kept here for the audit trail
            # and deliberately NOT repeated in status_text.
            "unmapped_cells": ([tag] if tag else []) + unmapped,
        }
        if inferred:
            inferred_discipline_rows.append(f"{tab}:{index}")
        records.append(record)
    return records


def resolve_discipline(tab, tag):
    """(discipline, inferred). Read from the column-0 tag where present."""
    if tag:
        value = TAG_DISCIPLINE.get(tag.strip().upper())
        if value:
            return value, False
    return TAB_DISCIPLINE.get(tab), True


def normalise_regen(rows):
    """ReGen is a contact list, not a pipeline: no stage, own field set."""
    records = []
    for index, row in enumerate(rows, start=1):
        if index == 1:
            continue
        raw = cells(row, 10)
        if not any(raw):
            continue

        first, last, _email, _phone, org = raw[0], raw[1], raw[2], raw[3], raw[4]
        markers = [c for c in raw[5:7] if c]
        last_contact, notes = raw[7], raw[8]
        trailing = [c for c in raw[9:] if c]

        found = {"email": [], "links": [], "phone": []}
        for value in raw:
            harvest(value, found)

        note_parts = [c for c in (notes, *trailing) if c]
        unmapped = markers + trailing
        confidence = "high"
        status_text = " || ".join(note_parts)
        if markers:
            joined = " || ".join(markers)
            status_text = f"{status_text} || {joined}" if status_text else joined
            confidence = "low"

        name = " ".join(p for p in (first, last) if p).strip()
        if not name:
            confidence = "low"

        dates = find_dates(status_text)
        if last_contact:
            extra = find_dates(f"last contact {last_contact}")
            dates = (extra or [{"raw_text": last_contact,
                                "parsed_iso_or_null": None,
                                "kind": "unknown"}]) + dates

        inferred_discipline_rows.append(f"ReGen:{index}")
        records.append({
            "source_tab": "ReGen",
            "source_row": index,
            "stage": None,
            "year": None,
            "discipline": TAB_DISCIPLINE["ReGen"],
            "discipline_inferred": True,
            "company": org or None,
            "contact_name": name or None,
            "first_name": first or None,
            "last_name": last or None,
            "email": found["email"],
            "phone": found["phone"],
            "links": found["links"],
            "status_text": status_text,
            "last_contact_raw": last_contact or None,
            "dates_mentioned": dates,
            "parse_confidence": confidence,
            "unmapped_cells": unmapped,
        })
    return records


def extract_contacts(tab, rows):
    """Pull only the rows carrying a person or an address; discard the rest.

    Used for the reference/scratch tabs, where most rows are products,
    publications or bare URLs rather than people.
    """
    records, discarded = [], 0
    contact_columns = {"Web3xMusic tools": (3, 4)}.get(tab)
    # This tab repeats its column labels under each section heading. They are
    # not people — without this, "Contact" becomes a contact.
    label_words = {"name", "kind", "url", "contact", "email", "location(s)",
                   "medium", "location"}

    for index, row in enumerate(rows, start=1):
        raw = cells(row)
        if not any(raw):
            continue
        filled = [c for c in raw if c]
        if len(filled) >= 2 and all(c.lower() in label_words for c in filled):
            discarded += 1
            continue
        text = " ".join(raw)
        has_email = bool(EMAIL_RE.search(text))

        if contact_columns:
            contact = raw[contact_columns[0]] if len(raw) > contact_columns[0] else ""
            company = raw[0] if raw else ""
            if not contact and not has_email:
                discarded += 1
                continue
            notes = [c for i, c in enumerate(raw)
                     if c and i not in (0, contact_columns[0])
                     and not EMAIL_RE.search(c)]
        else:
            # Teal Organisations / DJ DTRH: a row is usable if it has a name
            # cell that is not just a URL, or an email anywhere.
            named = [c for c in raw if c and not c.lower().startswith("http")]
            if not named and not has_email:
                discarded += 1
                continue
            if len(named) == 1 and not has_email and len(named[0]) < 3:
                discarded += 1
                continue
            company = ""
            contact = named[0] if named else ""
            notes = [c for c in raw if c and c != contact
                     and not EMAIL_RE.search(c)]

        found = {"email": [], "links": [], "phone": []}
        for value in raw:
            harvest(value, found)

        # A row with only a URL and no name is a reference, not a person.
        if not contact and not found["email"]:
            discarded += 1
            continue

        inferred_discipline_rows.append(f"{tab}:{index}")
        records.append({
            "source_tab": tab,
            "source_row": index,
            "stage": None,
            "year": None,
            "discipline": TAB_DISCIPLINE.get(tab),
            "discipline_inferred": True,
            "company": company or None,
            "contact_name": contact or None,
            "email": found["email"],
            "phone": found["phone"],
            "links": found["links"],
            "status_text": " || ".join(notes),
            "dates_mentioned": find_dates(" || ".join(notes)),
            "parse_confidence": "medium",
            "unmapped_cells": [],
        })
    return records, discarded


# --- losslessness audit ---------------------------------------------------

def audit(tab, rows, records):
    """Every non-empty source cell must survive somewhere in the output."""
    by_row = defaultdict(list)
    for record in records:
        by_row[record["source_row"]].append(record)
    section_by_row = {s["row"] for s in section_rows if s["tab"] == tab}

    lost = []
    for index, row in enumerate(rows, start=1):
        values = [c for c in cells(row) if c]
        if not values or index == 1:
            continue
        if index in section_by_row:
            continue                                  # captured in section_rows
        targets = by_row.get(index, [])
        if not targets:
            lost.append((index, values, "row not emitted"))
            continue
        blob = " ".join(
            " ".join(filter(None, [
                r.get("status_text") or "", r.get("company") or "",
                r.get("contact_name") or "", r.get("first_name") or "",
                r.get("last_name") or "", r.get("last_contact_raw") or "",
                " ".join(r["email"] + r["phone"] + r["links"]),
                " ".join(r.get("unmapped_cells", [])),
            ])) for r in targets)
        for value in values:
            if value in blob:
                continue
            # Phone cells keep the number, not the "tel:" label.
            stripped = re.sub(r"^tel[:.]?\s*", "", value, flags=re.I)
            if stripped and stripped in blob:
                continue
            lost.append((index, value, "cell content missing"))
    return lost


def main():
    sys.stdout.reconfigure(line_buffering=True)
    with open(RAW_FILE) as f:
        raw = json.load(f)
    values = raw["values"]

    all_records = []
    per_tab = {}
    discarded_counts = {}

    for tab in FULL_TABS:
        if tab == "ReGen":
            records = normalise_regen(values[tab])
        else:
            records = normalise_generic(tab, values[tab])
        per_tab[tab] = records
        all_records.extend(records)

    for tab in EXTRACT_TABS:
        records, discarded = extract_contacts(tab, values[tab])
        per_tab[tab] = records
        discarded_counts[tab] = discarded
        all_records.extend(records)

    losses = {tab: audit(tab, values[tab], per_tab[tab])
              for tab in FULL_TABS}

    merged, merge_log, candidates = crm_merge.dedupe(all_records)

    with open(NORM_FILE, "w") as f:
        json.dump({
            "source_spreadsheet_id": raw["spreadsheet_id"],
            "source_title": raw["title"],
            "normalised_tabs": FULL_TABS,
            "extracted_tabs": EXTRACT_TABS,
            "skipped_tabs": SKIP_TABS,
            "record_count": len(all_records),
            "records": all_records,
            "section_rows": section_rows,
        }, f, indent=2, ensure_ascii=False)
    os.chmod(NORM_FILE, 0o600)

    with open(MERGED_FILE, "w") as f:
        json.dump({
            "source_title": raw["title"],
            "input_records": len(all_records),
            "people": len(merged),
            "merges": len(merge_log),
            "records": merged,
        }, f, indent=2, ensure_ascii=False)
    os.chmod(MERGED_FILE, 0o600)

    write_review(merge_log, candidates, merged)
    report(per_tab, losses, discarded_counts, all_records, merged, merge_log,
           candidates)


def write_review(merge_log, candidates, merged):
    lines = ["# CRM merge review", "",
             "Every merge made, with the original rows side by side. "
             "A wrong merge fuses two people silently — check these.", ""]

    lines.append(f"**{len(merge_log)} merges.** "
                 f"{sum(1 for m in merge_log if m['conflicts'])} carry a "
                 "field conflict.")
    lines.append("")

    for number, entry in enumerate(merge_log, 1):
        name = entry["contact_name"] or entry["company"] or "(unnamed)"
        lines.append(f"## {number}. {name}")
        refs = ", ".join(f"{s['source_tab']}:{s['source_row']}"
                         for s in entry["sources"])
        lines.append(f"*Merged {len(entry['sources'])} rows — {refs}*")
        lines.append("")
        for reason in entry["reasons"]:
            lines.append(f"- matched on **{reason['reason']}** = "
                         f"`{reason['key']}`")
        if entry["conflicts"]:
            lines.append("")
            for conflict in entry["conflicts"]:
                values = " │ ".join(f"`{v}`" for v in conflict["values"])
                lines.append(f"- ⚠️ **conflict on {conflict['field']}**: {values}")
        lines.append("")
        lines.append("| source | company | contact | email | notes |")
        lines.append("|---|---|---|---|---|")
        for original in entry["originals"]:
            note = (original.get("status_text") or "").replace("|", "\\|")
            if len(note) > 90:
                note = note[:90] + "…"
            lines.append(
                f"| {original['source_tab']}:{original['source_row']} "
                f"| {original.get('company') or '—'} "
                f"| {original.get('contact_name') or '—'} "
                f"| {', '.join(original.get('email') or []) or '—'} "
                f"| {note or '—'} |")
        lines.append("")

    lines.append("---")
    lines.append("")
    lines.append("# Not merged — deliberately")
    lines.append("")
    lines.append("Reported, never merged automatically. Confirm or ignore.")
    lines.append("")

    blocked = [c for c in candidates
               if c.get("why") == "same company, different people"]
    same_name = [c for c in candidates
                 if c.get("why") == "same full name, different company string"]
    similar = [c for c in candidates if not c.get("why")]

    if blocked:
        lines.append("## Same company, different people — NOT merged")
        lines.append("")
        lines.append("Company names match, but the contact names are two "
                     "distinct people. Merging these would fuse them.")
        lines.append("")
        for candidate in blocked:
            lines.append(f"### {candidate['company']}")
            for row in candidate["rows"]:
                lines.append(f"- **{row['ref']}** — {row['company'] or '—'} / "
                             f"**{row['contact_name'] or '—'}**")
            lines.append("")

    if same_name:
        lines.append("## Same full name, different company string — "
                     "possible missed merges")
        lines.append("")
        lines.append("Probably one person, but the company strings differ so "
                     "no merge was made. Merging on a name alone is refused "
                     "by design — confirm these by hand.")
        lines.append("")
        for candidate in same_name:
            lines.append(f"### {candidate['rows'][0]['contact_name']}")
            for row in candidate["rows"]:
                lines.append(f"- **{row['ref']}** — {row['company'] or '—'} / "
                             f"{row['contact_name'] or '—'}")
            lines.append("")

    if similar:
        lines.append("## Similar company names — possible missed merges")
        lines.append("")
        for candidate in similar:
            lines.append(f"### `{candidate['shared_prefix']}…`")
            for row in candidate["rows"]:
                lines.append(f"- **{row['ref']}** — {row['company'] or '—'} / "
                             f"{row['contact_name'] or '—'}")
            lines.append("")

    with open(REVIEW_FILE, "w") as f:
        f.write("\n".join(lines))
    os.chmod(REVIEW_FILE, 0o600)


def report(per_tab, losses, discarded, all_records, merged, merge_log,
           candidates):
    print("\n" + "=" * 74)
    print("NORMALISED TABS")
    print("=" * 74)
    print(f"  {'tab':<22} {'records':>8} {'cells_not_preserved':>21}")
    for tab, records in per_tab.items():
        lost = losses.get(tab)
        note = "—" if lost is None else str(len(lost))
        print(f"  {tab:<22} {len(records):>8} {note:>21}")
        for item in (lost or [])[:5]:
            print(f"      LOST row {item[0]}: {item[1]!r} ({item[2]})")
    for tab, count in discarded.items():
        print(f"  {tab:<22} {'':>8} discarded {count} non-contact rows")

    print("\n" + "=" * 74)
    print("DISCIPLINE")
    print("=" * 74)
    counts = Counter(r["discipline"] or "(none)" for r in all_records)
    for value, count in counts.most_common():
        print(f"  {value:<12} {count:>4}")
    read = sum(1 for r in all_records if not r["discipline_inferred"])
    print(f"\n  read from the column-0 tag : {read}")
    print(f"  inferred from the tab      : {len(all_records) - read}")
    print(f"  no value available (null)  : {counts.get('(none)', 0)}")

    print("\n" + "=" * 74)
    print("DEDUPLICATION")
    print("=" * 74)
    print(f"  records in   {len(all_records)}")
    print(f"  people out   {len(merged)}")
    print(f"  merges       {len(merge_log)}")
    print(f"  conflicts    {sum(1 for m in merge_log if m['conflicts'])}")
    print(f"  candidates not merged  {len(candidates)}")
    print()
    for entry in merge_log:
        name = entry["contact_name"] or entry["company"] or "(unnamed)"
        refs = ", ".join(f"{s['source_tab']}:{s['source_row']}"
                         for s in entry["sources"])
        reasons = ", ".join(sorted({r["reason"] for r in entry["reasons"]}))
        flag = "  ⚠️ conflict" if entry["conflicts"] else ""
        print(f"  {name:<28} {refs:<34} [{reasons}]{flag}")


if __name__ == "__main__":
    main()
