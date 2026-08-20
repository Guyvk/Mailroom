#!/usr/bin/env python3
"""Fold WhatsApp chat facts into contacts.json.

    ./venv/bin/python merge_whatsapp.py --dry-run
    ./venv/bin/python merge_whatsapp.py

Adds a `whatsapp` block to each matched contact: counts, dates, cadence,
who opens, reply latency, link domains, and the export filename. Backs up
contacts.json first. No message content is written — only the shape of the
conversation.

Matches made on a first name alone are NOT applied, however unique that
name happens to be in the store. Uniqueness is not identity: "Martin
Michaelis" landing on a CRM row called "Martin Cowork" is a guess, and
this project has treated a wrong merge as worse than a missed one
throughout. Those are listed for a human instead.

Nothing here calls an API.
"""

import argparse
import glob
import json
import os
import re
import shutil
import sys

from mailroom import store as crm_store
from datetime import datetime

ROOT = os.path.dirname(os.path.abspath(__file__))
CONTACTS_FILE = crm_store.CONTACTS_FILE
WHATSAPP_FILE = os.path.join(ROOT, "whatsapp.json")
REPORT_FILE = os.path.join(ROOT, "whatsapp_review.md")

# Tiers that establish identity well enough to write without asking.
HAND = "assigned by hand"

CONFIDENT = {"name", "participant name", "phone", "name contained",
             "near spelling", HAND}


def rank(chat):
    """Which of two chats claiming one contact wins.

    A hand assignment beats any heuristic, however long the other chat is:
    someone looked at it and said whose it was. Between two guesses, the
    longer conversation wins — it is the one more likely to be the real
    relationship rather than a stray thread with a similar name.
    """
    return (chat["matched_how"] == HAND, chat["facts"]["messages_total"])


def load(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError) as exc:
        sys.exit(f"cannot read {os.path.basename(path)}: {exc}")


KEEP_BACKUPS = 10


def prune_backups():
    """Keep the last few backups only.

    This merge is now reachable from a button, so it can run many times a
    day. Each run copies a ~1 MB store; unpruned that is a slow leak of
    disk and a directory nobody can read at a glance. Ten is enough to
    undo a mistake noticed late.
    """
    backups = sorted(glob.glob(f"{CONTACTS_FILE}.*.bak"), key=os.path.getmtime)
    for path in backups[:-KEEP_BACKUPS]:
        try:
            os.remove(path)
        except OSError:
            pass


