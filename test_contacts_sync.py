#!/usr/bin/env python3
"""Mailroom's contacts in Contacts.app: the rules Guy set, checked.

    ./venv/bin/python test_contacts_sync.py

Asked for 2026-09-29. What is checked is what the feature promises:

  * every Mailroom contact gets a card, and one whose address or number
    is already on a card is linked to it rather than doubled — both sides
    ending up with what either knew;
  * a name alone, or several possible cards, waits for a person;
  * a card that is not one of Mailroom's people is never written, and
    never comes back into the store;
  * a change on the phone comes back, a change here goes over, and a
    clash is Mailroom's;
  * nothing deletes a card: a contact deleted here leaves it, a card
    deleted on the phone is not made again unless asked;
  * a read that looks wrong writes nothing, a dry run writes nothing, and
    a create that timed out is never made twice;
  * contacts_app.py has no delete, and its scripts are constants.

A fake Contacts throughout, and a scratch store; the real ones are never
opened.
"""

import json
import os
import re
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="mailroom-contacts-")
# Both, before anything imports the store: a test that sets only one of
# them writes into real contacts.
os.environ["MAILROOM_DB"] = os.path.join(TMP, "scratch.db")
os.environ["MAILROOM_CONTACTS"] = os.path.join(TMP, "scratch-contacts.json")
os.environ["MAILROOM_CARDS_BACKUP"] = os.path.join(TMP, "cards")

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
from mailroom import contacts_app, contacts_sync, store      # noqa: E402

failures = []


def check(ok, label):
    print(("  ok   " if ok else "  FAIL ") + label)
    if not ok:
        failures.append(label)


class FakeBook:
    """Contacts.app, as far as contacts_sync can tell."""

    def __init__(self, cards):
        self.cards = {c["id"]: dict(c) for c in cards}
        self.writes = []
        self.backups = 0
        self.timeout_creates = False
        self.seq = 0

    def read_cards(self):
        return [json.loads(json.dumps(c)) for c in self.cards.values()]

    def backup(self, cards):
        self.backups += 1
        return "backup"

    def write_cards(self, ops):
        out = []
        for op in ops:
            self.writes.append(op)
            if op["op"] == "create":
                self.seq += 1
                cid = f"new-{self.seq}:ABPerson"
            else:
                cid = op["id"]
                assert cid in self.cards, "update of a card that is not there"
            card = {k: op[k] for k in ("first", "last", "org", "job",
                                       "company", "emails", "phones", "urls")}
            card["id"] = cid
            self.cards[cid] = card
            # Contacts made it, but answered too late to say so.
            out.append({"timed_out": True} if self.timeout_creates
                       and op["op"] == "create" else {"id": cid})
        return out


def card(cid, first, last="", org="", job="", emails=(), phones=(), urls=()):
    return {"id": cid, "first": first, "last": last, "org": org, "job": job,
            "company": False, "emails": list(emails), "phones": list(phones),
            "urls": list(urls)}


def contact(cid, name, email=None, phone=(), company=None, confirmed=True,
            **more):
    return dict({"id": cid, "display_name": name, "email": email,
                 "alternate_emails": [], "phone": list(phone), "links": [],
                 "company": company, "kind": "person",
                 "confirmed": confirmed}, **more)


db = store.open_db()
store.replace_all(db, [
    contact("ana", "Ana Lopes", "ana@studio.pt", company="Studio"),
    contact("fenno", "Fenno Verdaasdonk", "fenno@krooks.org",
            company="KROOKS Records"),
    contact("sam", "Sam Hill", "sam@new.example"),
    contact("jc", "JC Barat", "jc@allfeat.com"),
    contact("guy", "Guy van Koolwijk", "guy@example.nl"),
    contact("org", None, "hello@appels.nl", company="Appels",
            kind="organisation"),
    contact("empty", None),
], actor="test")

