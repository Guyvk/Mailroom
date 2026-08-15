#!/usr/bin/env python3
"""Extract Calendly-booked meetings from the macOS Calendar store.

    ./venv/bin/python build_meetings.py                # last 24 months
    ./venv/bin/python build_meetings.py --months 36
    ./venv/bin/python build_meetings.py --all-events   # not just Calendly

Writes meetings.json: one entry per counterpart address, with every meeting
date, so the CRM can be told when you actually met someone.

Never touches the live database. Calendar.sqlitedb is copied together with
its -wal and -shm sidecars to a scratch directory and the copy is opened
read-only. Missing the sidecars gives stale data — the WAL here is ~2 MB,
so recent events would simply be absent.

Schema, introspected rather than assumed:
  CalendarItem(ROWID, summary, description, start_date, end_date, status,
               calendar_id, url, ...)
      start_date is seconds since 2001-01-01 UTC (Apple epoch), NOT Unix.
  Participant(ROWID, type, status, role, email, is_self, identity_id,
              owner_id)
      owner_id    -> CalendarItem.ROWID
      type 0      = organizer, 1 = attendee
      identity_id -> Identity.ROWID
  Identity(display_name, address, first_name, last_name)

Why Calendly specifically: a Calendly booking is someone who chose to book
time with you and typed their own address into the form. That is a far
stronger contact signal than an arbitrary calendar entry, and the payload
is machine-generated, so the counterpart is unambiguous.
"""

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from collections import defaultdict
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT_FILE = os.path.join(ROOT, "meetings.json")
CAL_DIR = os.path.expanduser("~/Library/Calendars")
CAL_DB = "Calendar.sqlitedb"
SIDECARS = ("-wal", "-shm")

# Apple's Core Data reference date.
APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)

CALENDLY_RE = re.compile(r"calendly", re.I)

# EventKit status: 0 none, 1 confirmed, 2 tentative, 3 cancelled.
CANCELLED = 3

# Calendly prefixes the title of a cancelled booking rather than setting
# CalendarItem.status, so status was 3 for exactly zero events while eight
# titles read "Canceled: ...". Without this the prefix ends up stored as
# part of someone's name and the meeting is counted as though it happened.
CANCEL_RE = re.compile(r"^\s*cancell?ed\s*:\s*", re.I)

# Calendly's default title is "<A> and <B>", and which side is me varies.
TITLE_SPLIT_RE = re.compile(r"\s+and\s+", re.I)

GENERIC_LOCAL = {"info", "hello", "contact", "team", "support", "admin",
                 "office", "bookings", "hi", "mail", "no-reply", "noreply"}


def own_addresses():
    """Every address that is me, so the counterpart is whoever is left."""
    mine = set()
    try:
        from mailroom.config import load_accounts
        for account in load_accounts():
            if account.get("address"):
                mine.add(account["address"].lower())
    except Exception:
        pass
    # accounts.yaml is the source of truth; this is a floor, not a guess.
    mine.update({"guyvankool@gmail.com", "spacekadettinspace@gmail.com",
                 "info@guyvankoolwijk.nl", "guy@spacekadett.de"})
    return mine


def apple_dt(value):
    if value is None:
        return None
    try:
        return APPLE_EPOCH + timedelta(seconds=float(value))
    except (ValueError, OverflowError):
        return None


def copy_db(scratch):
    """Copy the store and BOTH sidecars. Originals are never opened."""
    source = os.path.join(CAL_DIR, CAL_DB)
    if not os.path.exists(source):
        sys.exit(f"no calendar store at {source}")
    copied = []
    for suffix in ("",) + SIDECARS:
        src = source + suffix
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(scratch, CAL_DB + suffix))
            copied.append(CAL_DB + suffix)
    missing = [s for s in SIDECARS if CAL_DB + s not in copied]
    if missing:
        print(f"  note: no {', '.join(missing)} present — nothing to copy")
    return os.path.join(scratch, CAL_DB), copied


def clean_name(raw):
    if not raw:
        return None
    name = CANCEL_RE.sub("", " ".join(str(raw).split())).strip(" ,;")
    # A single letter is not a name. "J and Guy van Koolwijk" yielded "J",
    # which is worse than storing nothing.
    if not name or "@" in name or len(name) < 2:
        return None
    return name


MINE_NAMES = ("guy", "koolwijk")


def name_from_title(summary):
    """Counterpart name from a Calendly title, or None.

    Splits on " and " and returns whichever side is not me — the earlier
    version only ever read the left side, so "Guy van Koolwijk and Gregory
    Alanney" resolved to me and the real name was discarded.

    The caller must only use this when the event has exactly one
    counterpart. With two, the title names one of them and applying it to
    both would attach one person's name to another's address.
    """
    text = CANCEL_RE.sub("", summary or "")
    parts = [p.strip() for p in TITLE_SPLIT_RE.split(text) if p.strip()]
    if len(parts) != 2:
        return None
    theirs = [p for p in parts
              if not any(m in p.lower() for m in MINE_NAMES)]
    if len(theirs) != 1:
        return None
    return clean_name(theirs[0])


