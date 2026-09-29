"""Keep Mailroom's contacts in Contacts.app, and so on the iPhone.

Asked for on 2026-09-29: "so that I don't have to manually copy/paste info
to my phone/mac". Guy's rules, as he gave them:

  * **All of Mailroom's contacts go over**, confirmed or not.
  * **Mailroom is the source.** A card in Contacts that is not linked to
    a Mailroom contact never comes back — the phone's other 1,300 people
    stay out of the CRM.
  * **A double is not made.** A contact whose email or phone is already
    on a card is linked to that card and adds to it; one that only
    shares a name, or could be one of several cards, waits for a person
    to say which (`review`).
  * **Mailroom wins** where the two disagree.
  * **A change made on the phone to a linked card comes back** — into
    the store at once, through store.apply_edit, logged to `history`
    with actor `contacts`, like an edit typed on the page.

Only six fields are shared: name, company, job title, emails, phones and
links. Notes, discipline, stage and everything else stay on the Mac.

How "who changed it" is known: `contact_cards.base` holds the fields as
both sides last agreed. Against that, a field that differs only on the
card was changed on the phone, only here was changed here, and on both
is a clash Mailroom wins. Lists (emails, phones, links) merge by value:
an address added on either side is kept, one removed on either side is
removed. The first time a pair is linked there is no base, so nothing is
removed: the lists are joined and a field empty on one side is filled
from the other.

Nothing here deletes a card. A contact deleted in Mailroom leaves its
card as it was (`gone`); a card deleted on the phone is not made again
(`removed`) until someone says so in Settings.

contacts_app.py is the only module that talks to Contacts. This one takes
it as `bridge`, so the tests run against a fake book.
"""

import fcntl
import json
import os
import re

from mailroom import store

ACTOR = "contacts"
LOCK_FILE = os.path.join(os.path.dirname(store.DB_FILE), "contacts_sync.lock")
META_KEY = "contacts_sync"

# A read that comes back with far fewer of our cards than we linked is a
# Contacts hiccup, not a phone on which forty people were deleted at once.
# Acting on it would mark them all removed.
MISSING_LIMIT = 10

FIELDS = ("name", "org", "job", "emails", "phones", "urls")
LISTS = ("emails", "phones", "urls")

# Words that start a surname and stay with it: "Guy van Koolwijk" is Guy,
# van Koolwijk — how his own card has it.
PARTICLES = {"van", "de", "der", "den", "het", "ter", "te", "ten", "von",
             "zu", "da", "das", "do", "dos", "du", "di", "del", "della",
             "la", "le", "'t", "bin", "al", "el", "mac", "st."}


# --- keys: what counts as the same value -----------------------------------

def _text_key(value):
    return " ".join(str(value or "").split()).casefold()


def _phone_key(value):
    digits = re.sub(r"\D", "", str(value or ""))
    return digits[-9:] if len(digits) >= 7 else _text_key(value)


def _url_key(value):
    text = str(value or "").strip().lower()
    text = re.sub(r"^https?://", "", text)
    text = re.sub(r"^www\.", "", text)
    return text.rstrip("/")


KEY = {"name": _text_key, "org": _text_key, "job": _text_key,
       "emails": _text_key, "phones": _phone_key, "urls": _url_key}


def _dedupe(values, key):
    out, seen = [], set()
    for v in values or []:
        v = " ".join(str(v or "").split())
        k = key(v)
        if v and k and k not in seen:
            seen.add(k)
            out.append(v)
    return out


def same(field, a, b):
    """Equal the way this sync means it: case and spacing do not count,
    a phone is its last nine digits, a list is a set. None is a side with
    no opinion, and equal to anything."""
    if a is None or b is None:
        return True
    key = KEY[field]
    if field in LISTS:
        return {key(v) for v in a or []} == {key(v) for v in b or []}
    return key(a) == key(b)


# --- the two shapes, in one --------------------------------------------------

