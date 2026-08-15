#!/usr/bin/env python3
"""Phase 1: capture the CRM sheet losslessly.

Lists every tab, then writes raw_tabs.json containing plain arrays of cell
values for every tab except the skipped ones. Nothing is parsed or normalised
here — this file exists so the sheet can stop being the source of truth
without anything being lost first.

Read-only: scope is spreadsheets.readonly.
"""

import json
import os
import sys

from mailroom import sheets

SPREADSHEET_ID = "1sXtWgS_jTxRqBGWqFcIYnYz7fi2CRpZyqhuct-5tH10"
SKIP_TABS = {"testimonials"}
RAW_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "raw_tabs.json")


def main():
    sys.stdout.reconfigure(line_buffering=True)
    svc = sheets.service()

    title, tabs = sheets.inventory(svc, SPREADSHEET_ID)
    print(f"\nSpreadsheet: {title}")
    print(f"Tabs found: {len(tabs)}\n")

    raw = {}
    rows_by_tab = {}
    for tab in tabs:
        name = tab["title"]
        if name.strip().lower() in SKIP_TABS:
            print(f"  {name:<24} SKIPPED (as instructed)")
            tab["skipped"] = True
            continue
        values = sheets.read_tab(svc, SPREADSHEET_ID, name)
        raw[name] = values
        rows_by_tab[name] = values
        widest = max((len(r) for r in values), default=0)
        non_empty = sum(1 for r in values
                        if any(str(c).strip() for c in r))
        tab.update(populated_rows=len(values), widest_row=widest,
                   non_empty_rows=non_empty, skipped=False)
        print(f"  {name:<24} {len(values):>5} rows  {widest:>3} cols wide  "
              f"({non_empty} non-empty)")

    with open(RAW_FILE, "w") as f:
        json.dump({"spreadsheet_id": SPREADSHEET_ID, "title": title,
                   "tabs": tabs, "values": raw}, f, indent=1,
                  ensure_ascii=False)
    os.chmod(RAW_FILE, 0o600)
    print(f"\nRaw capture written to {RAW_FILE}")


if __name__ == "__main__":
    main()
