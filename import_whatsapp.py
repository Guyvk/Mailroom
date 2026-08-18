#!/usr/bin/env python3
"""Index WhatsApp chat exports and match them to CRM contacts.

    ./venv/bin/python import_whatsapp.py
    ./venv/bin/python import_whatsapp.py --dir "/path/to/exports"

Writes whatsapp.json: per chat, the facts a CRM can use — counts, dates,
cadence, who opens, reply latency, link domains, phone numbers — plus the
path back to the .zip.

Message content is deliberately NOT copied into whatsapp.json. The only
durable copy stays inside the original export, so there is one place to
delete rather than two. summarise_chat.py re-reads the .zip when asked.

Nothing here calls an API. It is a local index.
"""

import argparse
import json
import os
import re
import sys
import unicodedata
from datetime import datetime, timezone

from mailroom import whatsapp
from mailroom.crm_lookup import normalise

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT_FILE = os.path.join(ROOT, "whatsapp.json")
CONTACTS_FILE = os.path.join(ROOT, "contacts.json")
LINKS_FILE = os.path.join(ROOT, "whatsapp_links.json")

DEFAULT_DIR = ("/Users/guyvk/Library/CloudStorage/Dropbox/Guy van Koolwijk/"
               "GvK/Freelance/Regen Org & AI/The Mailroom - app/Whatsapp chats")

# Speaker labels that are me. Lowercased.
OWN_NAMES = {"guy", "guy van koolwijk", "guy v", "gvk", "you"}


def fold(text):
    """Accent- and case-insensitive form, for name matching."""
    text = "".join(c for c in unicodedata.normalize("NFKD", text or "")
                   if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9 ]", " ", text.lower()).strip()


def name_keys(text):
    """Full folded name plus the first+last pair, for near-miss matching.

    The export filename is whatever the phone's address book says, which is
    often shorter or longer than the CRM's version — "Cliff Pules" against
    "Cliff Pulles", "Carl H Smith" against "Carl Hayden Smith". First+last
    catches those without matching on a first name alone, which this project
    has treated as unsafe since the CRM merge.
    """
    folded = fold(text)
    keys = {folded}
    parts = folded.split()
    if len(parts) >= 2:
        keys.add(f"{parts[0]} {parts[-1]}")
    return {k for k in keys if k}


def edit_distance(a, b, cap=2):
    """Levenshtein, abandoned once it exceeds `cap`.

    Exists for the spelling drift between a phone's address book and a
    spreadsheet: "Cliff Pules" against "Cliff Pulles", "Jo Vanneste"
    against "Jo Vaneste", "dell'Erba" against "Dell'Herba".
    """
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1,
                               previous[j - 1] + (ca != cb)))
        if min(current) > cap:
            return cap + 1
        previous = current
    return previous[-1]


def build_index(contacts):
    """Several indexes, coarsest last. Ambiguity is preserved, not resolved."""
    by_name, by_first, by_phone = {}, {}, {}
    full_names = []
    for contact in contacts:
        for field in ("display_name", "company"):
            value = contact.get(field) or ""
            for key in name_keys(value):
                by_name.setdefault(key, []).append(contact["id"])
            folded = fold(value)
            if folded:
                full_names.append((folded, contact["id"]))
                by_first.setdefault(folded.split()[0], []).append(contact["id"])
        for number in contact.get("phone") or []:
            digits = re.sub(r"\D", "", str(number))
            if len(digits) >= 8:
                by_phone.setdefault(digits[-9:], []).append(contact["id"])
    return by_name, by_first, by_phone, full_names


def find_contacts(title, facts, index):
    """(ids, how) for a chat. Tiers run coarsest last and stop on a hit.

    The coarse tiers only fire when they land on exactly one contact. This
    project has treated a first-name match with more than one candidate as
    unsafe since the CRM merge, and nothing about the source changes that —
    a chat titled "Jan" must not pick between two people called Jan.
    """
    by_name, by_first, by_phone, full_names = index

    exact = []
    for key in name_keys(title):
        exact += by_name.get(key, [])
    if exact:
        return list(dict.fromkeys(exact)), "name"

    for who in facts["participants"]:
        hits = []
        for key in name_keys(who):
            hits += by_name.get(key, [])
        if hits:
            return list(dict.fromkeys(hits)), "participant name"

    for phone in facts["phones"]:
        digits = re.sub(r"\D", "", phone)
        if len(digits) >= 9 and by_phone.get(digits[-9:]):
            return list(dict.fromkeys(by_phone[digits[-9:]])), "phone"

    folded = fold(title)

    # The CRM name is a prefix of the export's, or the reverse:
    # "Alexander Keehnen" vs "Alexander Keehnen (Gaianet)".
    contained = list(dict.fromkeys(
        cid for name, cid in full_names
        if name and (folded.startswith(name + " ") or name.startswith(folded + " ")
                     or name == folded)))
    if len(contained) == 1:
        return contained, "name contained"

    # Spelling drift, within two edits.
    near = list(dict.fromkeys(
        cid for name, cid in full_names
        if name and edit_distance(folded, name) <= 2))
    if len(near) == 1:
        return near, "near spelling"

    # A first name, only when it is unique in the store.
    first = folded.split()[0] if folded else ""
    candidates = list(dict.fromkeys(by_first.get(first, [])))
    if len(candidates) == 1:
        return candidates, "unique first name"
    if len(candidates) > 1:
        return candidates, "first name, ambiguous"

    return [], "no match"