book = FakeBook([
    # Fenno: same address, and the card knows a phone Mailroom does not.
    card("c-fenno", "Fenno", "Verdaasdonk", org="KROOKS.org",
         emails=["Fenno@krooks.org"], phones=["06 3826 1747"]),
    # Sam: only the name is shared.
    card("c-sam", "Sam", "Hill", emails=["sam@old.example"]),
    # JC: two cards carry the address.
    card("c-jc1", "Jc", "Barat", emails=["jc@allfeat.com"]),
    card("c-jc2", "JC", "Barat", emails=["jc@allfeat.com"]),
    # Someone who is only on the phone.
    card("c-mum", "Mum", emails=["mum@example.nl"], phones=["0612345678"]),
])
untouchable = json.dumps(book.cards["c-mum"], sort_keys=True)

print("the first pass")
preview = contacts_sync.run(db, book, dry_run=True)
check(not book.writes and not book.backups,
      "a dry run writes no card and takes no backup")
check(not contacts_sync.load_links(db), "a dry run writes no link")
check(store.get_contact(db, "fenno").get("phone") == [],
      "a dry run writes nothing into the store")
check(len(preview["created"]) == 3 and len(preview["review"]) == 2,
      "the dry run says what a pass would do")

contacts_sync.run(db, book)
links = contacts_sync.load_links(db)
check(book.backups == 1, "the cards are backed up before the first write")
check(links["fenno"]["status"] == "linked"
      and links["fenno"]["card_id"] == "c-fenno",
      "a card with the same address is linked, not doubled")
fcard = book.cards["c-fenno"]
check(fcard["org"] == "KROOKS Records",
      "on a first link Mailroom wins a field both sides fill")
check(store.get_contact(db, "fenno")["phone"] == ["06 3826 1747"],
      "…and a field only the card fills comes into Mailroom")
check(fcard["phones"] == ["06 3826 1747"],
      "the card keeps its own spelling of a number it already had")
check(links["sam"]["status"] == "review"
      and [c["id"] for c in links["sam"]["candidates"]] == ["c-sam"],
      "a name alone waits for a person, with the card it might be")
check(links["jc"]["status"] == "review"
      and len(links["jc"]["candidates"]) == 2,
      "two cards with the address wait for a person")
check(not any(c["id"].startswith("new") and "jc@allfeat.com" in c["emails"]
              for c in book.cards.values()),
      "nobody in review gets a card made for them")
check(links["ana"]["status"] == "linked"
      and links["ana"]["card_id"].startswith("new-"),
      "someone with no card gets one")
guy = next(c for c in book.cards.values()
           if "guy@example.nl" in c["emails"])
check((guy["first"], guy["last"]) == ("Guy", "van Koolwijk"),
      "a surname keeps its particle: Guy / van Koolwijk")
appels = next(c for c in book.cards.values()
              if "hello@appels.nl" in c["emails"])
check(appels["company"] and appels["org"] == "Appels"
      and not appels["first"], "an organisation is a company card")
check("empty" not in links, "a contact with nothing on it gets no card")
check(json.dumps(book.cards["c-mum"], sort_keys=True) == untouchable
      and not any(w.get("id") == "c-mum" for w in book.writes),
      "a card that is not one of Mailroom's people is never written")
check(not any(c.get("display_name") == "Mum"
              or c.get("email") == "mum@example.nl"
              for c in store.all_contacts(db)),
      "…and never comes into the store")

print("\nthe next pass, with nothing changed")
book.writes.clear()
again = contacts_sync.run(db, book)
check(not book.writes and not again["pulled"],
      "in step means no write either way")

print("\na change on the phone comes back")
book.cards["c-fenno"]["job"] = "Label manager"
book.cards["c-fenno"]["emails"].append("fenno@impact.hub")
contacts_sync.run(db, book)
f = store.get_contact(db, "fenno")
check(f["job_title"] == "Label manager", "a job title typed on the phone")
check(f["alternate_emails"] == ["fenno@impact.hub"]
      and f["email"] == "fenno@krooks.org",
      "an address added on the phone, the primary kept")
row = db.execute("SELECT actor FROM history WHERE action = 'edit' AND "
                 "key = 'fenno' ORDER BY seq DESC LIMIT 1").fetchone()