def from_contact(c):
    """A Mailroom contact as the six shared fields."""
    emails = [c.get("email")] + list(c.get("alternate_emails") or [])
    phones = c.get("phone")
    phones = phones if isinstance(phones, list) else [phones]
    return {"name": " ".join(str(c.get("display_name") or "").split()),
            "org": " ".join(str(c.get("company") or "").split()),
            "job": " ".join(str(c.get("job_title") or "").split()),
            "emails": _dedupe(emails, _text_key),
            "phones": _dedupe(phones, _phone_key),
            "urls": _dedupe(c.get("links") or [], _url_key)}


def card_name(card):
    return " ".join(f"{card.get('first') or ''} {card.get('last') or ''}"
                    .split())


def from_card(card):
    """A Contacts card as the six shared fields.

    A company card with no first or last name holds no person's name at
    all — Contacts shows its organisation in that place. Its name is None,
    "no opinion", never "", which would read as a name taken off on the
    phone and wipe Mailroom's (it did, for four contacts, 2026-09-29).
    """
    name = card_name(card)
    if not name and card.get("company"):
        name = None
    return {"name": name,
            "org": " ".join(str(card.get("org") or "").split()),
            "job": " ".join(str(card.get("job") or "").split()),
            "emails": _dedupe(card.get("emails"), _text_key),
            "phones": _dedupe(card.get("phones"), _phone_key),
            "urls": _dedupe(card.get("urls"), _url_key)}


def split_name(name):
    """First and last, with a surname's particles kept on the surname."""
    words = str(name or "").split()
    if len(words) < 2:
        return (" ".join(words), "")
    for i in range(1, len(words) - 1):
        if words[i].lower() in PARTICLES:
            return (" ".join(words[:i]), " ".join(words[i:]))
    return (" ".join(words[:-1]), words[-1])


# --- the merge ---------------------------------------------------------------

def _merge_scalar(field, m, c, b):
    if c is None:                       # the card holds no such field
        return m
    if same(field, m, c):
        return m or c
    if b is None:                       # first link: fill, never empty
        return m or c
    if same(field, c, b):               # only Mailroom changed
        return m
    if same(field, m, b):               # only the phone changed
        return c
    return m                            # both: Mailroom wins


def _merge_list(field, m, c, b):
    key = KEY[field]
    mk = {key(v) for v in m}
    ck = {key(v) for v in c}
    if b is None:
        gone = set()
    else:
        bk = {key(v) for v in b}
        gone = (bk - mk) | (bk - ck)    # taken off on either side
    out, seen = [], set()
    for v in list(m) + list(c):
        k = key(v)
        if k in gone or k in seen:
            continue
        seen.add(k)
        out.append(v)
    return out


def merge(m, c, b):
    """The six fields both sides should hold. `b` is None on a first link."""
    out = {}
    for f in FIELDS:
        base = None if b is None else b.get(f, [] if f in LISTS else "")
        if f in LISTS:
            out[f] = _merge_list(f, m[f], c[f], base)
        else:
            out[f] = _merge_scalar(f, m[f], c[f], base)
    return out


def differs(a, b):
    return [f for f in FIELDS if not same(f, a[f], b[f])]


# --- turning the merged fields back into each side ---------------------------

def contact_fields(contact, want):
    """The store edit that makes `contact` hold `want`, or {} for none."""
    have = from_contact(contact)
    fields = {}
    if not same("name", have["name"], want["name"]):
        fields["display_name"] = want["name"] or None
    if not same("org", have["org"], want["org"]):
        fields["company"] = want["org"] or None
    if not same("job", have["job"], want["job"]):
        fields["job_title"] = want["job"] or None
    if not same("emails", have["emails"], want["emails"]):
        keys = [_text_key(v) for v in want["emails"]]
        primary = contact.get("email")
        if not primary or _text_key(primary) not in keys:
            primary = want["emails"][0] if want["emails"] else None
        fields["email"] = primary
        fields["alternate_emails"] = [v for v in want["emails"]
                                      if _text_key(v) != _text_key(primary)]
    if not same("phones", have["phones"], want["phones"]):
        fields["phone"] = list(want["phones"])
    if not same("urls", have["urls"], want["urls"]):
        fields["links"] = list(want["urls"])
    return fields