def block(chat):
    facts = chat["facts"]
    return {
        "source": "export",
        "file": chat["file"],
        "title": chat["title"],
        "matched_how": chat["matched_how"],
        "messages": facts["messages_total"],
        "from_them": facts["messages_from_them"],
        "from_me": facts["messages_from_me"],
        "media": facts["media_shared"],
        "first": facts["first"],
        "last": facts["last"],
        "span_days": facts["span_days"],
        "per_month": facts["per_month"],
        "they_open": facts["they_open"],
        "i_open": facts["i_open"],
        "median_reply_minutes": facts["median_reply_minutes"],
        "link_domains": facts["link_domains"],
        "is_group": facts["is_group"],
        "participants": facts["participants"] if facts["is_group"] else [],
        "dates_unambiguous": facts["dates_unambiguous"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    chats = load(WHATSAPP_FILE)["chats"]
    db = crm_store.open_db()
    contacts = crm_store.all_contacts(db)
    by_id = {c["id"]: c for c in contacts}

    applied, review, phones = [], [], []
    for chat in chats:
        ids = chat["contact_ids"]
        if not ids:
            review.append((chat, "no CRM contact"))
            continue
        if len(ids) > 1:
            review.append((chat, f"{len(ids)} possible contacts"))
            continue
        if chat["matched_how"] not in CONFIDENT:
            review.append((chat, f"matched only on {chat['matched_how']}"))
            continue
        contact = by_id.get(ids[0])
        if not contact:
            review.append((chat, "contact id no longer in the store"))
            continue

        # A contact holds one chat block. Two chats landing on the same
        # person used to mean the second quietly replaced the first, with
        # nothing said — the exact failure this whole review path exists
        # to stop. Keep the longer conversation and hand the other one to
        # a human, who can point it at the right person.
        other = next((k for c, k in applied if c is contact), None)
        if other is not None:
            keep, drop = (chat, other) if rank(chat) > rank(other) \
                         else (other, chat)
            applied = [(c, k) for c, k in applied if c is not contact]
            applied.append((contact, keep))
            who = contact.get("display_name") or contact["id"]
            review.append((drop, f"{who} also matched {keep['title']!r}"
                                 + (", which you assigned by hand"
                                    if keep["matched_how"] == HAND else
                                    ", the longer of the two")
                                 + ". Assign this one to someone else"))
            continue

        applied.append((contact, chat))

        # A phone number from a chat is worth keeping: it is the identifier
        # that survives a job change.
        for phone in chat["facts"]["phones"]:
            digits = re.sub(r"\D", "", phone)
            existing = {re.sub(r"\D", "", str(p))
                        for p in contact.get("phone") or []}
            if digits and digits not in existing:
                phones.append((contact, phone))

    print(f"  chats indexed        {len(chats)}")
    print(f"  facts to attach      {len(applied)}")
    print(f"  phone numbers to add {len(phones)}")
    print(f"  needing a decision   {len(review)}")

    write_report(applied, review)

    if args.dry_run:
        print(f"\n  review file: {os.path.basename(REPORT_FILE)}")
        print("dry run — nothing written")
        return

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = f"{CONTACTS_FILE}.{stamp}.bak"
    shutil.copy2(CONTACTS_FILE, backup)
    os.chmod(backup, 0o600)
    prune_backups()

    for contact, chat in applied:
        contact["whatsapp"] = block(chat)
        # WhatsApp is where most of these conversations actually happen, so
        # it usually holds the true last-contact date.
        last = chat["facts"]["last"]
        if not contact.get("last_seen_iso") or contact["last_seen_iso"] < last:
            contact["last_seen_iso"] = last
        first = chat["facts"]["first"]
        if not contact.get("first_seen_iso") or contact["first_seen_iso"] > first:
            contact["first_seen_iso"] = first
    for contact, phone in phones:
        contact.setdefault("phone", []).append(phone)

    crm_store.log(db, "merge_whatsapp", "merge", None,
                  {"chats": len(applied), "phones": len(phones)})
    crm_store.replace_all(db, contacts, actor="merge_whatsapp")
    crm_store.export_json(db)
    db.close()

    print(f"\nwrote the store, and contacts.json from it. "
          f"backup at {os.path.basename(backup)}")
    print(f"review file: {os.path.basename(REPORT_FILE)}")
    print("re-run build_app.py to see it in the CRM tab.")


def write_report(applied, review):
    lines = ["# WhatsApp chats merged into the CRM", "",
             f"Generated {datetime.now().isoformat(timespec='seconds')}.", "",
             "No message content is stored in contacts.json — only counts, "
             "dates and cadence. The chat text stays inside the .zip exports.",
             ""]
    if review:
        lines += ["## Needs your decision — not merged", ""]
        for chat, why in sorted(review, key=lambda r: -r[0]["facts"]["messages_total"]):
            names = ", ".join(chat["contact_labels"]) or "—"
            lines.append(f"- **{chat['title']}** — {chat['facts']['messages_total']} "
                         f"messages, {chat['facts']['first']} to "
                         f"{chat['facts']['last']}. {why}. Candidates: {names}")
        lines.append("")
    if applied:
        lines += ["## Attached", ""]
        for contact, chat in sorted(applied,
                                    key=lambda r: -r[1]["facts"]["messages_total"]):
            facts = chat["facts"]
            lines.append(
                f"- **{contact.get('display_name') or contact['id']}** — "
                f"{facts['messages_total']} messages over "
                f"{round(facts['span_days']/30)} months "
                f"({facts['per_month']}/month), last {facts['last']} "
                f"[{chat['matched_how']}]")
        lines.append("")
    with open(REPORT_FILE, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines))
    os.chmod(REPORT_FILE, 0o600)


if __name__ == "__main__":
    main()
