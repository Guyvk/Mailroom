#!/usr/bin/env python3
"""Propose CRM contacts from people who have actually written to you.

    ./venv/bin/python scrape_contacts.py --dry-run
    ./venv/bin/python scrape_contacts.py --discipline pr_co
    ./venv/bin/python scrape_contacts.py --only guy_prco --include-sent

Reads data/messages.json, finds correspondents with no contact record, and
files each one as a **proposal** in the `pending` table — the same place
the CRM tab puts a contact typed in by hand. Nothing here writes
contacts.json. `apply_edits.py` is still what folds proposals into the
store, with its diff and its typed confirmation, which is the point: a
scrape is a guess about who matters, and a guess belongs in front of a
person before it becomes a record.

What it deliberately skips, because a CRM full of these is worse than a
small one:

- **Robots.** no-reply, bounce, mailer-daemon, notifications and friends.
  A newsletter sender is not someone you have a relationship with, and
  `mailroom/classify.py` already owns that judgement — its NOREPLY_RE is
  reused rather than a second copy being written here.
- **Yourself.** Every address in accounts.yaml, and every alias that has
  ever appeared as one of your own senders.
- **Anyone already known.** Matched through `crm_lookup`, which is the
  same index the digest uses, so "already in the CRM" means the same
  thing in both places.
- **List mail.** A message declaring List-Unsubscribe is a broadcast. The
  sender may be a real company, but it did not write to *you*.

Sent mail is a stronger signal than received mail and is off by default
anyway: `--include-sent` adds the people you have written to, which for a
work mailbox is usually the better list and is usually much longer.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import unicodedata
from collections import defaultdict
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mailroom import classify, config, crm_lookup, store          # noqa: E402
from mailroom.classify import NOREPLY_RE, ROLE_RE                 # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))
MESSAGES_FILE = os.path.join(ROOT, "data", "messages.json")

# A person's name, not a mailbox label. "info", "team", "no-reply" as a
# display name tells you nothing and reads as a person in the CRM list.
GENERIC_NAME_RE = re.compile(
    r"^(info|team|support|hello|hi|contact|admin|office|billing|sales|"
    r"news|newsletter|noreply|no-reply|notifications?)$", re.I)

# classify.NOREPLY_RE anchors at the start of the address, which is right
# for what it does there. It is not enough here: the first run of this
# proposed ads-support-noreply@, forms-receipts-noreply@ and
# noreply-dmarc-support@ as people, because in each of those the giveaway
# is in the middle of the local part rather than at the front.
#
# Matched as a whole dot/dash/underscore-separated word, so a person named
# Bouncer or a company called Receipts Ltd is not caught by accident.
ROBOT_LOCAL_RE = re.compile(
    r"(?:^|[._+-])(no-?reply|do-?not-?reply|donotreply|bounces?|"
    r"mailer-?daemon|postmaster|dmarc|abuse|automated|auto-?confirm|"
    r"receipts?|mailer|notifications?|alerts?|unsubscribe|"
    r"confirm|verify|noreply2?)(?:[._+-]|$)", re.I)

# A local part that is a machine identifier rather than a name. Real
# addresses use separators; a 24-character unbroken run of letters and
# digits is a token, and one arrived as
# nrmwc4srgawtenkvoz3uuwslo5hx... proposed as a person.
MACHINE_LOCAL_RE = re.compile(r"^[a-z0-9]{24,}$", re.I)

# Mail-platform subdomains. A single one of these invents a whole cast of
# "people": feedback.emerce.nl produced 61 proposals and om.prnewsonline.com
# another 12, none of them anyone you could write back to.
#
# classify.NOREPLY_RE already covers @reply. @bounces. @mailer. and
# @notifications. — this is the same idea widened to the rest of the
# marketing-automation vocabulary. A real person behind mail.example.com is
# possible and would be missed; that costs one contact typed by hand, while
# the reverse cost is a CRM with seventy robots in it.
ROBOT_SUBDOMAIN_RE = re.compile(
    r"^(om|email|mail|e|em|news|newsletter|feedback|notify|notifications?|"
    r"reply|no-?reply|bounce|bounces|mailer|link|links|click|go|track|"
    r"marketing|mkt|campaign|send|sendgrid|smtp|list|lists|updates)\.", re.I)

# Domains the classifier already knows are services and subscriptions
# rather than people. Reused rather than restated: if a domain is
# "a service you use" in the digest, its sender is not a contact, and one
# list saying so is better than two that can disagree.
SERVICE_DOMAINS = classify.PRODUCT_DOMAINS | classify.READING_DOMAINS


def is_robot(email):
    """A sender that is a system, not someone you could reply to."""
    local, _, domain = email.partition("@")
    if NOREPLY_RE.search(email) or ROBOT_LOCAL_RE.search(local):
        return True
    if MACHINE_LOCAL_RE.match(local):
        return True
    if domain in SERVICE_DOMAINS or domain.endswith(".substack.com"):
        return True
    if ROBOT_SUBDOMAIN_RE.match(domain):
        return True
    return False


def slug(text):
    text = "".join(c for c in unicodedata.normalize("NFKD", text or "")
                   if not unicodedata.combining(c))
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text.lower()).strip("-")
    return text or "contact"


def make_id(email, name):
    """Stable and derived from the address, so re-running proposes the
    same id rather than a second copy of the same person."""
    base = slug(name if name and not GENERIC_NAME_RE.match(name)
                else email.split("@")[0])
    digest = hashlib.sha1(email.encode()).hexdigest()[:6]
    return f"{base}-{digest}"


def own_addresses(archive):
    """Yours: from the roster, and from anything the archive sent as you."""
    mine = set()
    try:
        for account in config.load_roster():
            if account.get("address"):
                mine.add(account["address"].strip().lower())
    except config.ConfigError:
        pass
    for message in archive.get("messages", []):
        if message.get("direction") == "sent":
            for person in message.get("from") or []:
                if person.get("email"):
                    mine.add(person["email"].strip().lower())
    return mine


def already_known(email):
    """Is there a real contact for this address?

    A candidate match does not count. It is the matcher guessing that an
    address belongs to someone already in the CRM — usually from a shared
    company domain — and treating a guess as a record means the person who
    actually wrote to you is never proposed. The digest makes the same
    distinction, through the `suggested` flag build_app.py sets.
    """
    try:
        record = crm_lookup.lookup(email)
    except crm_lookup.CrmDataUnavailable:
        return False
    if not record:
        return False
    if record.get("provenance") == "candidate" and not record.get("confirmed"):
        return False
    return True


def people_from(archive, directions, only_accounts=None):
    """address -> {name, count, first, last, accounts} for real people."""
    mine = own_addresses(archive)
    found = defaultdict(lambda: {"name": "", "count": 0, "first": None,
                                 "last": None, "accounts": set(),
                                 "subjects": []})

    for message in archive.get("messages", []):
        direction = message.get("direction")
        if direction not in directions:
            continue
        # Which mailbox this arrived at (or left from), for --only.
        seen = {s.get("account_key") for s in message.get("seen_in") or []}
        seen.add(message.get("account_key"))
        if only_accounts and not (seen & set(only_accounts)):
            continue
        # A broadcast is not correspondence, however real the sender.
        if direction == "inbox" and message.get("bulk"):
            continue

        field = "from" if direction == "inbox" else "to"
        for person in message.get(field) or []:
            email = (person.get("email") or "").strip().lower()
            if not email or "@" not in email:
                continue
            if email in mine or is_robot(email):
                continue
            entry = found[email]
            entry["count"] += 1
            entry["accounts"].update(k for k in seen if k)
            name = (person.get("name") or "").strip()
            # Longest name wins: "Jane" and "Jane Bloggs" are the same
            # person, and the fuller one is the one worth keeping.
            if name and len(name) > len(entry["name"]):
                entry["name"] = name
            date = message.get("date") or ""
            if date:
                if not entry["first"] or date < entry["first"]:
                    entry["first"] = date
                if not entry["last"] or date > entry["last"]:
                    entry["last"] = date
            subject = (message.get("subject") or "").strip()
            if subject and len(entry["subjects"]) < 3:
                entry["subjects"].append(subject)
    return found


def record_for(email, entry, discipline, minimum_role):
    """One proposed contact, shaped like a contact typed into the page."""
    name = entry["name"]
    if name and GENERIC_NAME_RE.match(name):
        name = ""
    # A role address is a desk. Calling it a person puts "Support" in the
    # CRM as though someone of that name existed.
    role = bool(ROLE_RE.search(email))
    company = email.split("@")[-1]
    return {
        "id": make_id(email, name),
        "display_name": name or (company if role else email.split("@")[0]),
        "email": email,
        "company": "",
        "job_title": "",
        "kind": "organisation" if role else "person",
        "discipline": discipline or "",
        "stage": "",
        "notes": "",
        "alternate_emails": [],
        "phone": [],
        "links": [],
        "confirmed": False,
        "confirmed_at": None,
        "match_confidence": None,
        "match_evidence": [
            f"{entry['count']} message{'s' if entry['count'] != 1 else ''} "
            f"in the archive ({', '.join(sorted(entry['accounts'])) or '—'})",
        ] + [f"subject: {s}" for s in entry["subjects"]],
        "first_seen": (entry["first"] or "")[:10] or None,
        "last_seen": (entry["last"] or "")[:10] or None,
        "message_count": entry["count"],
        "same_company_others": [],
        "source": {"import": "inbox-scrape", "rows": []},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", nargs="+", metavar="KEY",
                        help="limit to mail at these accounts")
    parser.add_argument("--discipline", default="",
                        help="set this discipline on every proposal")
    parser.add_argument("--include-sent", action="store_true",
                        help="also propose people you have written to")
    parser.add_argument("--min-messages", type=int, default=1,
                        help="skip anyone below this many messages")
    parser.add_argument("--dry-run", action="store_true",
                        help="show what would be proposed, write nothing")
    parser.add_argument("--limit", type=int,
                        help="propose at most this many (most mail first)")
    args = parser.parse_args()

    if not os.path.exists(MESSAGES_FILE):
        sys.exit(f"missing {MESSAGES_FILE} — run fetch_mail.py first")
    with open(MESSAGES_FILE) as handle:
        archive = json.load(handle)

    directions = {"inbox"} | ({"sent"} if args.include_sent else set())
    found = people_from(archive, directions, args.only)

    skipped_known = 0
    candidates = []
    for email, entry in found.items():
        if entry["count"] < args.min_messages:
            continue
        if already_known(email):
            skipped_known += 1
            continue
        candidates.append((email, entry))

    candidates.sort(key=lambda pair: (-pair[1]["count"], pair[0]))
    if args.limit:
        candidates = candidates[:args.limit]

    if not candidates:
        print(f"nothing to propose — {len(found)} correspondent(s) seen, "
              f"{skipped_known} already in the CRM")
        return

    records = [record_for(email, entry, args.discipline, args.min_messages)
               for email, entry in candidates]

    print(f"{len(found)} correspondent(s) in "
          f"{'inbox + sent' if args.include_sent else 'inbox'}"
          f"{' at ' + ', '.join(args.only) if args.only else ''}")
    print(f"  {skipped_known} already in the CRM")
    print(f"  {len(records)} proposed"
          + (f", discipline {args.discipline}" if args.discipline else "")
          + "\n")
    for record, (email, entry) in zip(records, candidates):
        accounts = ",".join(sorted(entry["accounts"])) or "—"
        print(f"  {record['message_count']:4}  {record['display_name'][:28]:28}"
              f"  {email[:38]:38}  {accounts}")

    if args.dry_run:
        print("\ndry run — nothing was written")
        return

    db = store.open_db()
    try:
        for record in records:
            store.save_pending(db, "added", record["id"], record,
                               actor="scrape_contacts")
    finally:
        db.close()

    print(f"\n{len(records)} proposal(s) written to the pending table.")
    print("  Review them in the CRM tab, then fold them in with")
    print("    ./venv/bin/python apply_edits.py")
    print("  Nothing has touched contacts.json.")


if __name__ == "__main__":
    main()