check(row and row["actor"] == "contacts",
      "it is logged to history as the phone's edit")

print("\na change here goes over")
book.writes.clear()
store.apply_edit(db, "fenno", {"company": "Impact Hub"}, actor="test")
contacts_sync.run(db, book)
check(book.cards["c-fenno"]["org"] == "Impact Hub"
      and len(book.writes) == 1, "a company changed here, one write")

print("\nboth changed: Mailroom wins")
store.apply_edit(db, "fenno", {"company": "Mailroom's"}, actor="test")
book.cards["c-fenno"]["org"] = "Phone's"
contacts_sync.run(db, book)
check(book.cards["c-fenno"]["org"] == "Mailroom's"
      and store.get_contact(db, "fenno")["company"] == "Mailroom's",
      "the clash goes Mailroom's way on both sides")

print("\ntaking a value off")
book.cards["c-fenno"]["emails"].remove("fenno@impact.hub")
contacts_sync.run(db, book)
check(store.get_contact(db, "fenno")["alternate_emails"] == [],
      "an address removed on the phone is removed here")
store.apply_edit(db, "fenno", {"phone": []}, actor="test")
contacts_sync.run(db, book)
check(book.cards["c-fenno"]["phones"] == [],
      "a number removed here is removed from the card")

print("\nnothing deletes a card")
ana_card = links["ana"]["card_id"]
del book.cards[ana_card]
book.writes.clear()
contacts_sync.run(db, book)
check(contacts_sync.load_links(db)["ana"]["status"] == "removed"
      and not book.writes,
      "a card deleted on the phone is not made again")
contacts_sync.decide(db, "ana", "restore")
contacts_sync.run(db, book)
check(contacts_sync.load_links(db)["ana"]["status"] == "linked"
      and len(book.writes) == 1 and book.writes[0]["op"] == "create",
      "…until Put it back says so")
with db:
    store.delete_contact(db, "guy", actor="test")
book.writes.clear()
contacts_sync.run(db, book)
check(contacts_sync.load_links(db)["guy"]["status"] == "gone"
      and guy["id"] in book.cards and not book.writes,
      "a contact deleted here leaves its card as it was")

print("\ndecisions")
contacts_sync.decide(db, "sam", "same", card_id="c-sam")
contacts_sync.run(db, book)
s = book.cards["c-sam"]
check(contacts_sync.load_links(db)["sam"]["card_id"] == "c-sam"
      and set(s["emails"]) == {"sam@new.example", "sam@old.example"},
      "This is them links the card and joins what both knew")
try:
    contacts_sync.decide(db, "jc", "same", card_id="c-sam")
    check(False, "a card linked to someone cannot be linked to another")
except ValueError:
    check(True, "a card linked to someone cannot be linked to another")
before = contacts_sync.decide(db, "jc", "different")
check(contacts_sync.load_links(db)["jc"]["status"] == "create",
      "Someone else gives them their own card")
contacts_sync.decide(db, "jc", "undo", prior=before)
check(contacts_sync.load_links(db)["jc"]["status"] == "review",
      "Undo puts the row back as it was")

print("\na read that looks wrong")
store.replace_all(db, store.all_contacts(db) + [
    contact(f"p{i}", f"Person {i}", f"p{i}@x.example") for i in range(30)],
    actor="test")
contacts_sync.run(db, book)
empty = FakeBook([])
try:
    contacts_sync.run(db, empty)
    check(False, "an empty read is refused")
except contacts_sync.Untrusted:
    check(True, "an empty read is refused")
check(not empty.writes and all(
    r["status"] != "removed" or r["contact_id"] == "ana"
    for r in contacts_sync.load_links(db).values()),
    "…and nothing is marked removed or written")

print("\na create that timed out")
store.replace_all(db, store.all_contacts(db) + [
    contact("late", "Late Person", "late@x.example")], actor="test")
book.timeout_creates = True
book.writes.clear()
contacts_sync.run(db, book)
book.timeout_creates = False
check(contacts_sync.load_links(db)["late"]["status"] == "match",
      "may-have-been-made is matched afresh next time")
