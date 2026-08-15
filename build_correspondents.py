#!/usr/bin/env python3
"""Stage 1: build the correspondent index from Mail.app's Envelope Index.

Never touches the live database. The caller copies Envelope Index and its
-wal and -shm sidecars to a scratch directory first; this script reads only
that copy, and opens it read-only on top of that.

Schema notes (macOS V10, introspected — not assumed):
  addresses(ROWID, address, comment)   comment holds the display name
  messages(ROWID, sender, subject, date_sent, mailbox, ...)
      sender  -> addresses.ROWID
      mailbox -> mailboxes.ROWID
      date_sent is a Unix epoch
  recipients(message, address, type)   type 0 = To, 1 = Cc
  mailboxes(ROWID, url)                url encodes the account UUID
  labels(message_id, mailbox_id)       Gmail folder membership lives here,
      because Gmail's "Sent Mail" is a label, not a folder: those messages
      sit in All Mail and have no messages.mailbox pointing at Sent.
"""

import json
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT_FILE = os.path.join(ROOT, "correspondents.json")

ACCOUNT_RE = re.compile(r"^(?:imap|pop|ews|exchange)://([^/]+)/", re.I)


def account_uuid(url):
    match = ACCOUNT_RE.match(url or "")
    return match.group(1) if match else "local"


def iso(epoch):
    if not epoch:
        return None
    try:
        return datetime.fromtimestamp(epoch, timezone.utc).isoformat()
    except (ValueError, OSError, OverflowError):
        return None


def connect(path):
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def identify_accounts(conn, addresses):
    """Map each account UUID to the address I send from on it."""
    labels = {}
    sent_mailboxes = [
        (rowid, url) for rowid, url in
        conn.execute("SELECT ROWID, url FROM mailboxes")
        if re.search(r"sent", url or "", re.I)
    ]
    for rowid, url in sent_mailboxes:
        counts = Counter()
        for (sender,) in conn.execute(
                "SELECT sender FROM messages WHERE mailbox=?", (rowid,)):
            counts[sender] += 1
        # Gmail keeps sent mail in All Mail with a Sent label.
        for (sender,) in conn.execute(
                "SELECT m.sender FROM labels l JOIN messages m "
                "ON m.ROWID = l.message_id WHERE l.mailbox_id=?", (rowid,)):
            counts[sender] += 1
        if not counts:
            continue
        uuid = account_uuid(url)
        best = addresses.get(counts.most_common(1)[0][0])
        if best:
            labels.setdefault(uuid, Counter())[best] += sum(counts.values())

    resolved = {uuid: counter.most_common(1)[0][0]
                for uuid, counter in labels.items()}
    own = set()
    for uuid, counter in labels.items():
        own.update(counter)
    return resolved, own