def _keep_spelling(field, want, card_values):
    """The card's own spelling of a value it already holds, so a number
    written "06 1234 5678" on the phone is not rewritten as "+31612345678"
    and the write does not take a value off only to put it back."""
    key = KEY[field]
    theirs = {key(v): v for v in card_values or []}
    return [theirs.get(key(v), v) for v in want]


def url_label(url):
    return "Where we met" if "maps.apple.com/?ll=" in url else "homepage"


def is_company(want):
    """A company card only when there is no person's name to show, or the
    name is the organisation's own. A contact filed as an organisation
    but named "MEANiX / Cosmin" is a person at GUTS, and a company card
    for them would show GUTS and hide the name."""
    return not want["name"] or same("org", want["name"], want["org"])


def card_op(card, want, contact):
    """The write that makes `card` (None for a new one) hold `want`."""
    if card is None:
        first, last = split_name(want["name"])
        company = is_company(want)
        if company and not want["org"]:
            want = dict(want, org=want["name"])
        urls = list(want["urls"])
        return {"op": "create", "first": "" if company else first,
                "last": "" if company else last, "org": want["org"],
                "job": want["job"], "company": company,
                "emails": list(want["emails"]),
                "phones": list(want["phones"]), "urls": urls,
                "url_labels": [url_label(u) for u in urls]}
    have = from_card(card)
    company = bool(card.get("company")) and is_company(want)
    if company:
        first, last = card.get("first") or "", card.get("last") or ""
    elif have["name"] is not None and same("name", have["name"],
                                           want["name"]):
        first, last = card.get("first") or "", card.get("last") or ""
    else:
        # A new name, or a company card that turns out to be a person.
        first, last = split_name(want["name"])
    urls = _keep_spelling("urls", want["urls"], card.get("urls"))
    return {"op": "update", "id": card["id"], "first": first, "last": last,
            "org": card.get("org") if same("org", have["org"], want["org"])
            else want["org"],
            "job": card.get("job") if same("job", have["job"], want["job"])
            else want["job"],
            "company": company,
            "emails": _keep_spelling("emails", want["emails"],
                                     card.get("emails")),
            "phones": _keep_spelling("phones", want["phones"],
                                     card.get("phones")),
            "urls": urls, "url_labels": [url_label(u) for u in urls]}


# --- the link table ----------------------------------------------------------

def load_links(db):
    rows = {}
    for r in db.execute("SELECT * FROM contact_cards"):
        row = dict(r)
        row["base"] = json.loads(row["base"]) if row["base"] else None
        row["candidates"] = (json.loads(row["candidates"])
                             if row["candidates"] else [])
        rows[row["contact_id"]] = row
    return rows


def save_link(db, contact_id, status, card_id=None, base=None,
              candidates=None, note=None):
    db.execute(
        "INSERT OR REPLACE INTO contact_cards (contact_id, card_id, status, "
        "base, candidates, note, at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (contact_id, card_id, status,
         json.dumps(base, ensure_ascii=False) if base is not None else None,
         json.dumps(candidates, ensure_ascii=False) if candidates else None,
         note, store.now()))


def settings(db):
    row = db.execute("SELECT value FROM meta WHERE key = ?",
                     (META_KEY,)).fetchone()
    try:
        value = json.loads(row["value"]) if row else {}
    except ValueError:
        value = {}
    return value if isinstance(value, dict) else {}


def save_settings(db, value):
    with db:
        store.set_meta(db, META_KEY, value)


# --- matching ----------------------------------------------------------------

def _card_summary(card, why):
    return {"id": card["id"], "name": card_name(card) or card.get("org") or "",
            "org": card.get("org") or "", "emails": card.get("emails") or [],
            "phones": card.get("phones") or [], "why": why}


def _index(cards):
    by_email, by_phone, by_name = {}, {}, {}
    for card in cards:
        for v in card.get("emails") or []:
            by_email.setdefault(_text_key(v), set()).add(card["id"])
        for v in card.get("phones") or []:
            k = _phone_key(v)
            if len(k) >= 7:
                by_phone.setdefault(k, set()).add(card["id"])
        name = _text_key(card_name(card))
        if len(name.split()) >= 2:
            by_name.setdefault(name, set()).add(card["id"])
    return by_email, by_phone, by_name


