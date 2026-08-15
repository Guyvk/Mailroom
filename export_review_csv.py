#!/usr/bin/env python3
"""Export the match results as a CSV for review in Numbers.

One row per merged contact. Column A is empty for your decision — type the
address you accept, or "no" to leave it unresolved. Sorted so the rows
needing a decision come first, easiest first, with the already-confident
ones after them for a quick confirm pass.

Reads crm_matches.json. Writes crm_review.csv (UTF-8 BOM so Numbers and
Excel read the accents correctly).
"""

import csv
import json
import os

ROOT = os.path.dirname(os.path.abspath(__file__))
MATCHES_FILE = os.path.join(ROOT, "crm_matches.json")
CSV_FILE = os.path.join(ROOT, "crm_review.csv")

STRENGTH = {"none": 0, "low": 1, "medium": 2, "high": 3}
MAX_CANDIDATES = 3


def flatten(match):
    row = {
        "decision": "",
        "needs_review": "yes" if match["confidence"] in ("medium", "low")
                        else ("confirm" if match["confidence"] == "high"
                              else "unresolved"),
        "confidence": match["confidence"],
        "contact_name": match["contact_name"] or "",
        "company": match["company"] or "",
        "discipline": match["discipline"] or "",
        "path": match["path"],
        "stage": match["stage"] or "",
        "suggested_email": match["resolved_email"] or "",
        "candidates": match["competing_candidates"],
        "sources": ", ".join(f"{s['source_tab']}:{s['source_row']}"
                             for s in match["sources"]),
        "crm_notes": (match["status_text"] or "").replace("\n", " ")[:400],
    }
    for position in range(MAX_CANDIDATES):
        prefix = f"cand{position + 1}"
        if position < len(match["candidates"]):
            candidate = match["candidates"][position]
            span = (f"{candidate['first_seen']}→{candidate['last_seen']}"
                    if candidate["first_seen"] else "")
            row[f"{prefix}_email"] = candidate["email"]
            row[f"{prefix}_conf"] = candidate["confidence"]
            row[f"{prefix}_msgs"] = candidate["message_count"]
            row[f"{prefix}_dates"] = span
            row[f"{prefix}_seen_as"] = ", ".join(candidate["display_names"])
            row[f"{prefix}_accounts"] = ", ".join(candidate["accounts"])
            row[f"{prefix}_why"] = " / ".join(candidate["evidence"])[:300]
        else:
            for suffix in ("email", "conf", "msgs", "dates", "seen_as",
                           "accounts", "why"):
                row[f"{prefix}_{suffix}"] = ""
    row["more_candidates"] = max(0, len(match["candidates"]) - MAX_CANDIDATES)
    return row


def sort_key(match):
    """Decisions first (easiest first), then confirmations, then dead ends."""
    group = {"medium": 0, "low": 0, "high": 1, "none": 2}[match["confidence"]]
    return (group,
            match["competing_candidates"],
            -STRENGTH[match["confidence"]],
            -max((c["message_count"] for c in match["candidates"]), default=0))


def main():
    with open(MATCHES_FILE) as f:
        matches = json.load(f)["matches"]

    rows = [flatten(m) for m in sorted(matches, key=sort_key)]
    fields = list(rows[0].keys())

    with open(CSV_FILE, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    os.chmod(CSV_FILE, 0o600)

    counts = {}
    for row in rows:
        counts[row["needs_review"]] = counts.get(row["needs_review"], 0) + 1
    print(f"wrote {CSV_FILE}")
    print(f"  {len(rows)} rows, {len(fields)} columns")
    for label in ("yes", "confirm", "unresolved"):
        print(f"  {label:<11} {counts.get(label, 0)}")


if __name__ == "__main__":
    main()