def main():
    sys.stdout.reconfigure(line_buffering=True)
    if len(sys.argv) < 2:
        sys.exit("usage: build_correspondents.py <path-to-copied-envelope-db>")
    db_path = sys.argv[1]
    conn = connect(db_path)

    addresses = {rowid: (address or "").strip().lower()
                 for rowid, address in
                 conn.execute("SELECT ROWID, address FROM addresses")}
    comments = {rowid: (comment or "").strip()
                for rowid, comment in
                conn.execute("SELECT ROWID, comment FROM addresses")}

    account_labels, own_addresses = identify_accounts(conn, addresses)
    mailbox_account = {
        rowid: account_labels.get(account_uuid(url), account_uuid(url))
        for rowid, url in conn.execute("SELECT ROWID, url FROM mailboxes")
    }

    own_ids = {rowid for rowid, address in addresses.items()
               if address in own_addresses}

    records = defaultdict(lambda: {
        "display_names": Counter(), "message_count": 0,
        "first": None, "last": None,
        "from_them": 0, "to_them": 0, "co_recipient": 0,
        "accounts": Counter(),
    })

    message_rows = {}
    scanned = 0
    for rowid, sender, date_sent, mailbox in conn.execute(
            "SELECT ROWID, sender, date_sent, mailbox FROM messages"):
        scanned += 1
        message_rows[rowid] = (sender, date_sent, mailbox)
        if sender in addresses:
            _touch(records[addresses[sender]], comments.get(sender),
                   date_sent, mailbox_account.get(mailbox), "from_them")

    for message, address_id in conn.execute(
            "SELECT message, address FROM recipients"):
        row = message_rows.get(message)
        if not row or address_id not in addresses:
            continue
        sender, date_sent, mailbox = row
        if address_id in own_ids:
            continue                       # my own addresses as recipient
        # "To them" means I sent it. Anyone else on a message I received is a
        # co-recipient: still a real correspondent worth indexing for name
        # lookup, but not someone I have written to.
        direction = "to_them" if sender in own_ids else "co_recipient"
        _touch(records[addresses[address_id]], comments.get(address_id),
               date_sent, mailbox_account.get(mailbox), direction)

    out = []
    for email, data in records.items():
        if not email or "@" not in email:
            continue
        out.append({
            "email": email,
            "domain": email.split("@", 1)[1],
            "display_names": [{"name": name, "count": count}
                              for name, count in data["display_names"].most_common()],
            "message_count": data["message_count"],
            "first_seen_iso": iso(data["first"]),
            "last_seen_iso": iso(data["last"]),
            "direction_counts": {"from_them": data["from_them"],
                                 "to_them": data["to_them"]},
            # Present on a message I received but did not send: indexed for
            # name lookup, not evidence that I have corresponded with them.
            "co_recipient_count": data["co_recipient"],
            "accounts": [a for a, _ in data["accounts"].most_common()],
            "is_own_address": email in own_addresses,
        })
    out.sort(key=lambda r: -r["message_count"])

    with open(OUT_FILE, "w") as f:
        json.dump({
            "source": db_path,
            "built_at": datetime.now(timezone.utc).isoformat(),
            "accounts": sorted(set(account_labels.values())),
            "unique_addresses": len(out),
            "messages_scanned": scanned,
            "correspondents": out,
        }, f, indent=1, ensure_ascii=False)
    os.chmod(OUT_FILE, 0o600)

    report(out, scanned, account_labels)


def _touch(record, comment, date_sent, account, direction):
    if comment:
        record["display_names"][comment] += 1
    record["message_count"] += 1
    record[direction] += 1
    if account:
        record["accounts"][account] += 1
    if date_sent:
        if record["first"] is None or date_sent < record["first"]:
            record["first"] = date_sent
        if record["last"] is None or date_sent > record["last"]:
            record["last"] = date_sent


def report(out, scanned, account_labels):
    dates = [r["first_seen_iso"] for r in out if r["first_seen_iso"]]
    last = [r["last_seen_iso"] for r in out if r["last_seen_iso"]]
    print("\n" + "=" * 70)
    print("CORRESPONDENT INDEX")
    print("=" * 70)
    print(f"  unique addresses   {len(out)}")
    print(f"  messages scanned   {scanned}")
    print(f"  date range         {min(dates)[:10]} → {max(last)[:10]}")
    print(f"  with a display name "
          f"{sum(1 for r in out if r['display_names'])}")
    print(f"  co-recipient only  "
          f"{sum(1 for r in out if not r['direction_counts']['from_them'] and not r['direction_counts']['to_them'])}")
    print(f"  two-way (sent and received) "
          f"{sum(1 for r in out if r['direction_counts']['from_them'] and r['direction_counts']['to_them'])}")
    print(f"\n  accounts found ({len(set(account_labels.values()))}):")
    for uuid, label in sorted(account_labels.items(), key=lambda kv: kv[1]):
        print(f"    {label:<32} {uuid}")


if __name__ == "__main__":
    main()