def load_links():
    """Chat-to-contact assignments made by hand, keyed by export filename.

    These outrank every heuristic below. A person looking at the chat knows
    who it is; the matcher is only ever guessing from a filename. Keyed on
    the filename rather than the title because the title is derived and the
    filename is what the reader actually chose in WhatsApp.
    """
    if not os.path.exists(LINKS_FILE):
        return {}
    try:
        with open(LINKS_FILE, encoding="utf-8") as handle:
            return json.load(handle) or {}
    except (OSError, ValueError):
        return {}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dir", default=DEFAULT_DIR,
                        help="folder holding the .zip exports")
    args = parser.parse_args()

    if not os.path.isdir(args.dir):
        sys.exit(f"no such folder: {args.dir}")

    contacts = []
    if os.path.exists(CONTACTS_FILE):
        with open(CONTACTS_FILE) as handle:
            contacts = json.load(handle).get("contacts") or []
    index = build_index(contacts)
    links = load_links()
    labels = {c["id"]: (c.get("display_name") or c.get("company") or c["id"])
              for c in contacts}

    chats, skipped = [], []
    for path in whatsapp.chat_files(args.dir):
        text = whatsapp.read_export(path)
        if not text:
            skipped.append((os.path.basename(path), "no readable _chat.txt"))
            continue
        parsed = whatsapp.parse(text)
        facts = whatsapp.profile_facts(parsed, OWN_NAMES)
        if not facts:
            skipped.append((os.path.basename(path), "no messages parsed"))
            continue

        title = whatsapp.chat_title(path)

        matches, how = find_contacts(title, facts, index)

        # A hand assignment wins outright — but only if the contact is
        # actually in the store. One added in the page's CRM tab lives in
        # the browser until apply_edits.py writes it, so the link is kept
        # and reported as pending rather than silently matching nothing.
        link = links.get(os.path.basename(path)) or {}
        wanted = link.get("contact")
        if wanted:
            if wanted in labels:
                matches, how = [wanted], "assigned by hand"
            else:
                matches, how = [], "assigned, contact not saved yet"

        chats.append({
            "title": title,
            "file": os.path.basename(path),
            "path": path,
            "facts": facts,
            "contact_ids": matches,
            "contact_labels": [labels.get(m, m) for m in matches],
            "matched_how": how,
            "assigned_to": wanted or None,
        })

    chats.sort(key=lambda c: -c["facts"]["messages_total"])
    payload = {
        "version": 1,
        "built_at": datetime.now(timezone.utc).isoformat(),
        "source_dir": args.dir,
        "chats": chats,
        "skipped": skipped,
    }
    with open(OUT_FILE, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False)
    os.chmod(OUT_FILE, 0o600)

    report(chats, skipped)


def report(chats, skipped):
    matched = [c for c in chats if len(c["contact_ids"]) == 1]
    ambiguous = [c for c in chats if len(c["contact_ids"]) > 1]
    unmatched = [c for c in chats if not c["contact_ids"]]
    groups = [c for c in chats if c["facts"]["is_group"]]
    messages = sum(c["facts"]["messages_total"] for c in chats)

    print(f"wrote whatsapp.json")
    print(f"  chats indexed          {len(chats)}")
    print(f"  messages parsed        {messages}")
    print(f"  group chats            {len(groups)}")
    print(f"  matched one contact    {len(matched)}")
    print(f"  matched several        {len(ambiguous)}")
    print(f"  matched nothing        {len(unmatched)}")
    if skipped:
        print(f"  skipped                {len(skipped)}")
        for name, why in skipped:
            print(f"    {name}: {why}")

    undated = [c for c in chats if not c["facts"]["dates_unambiguous"]]
    if undated:
        print(f"\n  {len(undated)} chat(s) had no date above the 12th, so "
              f"day-first could not be\n  proven from the file. Read as "
              f"day/month, which is what a NL phone exports.")

    print("\n  busiest chats:")
    for chat in chats[:8]:
        facts = chat["facts"]
        who = chat["contact_labels"][0] if chat["contact_labels"] else "—"
        print(f"    {facts['messages_total']:5} msgs  "
              f"{facts['first']}→{facts['last']}  "
              f"{'group ' if facts['is_group'] else '      '}"
              f"{chat['title'][:26]:26}  -> {who}")

    if ambiguous:
        print("\n  ambiguous, needs a decision:")
        for chat in ambiguous:
            print(f"    {chat['title'][:30]:30} -> "
                  f"{', '.join(chat['contact_labels'])}")
    if unmatched:
        print("\n  no CRM contact yet:")
        for chat in unmatched:
            print(f"    {chat['title'][:30]:30} "
                  f"{chat['facts']['messages_total']} msgs")


if __name__ == "__main__":
    main()