def match(contact, index, claimed):
    """('link', card_id) | ('review', [(card_id, why)], note) | ('create',)."""
    by_email, by_phone, by_name = index
    mine = from_contact(contact)
    hits = {}
    for v in mine["emails"]:
        for cid in by_email.get(_text_key(v), ()):
            hits.setdefault(cid, "same email")
    for v in mine["phones"]:
        k = _phone_key(v)
        for cid in (by_phone.get(k, ()) if len(k) >= 7 else ()):
            hits.setdefault(cid, "same phone")
    if hits:
        free = [cid for cid in hits if cid not in claimed]
        if len(hits) == 1 and free:
            return ("link", free[0])
        if not free:
            return ("review", sorted(hits.items()),
                    "their card is already linked to someone else in "
                    "Mailroom — maybe a double there")
        return ("review", sorted(hits.items()),
                "more than one card has their address or number")
    name = _text_key(mine["name"])
    if len(name.split()) >= 2 and by_name.get(name):
        return ("review", sorted((cid, "same name") for cid in by_name[name]),
                "a card has the same name, but no address or number in "
                "common")
    return ("create",)


def _find_moved(row, cards, claimed):
    """The card a link lost, found again by what it holds.

    Cards change id when they move between accounts — "On My Mac" into
    iCloud, 2026-09-29, moved all 232 at once. The card keeps what was on
    it, so the one holding exactly the fields last agreed is the same
    card; failing that, the same name and an address or number in common.
    Only a single, unclaimed match counts: two candidates is a guess.
    """
    base = row.get("base")
    if not base:
        return None
    free = [c for c in cards if c["id"] not in claimed]
    exact = [c for c in free if not differs(from_card(c), base)]
    if len(exact) == 1:
        return exact[0]["id"]
    if exact:
        return None
    mail = {_text_key(v) for v in base.get("emails") or []}
    tel = {_phone_key(v) for v in base.get("phones") or []
           if len(_phone_key(v)) >= 7}
    near = []
    for c in free:
        view = from_card(c)
        if view["name"] is not None and not same("name", view["name"],
                                                  base["name"]):
            continue
        if (mail & {_text_key(v) for v in view["emails"]}
                or tel & {_phone_key(v) for v in view["phones"]}):
            near.append(c["id"])
    return near[0] if len(near) == 1 else None


def _worth_a_card(contact):
    mine = from_contact(contact)
    return bool(mine["name"] or mine["org"] or mine["emails"]
                or mine["phones"])


# --- the run -----------------------------------------------------------------

class Busy(RuntimeError):
    """Another sync holds the lock."""


class Untrusted(RuntimeError):
    """The read of Contacts looks wrong; nothing was written."""