book.writes.clear()
contacts_sync.run(db, book)
late = contacts_sync.load_links(db)["late"]
check(late["status"] == "linked" and not any(
    w["op"] == "create" for w in book.writes),
    "…and the card it did make is linked, not made twice")

print("\na person filed as an organisation")
store.replace_all(db, store.all_contacts(db) + [
    contact("meanix", "MEANiX / Cosmin", "cosmin@guts.example",
            company="GUTS", kind="organisation"),
    contact("pinup", None, "seo@pinup.example", company="Pin Up",
            kind="organisation")], actor="test")
contacts_sync.run(db, book)
lk = contacts_sync.load_links(db)
mc, pc = book.cards[lk["meanix"]["card_id"]], book.cards[lk["pinup"]["card_id"]]
check(not mc["company"] and mc["last"] == "Cosmin" and mc["org"] == "GUTS",
      "a named contact is a person card at their organisation")
check(pc["company"] and pc["org"] == "Pin Up" and not pc["first"],
      "an organisation with no person's name is a company card")
# The card that did the damage on 2026-09-29: a company card made for a
# named contact, whose empty name read as a name taken off on the phone.
mc.update(first="", last="", company=True)
book.writes.clear()
contacts_sync.run(db, book)
check(store.get_contact(db, "meanix")["display_name"] == "MEANiX / Cosmin",
      "a company card's empty name never wipes the name here")
check(not book.cards[lk["meanix"]["card_id"]]["company"]
      and book.cards[lk["meanix"]["card_id"]]["last"] == "Cosmin",
      "…and the card is turned into the person it is")
book.writes.clear()
contacts_sync.run(db, book)
check(not book.writes and store.get_contact(db, "pinup")["display_name"]
      is None, "a company card in step is left alone, and names nobody")

print("\ncards that moved account")
# Every card gets a new id, as when "On My Mac" moves into iCloud.
moved = {}
for old_id, c in list(book.cards.items()):
    moved[old_id] = "icloud-" + old_id
    book.cards[moved[old_id]] = dict(c, id=moved[old_id])
    del book.cards[old_id]
before_links = {k: r["card_id"] for k, r in
                contacts_sync.load_links(db).items() if r["status"] == "linked"}
book.writes.clear()
got = contacts_sync.run(db, book)
after = contacts_sync.load_links(db)
check(all(after[k]["card_id"] == moved[v] for k, v in before_links.items()),
      "every link finds its card again under the new id")
check(not book.writes and not got["created"] and not got["removed"],
      "…and nothing is made twice or marked removed")
check(len(got["relinked"]) == len(before_links), "the summary counts them")
book.writes.clear()
check(not contacts_sync.run(db, book)["relinked"] and not book.writes,
      "the next pass is in step")

print("\nits own table")
store.clear_pending(db)
check(db.execute("SELECT COUNT(*) FROM contact_cards").fetchone()[0] > 0,
      "clear_pending leaves the links alone")

print("\ncontacts_app.py")
src = open(os.path.join(ROOT, "mailroom", "contacts_app.py")).read()
scripts = contacts_app._READ + contacts_app._WRITE
check(not re.search(r"delete\s+(person|p\b|group|every person)", scripts),
      "no script can delete a card or a group")
check("delete e" in scripts and "delete ph" in scripts,
      "…only a value on a card (an email, phone or link)")
check(contacts_app.STRIDE == 11 and "div 11" in contacts_app._WRITE
      and "b + 11" in contacts_app._WRITE,
      "the write script and STRIDE agree")
check("%" not in contacts_app._WRITE and ".format(" not in src
      and "f'''" not in src and 'f"""' not in src,
      "the scripts are constants; values go in as argv")
check(contacts_app._clean('a\x1db\x1fc\n d') == "abc d",
      "a value cannot carry a separator")

print()
if failures:
    print(f"contacts sync: {len(failures)} FAILED")
    sys.exit(1)
print("contacts sync: all checks passed")