def collect(conn, months, all_events, mine):
    now = datetime.now(timezone.utc)
    low = (now - timedelta(days=30 * months) - APPLE_EPOCH).total_seconds()
    high = (now + timedelta(days=1) - APPLE_EPOCH).total_seconds()

    query = ("SELECT ROWID, summary, description, start_date, status "
             "FROM CalendarItem WHERE start_date BETWEEN ? AND ?")
    events = conn.execute(query, (low, high)).fetchall()

    people = defaultdict(lambda: {
        "email": None, "names": [], "meetings": [], "titles": set(),
        "cancelled": 0})
    stats = {"scanned": len(events), "calendly": 0, "cancelled": 0,
             "no_counterpart": 0, "duplicates": 0, "meetings": 0}
    seen = set()

    for rowid, summary, description, start, status in events:
        blob = f"{summary or ''}\n{description or ''}"
        if not all_events and not CALENDLY_RE.search(blob):
            continue
        stats["calendly"] += 1

        when = apple_dt(start)
        if not when:
            continue

        rows = conn.execute(
            "SELECT p.email, p.is_self, p.type, i.display_name, "
            "       i.first_name, i.last_name "
            "FROM Participant p LEFT JOIN Identity i ON i.ROWID = p.identity_id "
            "WHERE p.owner_id = ?", (rowid,)).fetchall()

        cancelled = (status == CANCELLED
                     or bool(CANCEL_RE.match(summary or "")))

        seen_here = []
        for email, is_self, ptype, display, first, last in rows:
            address = (email or "").strip().lower()
            if not address or is_self or address in mine:
                continue
            if address not in [a for a, _ in seen_here]:
                seen_here.append((address, (display, first, last)))

        if not seen_here:
            stats["no_counterpart"] += 1
            continue

        # Title fallback only when it can name exactly one person.
        title_name = (name_from_title(summary)
                      if len(seen_here) == 1 else None)

        counterparts = []
        for address, (display, first, last) in seen_here:
            name = (clean_name(display)
                    or clean_name(" ".join(filter(None, [first, last])))
                    or title_name)
            counterparts.append((address, name))

        for address, name in counterparts:
            # The same booking is synced into more than one local calendar,
            # so identical (person, minute) pairs are one meeting.
            key = (address, when.strftime("%Y-%m-%dT%H:%M"))
            if key in seen:
                stats["duplicates"] += 1
                continue
            seen.add(key)

            entry = people[address]
            entry["email"] = address
            # A name is still worth keeping off a cancelled booking; the
            # meeting itself is not.
            if name and name not in entry["names"]:
                entry["names"].append(name)
            if cancelled:
                entry["cancelled"] += 1
                stats["cancelled"] += 1
                continue
            if summary:
                entry["titles"].add(CANCEL_RE.sub("", summary).strip())
            entry["meetings"].append(when.strftime("%Y-%m-%d"))
            stats["meetings"] += 1

    out = []
    for address, entry in people.items():
        dates = sorted(set(entry["meetings"]))
        if not dates:
            continue
        local = address.split("@")[0]
        out.append({
            "email": address,
            "name": entry["names"][0] if entry["names"] else None,
            "other_names": entry["names"][1:],
            "domain": address.split("@")[-1],
            "meeting_dates": dates,
            "meeting_count": len(dates),
            "first_met": dates[0],
            "last_met": dates[-1],
            "cancelled_count": entry["cancelled"],
            "titles": sorted(entry["titles"])[:3],
            "role_address": local in GENERIC_LOCAL,
        })
    out.sort(key=lambda p: (-p["meeting_count"], p["email"]))
    return out, stats


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--months", type=int, default=24)
    parser.add_argument("--all-events", action="store_true",
                        help="every event, not only Calendly bookings")
    args = parser.parse_args()

    scratch = tempfile.mkdtemp(prefix="mailroom-cal-")
    try:
        path, copied = copy_db(scratch)
        print(f"copied {len(copied)} file(s) to a scratch dir; "
              f"originals not opened")
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        people, stats = collect(conn, args.months, args.all_events,
                                own_addresses())
        conn.close()
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

    payload = {
        "version": 1,
        "built_at": datetime.now(timezone.utc).isoformat(),
        "window_months": args.months,
        "source": "macOS Calendar.sqlitedb (read-only copy)",
        "calendly_only": not args.all_events,
        "stats": stats,
        "people": people,
    }
    with open(OUT_FILE, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False)
    os.chmod(OUT_FILE, 0o600)

    print(f"wrote {os.path.basename(OUT_FILE)}")
    print(f"  events scanned        {stats['scanned']}")
    print(f"  Calendly bookings     {stats['calendly']}")
    print(f"  duplicate syncs       {stats['duplicates']}")
    print(f"  cancelled             {stats['cancelled']}")
    print(f"  no counterpart found  {stats['no_counterpart']}")
    print(f"  meetings kept         {stats['meetings']}")
    print(f"  distinct people       {len(people)}")
    named = sum(1 for p in people if p["name"])
    print(f"    with a name         {named}")
    print(f"    role addresses      {sum(1 for p in people if p['role_address'])}")


if __name__ == "__main__":
    main()