def run(db, bridge, dry_run=False):
    """One pass: link, pull what the phone changed, push what Mailroom has.

    Returns a summary. With dry_run nothing is written anywhere — not the
    store, not Contacts — and the summary is what would happen.
    """
    os.makedirs(os.path.dirname(LOCK_FILE), exist_ok=True)
    lock = open(LOCK_FILE, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        raise Busy("a contacts sync is already running")
    try:
        return _run(db, bridge, dry_run)
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def _run(db, bridge, dry_run):
    cards = bridge.read_cards()
    by_id = {c["id"]: c for c in cards}
    links = load_links(db)
    contacts = [c for c in store.all_contacts(db)]
    live = {c["id"] for c in contacts}

    linked = [r for r in links.values()
              if r["status"] == "linked" and r["contact_id"] in live]
    # A card that moved account keeps its fields and loses its id: find
    # it again before anything is judged missing.
    claimed = {r["card_id"] for r in linked if r["card_id"] in by_id}
    relinked = []
    for r in linked:
        if r["card_id"] not in by_id:
            found = _find_moved(r, cards, claimed)
            if found:
                claimed.add(found)
                relinked.append((r["contact_id"], r["card_id"], found))
                r["card_id"] = found
    missing = [r for r in linked if r["card_id"] not in by_id]
    if len(missing) > MISSING_LIMIT and len(missing) > len(linked) // 5:
        raise Untrusted(
            f"Contacts answered with {len(cards)} cards and {len(missing)} "
            "of the linked ones missing — that looks like a bad read, not "
            "a phone on which they were all deleted. Nothing was written.")

    summary = {"relinked": [r[0] for r in relinked],
               "created": [], "updated": [], "pulled": [], "linked": [],
               "review": [], "removed": [], "gone": [], "errors": [],
               "cards": len(cards), "dry_run": dry_run}
    rows = {}          # contact_id -> new link row, written at the end
    for cid, _, found in relinked:
        rows[cid] = dict(links[cid], card_id=found)
    index = _index(cards)

    # Deleted here: the card is left exactly as it is.
    for r in links.values():
        if r["contact_id"] not in live and r["status"] != "gone":
            rows[r["contact_id"]] = dict(r, status="gone",
                                         note="deleted in Mailroom; the "
                                              "card was left as it is")
            summary["gone"].append(r["contact_id"])

    # Confirmed people first, so a card two records could claim goes to
    # the one Guy has vouched for.
    contacts.sort(key=lambda c: (not c.get("confirmed"), c["id"]))
    pushes = []        # (contact, card or None, want)
    for contact in contacts:
        cid = contact["id"]
        row = links.get(cid)
        status = row["status"] if row else None
        if status == "linked":
            card = by_id.get(row["card_id"])
            if card is None:
                rows[cid] = dict(row, status="removed",
                                 note="the card was deleted in Contacts")
                summary["removed"].append(cid)
                continue
            want = merge(from_contact(contact), from_card(card), row["base"])
            pushes.append((contact, card, want, row["base"]))
            continue
        if status in ("removed", "review"):
            continue
        if not _worth_a_card(contact):
            continue
        if status == "create":
            outcome = ("create",)
        elif status == "link":             # chosen in Settings
            card = by_id.get(row["card_id"])
            outcome = (("link", row["card_id"]) if card is not None
                       and row["card_id"] not in claimed else
                       ("review", [], "the card chosen for them is gone "
                                      "or taken — choose again"))
        else:
            outcome = match(contact, index, claimed)
        if outcome[0] == "link":
            card = by_id[outcome[1]]
            claimed.add(card["id"])
            want = merge(from_contact(contact), from_card(card), None)
            pushes.append((contact, card, want, None))
            summary["linked"].append(cid)
        elif outcome[0] == "review":
            cands = [_card_summary(by_id[i], why) for i, why in outcome[1]
                     if i in by_id]
            rows[cid] = {"contact_id": cid, "card_id": None,
                         "status": "review", "base": None,
                         "candidates": cands, "note": outcome[2]}
            summary["review"].append(cid)
        else:
            pushes.append((contact, None, from_contact(contact), None))

    # Work out every write before doing any.
    pulls, ops, op_for = [], [], []
    for contact, card, want, base in pushes:
        fields = contact_fields(contact, want)
        if fields:
            pulls.append((contact, fields))
        if (card is None or differs(from_card(card), want)
                or (card.get("company") and not is_company(want))):
            ops.append(card_op(card, want, contact))
            op_for.append((contact, card, want))
        elif base is None or differs(base, want):
            rows[contact["id"]] = {"contact_id": contact["id"],
                                   "card_id": card["id"], "status": "linked",
                                   "base": want, "candidates": None,
                                   "note": None}
        # else: linked and in step. Nothing to write — except that a row
        # re-linked above is already in `rows`, and keeps its new card id.

    for contact, fields in pulls:
        summary["pulled"].append({"id": contact["id"],
                                  "name": contact.get("display_name")
                                  or contact.get("company") or "",
                                  "fields": sorted(fields)})
    for op, (contact, card, want) in zip(ops, op_for):
        (summary["created"] if card is None else summary["updated"]).append(
            contact["id"])

    if dry_run:
        return summary

    for contact, fields in pulls:
        try:
            store.apply_edit(db, contact["id"], fields, actor=ACTOR)
        except (KeyError, ValueError) as exc:
            summary["errors"].append({"id": contact["id"],
                                      "error": f"not saved here: {exc}"})

    if ops:
        summary["backup"] = bridge.backup(cards)
        results = bridge.write_cards(ops)
        for result, (contact, card, want) in zip(results, op_for):
            cid = contact["id"]
            if result.get("id"):
                rows[cid] = {"contact_id": cid, "card_id": result["id"],
                             "status": "linked", "base": want,
                             "candidates": None, "note": None}
            elif result.get("timed_out") and card is None:
                # It may be there. `match` makes the next pass match them
                # afresh — even someone Settings said to make a card for:
                # a card that was made carries their address or number
                # (or at worst their name, which asks), and is linked
                # rather than made a second time.
                rows[cid] = {"contact_id": cid, "card_id": None,
                             "status": "match", "base": None,
                             "candidates": None,
                             "note": "Contacts did not answer in time"}
                summary["errors"].append({"id": cid, "error": "timed out"})
            else:
                summary["errors"].append({
                    "id": cid, "error": result.get("error") or "timed out"})

    with db:
        for cid, row in rows.items():
            save_link(db, cid, row["status"], row.get("card_id"),
                      row.get("base"), row.get("candidates"), row.get("note"))
        store.log(db, ACTOR, "contacts:sync", None, {
            k: (len(v) if isinstance(v, list) else v)
            for k, v in summary.items() if k != "dry_run"})
    return summary


# --- decisions from Settings -------------------------------------------------

def decide(db, contact_id, choice, card_id=None, prior=None, actor="page"):
    """Answer a `review` row, or put back a card deleted on the phone.

    choice: 'same' (this card is them — link it), 'different' (make them
    a card of their own), 'restore' (make a new card for someone whose
    card was deleted), 'undo' (back to how it was: `review`).
    Returns the row as it was, for Undo.
    """
    links = load_links(db)
    row = links.get(contact_id)
    if row is None:
        raise KeyError(contact_id)
    before = {k: row[k] for k in ("status", "card_id", "note")}
    before["candidates"] = row["candidates"]
    before["base"] = row["base"]
    if choice == "same":
        if not card_id:
            raise ValueError("which card?")
        taken = [r for r in links.values() if r["status"] == "linked"
                 and r["card_id"] == card_id and r["contact_id"] != contact_id]
        if taken:
            raise ValueError("that card is already linked to someone else")
        new = dict(row, status="link", card_id=card_id, note=None)
    elif choice == "different":
        new = dict(row, status="create", card_id=None, note=None)
    elif choice == "restore":
        if row["status"] != "removed":
            raise ValueError("only a card deleted in Contacts is put back")
        new = dict(row, status="create", card_id=None, base=None, note=None)
    elif choice == "undo":
        if not isinstance(prior, dict):     # the row decide() returned
            raise ValueError("nothing to undo to")
        new = dict(row, **{k: prior.get(k) for k in
                           ("status", "card_id", "note", "candidates",
                            "base")})
    else:
        raise ValueError(f"unknown choice {choice!r}")
    with db:
        store.log(db, actor, f"contacts:{choice}", contact_id,
                  {"before": before["status"], "card": new.get("card_id")})
        save_link(db, contact_id, new["status"], new.get("card_id"),
                  new.get("base"), new.get("candidates"), new.get("note"))
    return before


def status(db):
    """What Settings shows: the switch, counts, and the rows that want a
    person — review and removed — with the contact's name on each."""
    links = load_links(db)
    names = {c["id"]: (c.get("display_name") or c.get("company")
                       or c.get("email") or c["id"])
             for c in store.all_contacts(db)}
    counts = {}
    for r in links.values():
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    ask = [dict(contact_id=r["contact_id"], name=names.get(r["contact_id"]),
                status=r["status"], note=r["note"],
                candidates=r["candidates"], card_id=r["card_id"],
                base=r["base"])
           for r in links.values()
           if r["status"] in ("review", "removed")
           and r["contact_id"] in names]
    ask.sort(key=lambda r: (r["status"], str(r["name"]).lower()))
    return {"settings": settings(db), "counts": counts,
            "contacts": len(names), "ask": ask}
