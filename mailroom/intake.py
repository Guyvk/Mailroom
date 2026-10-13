"""Collect what people typed into the intake form, into `pending`.

The form (intake/index.html) runs on a phone, on any network, and cannot
reach this machine: serve.py binds 127.0.0.1 and must go on doing so. So it
writes one row into a Supabase table instead, and this module is the other
half — run from refresh.py, pull_intake.py and serve.py's /crm/intake,
which the page calls on load. The page never talks to Supabase itself.

What it does, in order:

  1. read every row in `intake`, with the secret key from .env;
  2. turn each into a hand-added-shaped contact and save it into `pending`
     as kind `added` — a proposal, waiting on Apply like any contact typed
     in by hand, because a stranger's typing must not become a confirmed
     contact on its own;
  3. only then delete those rows in Supabase.

Step 3 after step 2 means a failure in between leaves a row in both places,
never in neither. The contact id is derived from the Supabase row id, so the
next pull finds the same id and skips it rather than proposing it twice.

Nothing here reads the CRM out to anywhere. The only thing that crosses the
network towards Supabase is the list of row ids to delete.
"""

import datetime as dt
import os
import re
import subprocess
import sys
import unicodedata

import requests

from . import envfile, store, welcome

DEFAULT_URL = "https://ncannxpmlcanpoqpsfmk.supabase.co"
TABLE = "intake"
TIMEOUT = 20
# One pull takes at most this many; the rest wait for the next. The table's
# flood guard caps it at 500 anyway.
BATCH = 200

# Mirrors the check constraints in supabase/intake.sql. Enforced again here
# because the table is on someone else's server and this is the gate into
# ours.
LIMITS = {"name": 120, "email": 200, "phone": 40, "company": 120,
          "job_title": 120, "note": 1000,
          # Where they are based, typed (2026-10-02) — not the pin below.
          "location": 120,
          # A project talked about while the form was open (2026-10-02):
          # the opp dialog's fields, behind a toggle at the bottom.
          "project_title": 160, "project_organisation": 120,
          "project_next_step": 200, "project_notes": 1000}
# Picked, not typed: a discipline from the form's list, and a date.
PROJECT_DISCIPLINE_MAX = 40
# Where the form was filled in, from the iPhone's location (2026-09-25).
LOCATION = ("latitude", "longitude", "accuracy_m")
# Every column the form may write, in the order the grant names them.
FIELDS = (tuple(LIMITS) + ("follow_up", "project_discipline", "project_due")
          + LOCATION)
PROJECT = ("project_title", "project_organisation", "project_discipline",
           "project_next_step", "project_due", "project_notes")
NOTE_URL = re.compile(r"\b(?:https?://|www\.)[^\s<>\"'()]+[^\s<>\"'().,;:!?]", re.I)
EMAIL_SHAPE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
# How far ahead a catch-up date may be; the table's trigger says the same.
MAX_AHEAD_DAYS = 1095
# The table's check on accuracy_m. A fix vaguer than this is not a place.
MAX_ACCURACY_M = 100_000

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLACENAME_SRC = os.path.join(ROOT, "mailroom", "placename.swift")
PLACENAME_BIN = os.path.join(ROOT, "data", "bin", "placename")


class IntakeError(Exception):
    pass


def settings():
    """(url, secret) from .env, the file winning over this process.

    Same reason as serve.py's credential test: refresh.py and pull_intake.py
    are fresh processes that read .env, so the file is what "is it set up"
    means.
    """
    stored = envfile.read()
    url = (stored.get("MAILROOM_SUPABASE_URL")
           or os.environ.get("MAILROOM_SUPABASE_URL") or DEFAULT_URL)
    secret = (stored.get("MAILROOM_SUPABASE_SECRET_KEY")
              or os.environ.get("MAILROOM_SUPABASE_SECRET_KEY") or "")
    return url.rstrip("/"), secret


def _clean(value, limit):
    if value is None:
        return ""
    text = " ".join(str(value).split())
    return text[:limit]


def _slug(text):
    text = unicodedata.normalize("NFKD", str(text or "").lower())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-") or "contact"


def clean_phone(text):
    """+ and digits when the number is international, as typed otherwise.

    The form already sends +31625084017 for "Netherlands, 0625084017"; this
    only tidies what it sent, so a number typed as "+31 6 2508 4017" still
    lands dialable. A number with no + is left alone rather than guessed at.
    """
    text = _clean(text, LIMITS["phone"])
    compact = re.sub(r"[\s().-]", "", text)
    if compact.startswith("00") and compact[2:].isdigit():
        compact = "+" + compact[2:]
    if re.fullmatch(r"\+\d{7,15}", compact):
        return compact
    return text


def clean_date(text, today=None):
    """An ISO date from today to three years ahead, else ""."""
    try:
        day = dt.date.fromisoformat(str(text or "")[:10])
    except ValueError:
        return ""
    today = today or dt.date.today()
    if not (today - dt.timedelta(days=1) <= day
            <= today + dt.timedelta(days=MAX_AHEAD_DAYS)):
        return ""
    return day.isoformat()


def clean_location(row):
    """(latitude, longitude, accuracy in metres) from a row, or None.

    All three or nothing, the same rule as the table's check: half a
    position is not somewhere.
    """
    try:
        lat, lon, acc = (float(row.get(k)) for k in LOCATION)
    except (TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180
            and 0 <= acc <= MAX_ACCURACY_M):
        return None
    return round(lat, 5), round(lon, 5), round(acc)


def maps_link(lat, lon):
    """An Apple Maps pin. Opens in Maps on the Mac and on the phone alike."""
    return f"https://maps.apple.com/?ll={lat:.5f},{lon:.5f}&q=Where%20we%20met"


def _placename_binary():
    """The compiled geocoder, built from placename.swift when missing or
    older than its source. None where it cannot be had (not a Mac, no
    Swift toolchain) — a place name is a nicety, never a requirement."""
    if sys.platform != "darwin" or not os.path.exists(PLACENAME_SRC):
        return None
    try:
        if (os.path.exists(PLACENAME_BIN) and os.path.getmtime(PLACENAME_BIN)
                >= os.path.getmtime(PLACENAME_SRC)):
            return PLACENAME_BIN
        os.makedirs(os.path.dirname(PLACENAME_BIN), exist_ok=True)
        tmp = PLACENAME_BIN + ".tmp"
        subprocess.run(["swiftc", "-O", PLACENAME_SRC, "-o", tmp],
                       check=True, capture_output=True, timeout=180)
        os.replace(tmp, PLACENAME_BIN)
        return PLACENAME_BIN
    except (OSError, subprocess.SubprocessError):
        return None


def place_name(lat, lon):
    """"Max Euweplein 29, Amsterdam, Netherlands", or "" when unknown.

    Asks macOS's geocoder, so the point goes to Apple — as it would by
    opening the Maps link — and nowhere else. A failure is quiet: the
    coordinates and the link are still on the contact.
    """
    exe = _placename_binary()
    if not exe:
        return ""
    try:
        out = subprocess.run([exe, repr(float(lat)), repr(float(lon))],
                             capture_output=True, text=True, timeout=12)
    except (OSError, subprocess.SubprocessError):
        return ""
    return _clean(out.stdout, 200) if out.returncode == 0 else ""


def _distance(metres):
    return f"{metres} m" if metres < 1000 else f"{metres / 1000:.1f} km".replace(".0 km", " km")


def contact_id(row):
    """Stable across pulls, so a row collected twice is proposed once."""
    # The whole id: a prefix could be shared, and a shared id would skip
    # the second person as "already waiting".
    rid = re.sub(r"[^0-9a-f]", "", str(row.get("id", "")).lower())
    if not rid:
        raise IntakeError("row has no id")
    return f"intake-{_slug(row.get('name'))[:40]}-{rid}"


def to_contact(row, place=None):
    """A form row as the page's hand-added contact, or None if unusable.

    Shaped like blankContact() in build_app.py so the page draws it as one
    of its own additions (`_added`), and apply_edits.py accepts it: an id,
    and a name or an address.

    `place(lat, lon)` names a location; pull() passes place_name. Left
    out, the note gives the coordinates instead, so this stays pure.
    """
    f = {k: _clean(row.get(k), n) for k, n in LIMITS.items()}
    if f["note"]:
        # Notes keep their line breaks; everything else is one line.
        f["note"] = str(row.get("note") or "").strip()[:LIMITS["note"]]
    f["phone"] = clean_phone(row.get("phone"))
    email = f["email"].lower()
    if email and not EMAIL_SHAPE.match(email):
        email = ""
    if not f["name"] or not (email or f["phone"]):
        return None

    when = str(row.get("created_at") or "")[:10] or dt.date.today().isoformat()
    note = f"Added themselves through the intake form on {when}"
    links = []
    where = clean_location(row)
    if where:
        lat, lon, acc = where
        name = (place(lat, lon) if place else "") or f"{lat:.5f}, {lon:.5f}"
        note += f", at {name} (to within {_distance(acc)})"
        links.append(maps_link(lat, lon))
    note += "."
    if f["note"]:
        # A web address in the note goes to Links, the way the page moves
        # one typed into notes (2026-09-28); the words stay.
        for url in NOTE_URL.findall(f["note"]):
            full = url if url.lower().startswith("http") else "https://" + url
            if full not in links:
                links.append(full)
        f["note"] = re.sub(r"[ \t]{2,}", " ", NOTE_URL.sub("", f["note"])).strip()
    if f["note"]:
        note += "\n\n" + f["note"]
    return {
        "id": contact_id(row), "_added": True,
        "display_name": f["name"], "job_title": f["job_title"],
        "email": email, "alternate_emails": [], "email_tags": {},
        "company": f["company"], "location": f["location"],
        "kind": "person", "discipline": "",
        "stage": "", "follow_up": clean_date(row.get("follow_up")),
        "notes": note,
        "phone": [f["phone"]] if f["phone"] else [], "links": links,
        "confirmed": False, "confirmed_at": None, "match_confidence": None,
        "match_evidence": ["added through the intake form"],
        "candidates": [], "first_seen": None, "last_seen": None,
        "message_count": 0, "same_company_others": [], "source_rows": [],
        "meetings": None,
        "source": {"import": "intake-form", "rows": [],
                   "at": str(row.get("created_at") or "") or None},
    }


def to_opportunity(row, cid, disciplines=None):
    """The project typed on the form, as fields for store.save_opportunity,
    or None when nothing was typed there.

    It goes in at Open, like one made in the dialog. A discipline is
    matched to the Settings list's own spelling (the form's list is a
    copy and may lag); one not on the list is kept only if it is a name
    the list could hold. No title but something else filled in still
    makes one — the words are worth more than the missing line — named
    after the day.
    """
    f = {k: _clean(row.get(k), LIMITS[k]) for k in PROJECT if k in LIMITS}
    notes = str(row.get("project_notes") or "").strip()[
        :LIMITS["project_notes"]]
    due = clean_date(row.get("project_due"))
    disc = _clean(row.get("project_discipline"), PROJECT_DISCIPLINE_MAX)
    if not (f["project_title"] or f["project_organisation"] or disc
            or f["project_next_step"] or due or notes):
        return None
    if disc:
        known = {str(d.get("name") or "").lower(): d.get("name")
                 for d in (disciplines or []) if isinstance(d, dict)}
        disc = known.get(disc.lower()) or (
            disc if store._DISC_NAME.match(disc) else "")
    when = str(row.get("created_at") or "")[:10] or dt.date.today().isoformat()
    return {"contact_id": cid,
            "title": f["project_title"] or f"Project talked about on {when}",
            "organisation": f["project_organisation"] or None,
            "discipline": disc or None,
            "next_step": f["project_next_step"] or None,
            "due": due or None, "notes": notes or None, "stage": "open"}


def _has_project(db, cid, title):
    return db.execute("SELECT 1 FROM opportunities WHERE contact_id = ? "
                      "AND title = ?", (cid, title)).fetchone() is not None


def _headers(secret):
    # The new-style secret key goes in `apikey` alone; it is not a JWT.
    return {"apikey": secret, "Accept": "application/json"}


def fetch_rows(url, secret, http=requests):
    r = http.get(f"{url}/rest/v1/{TABLE}",
                 params={"select": "*", "order": "created_at.asc",
                         "limit": str(BATCH)},
                 headers=_headers(secret), timeout=TIMEOUT)
    if r.status_code != 200:
        raise IntakeError(f"reading the form entries failed: HTTP "
                          f"{r.status_code} {r.text[:200]}")
    rows = r.json()
    if not isinstance(rows, list):
        raise IntakeError("reading the form entries returned something "
                          "that is not a list")
    return rows


def delete_rows(url, secret, ids, http=requests):
    if not ids:
        return
    quoted = ",".join(f'"{i}"' for i in ids)
    r = http.delete(f"{url}/rest/v1/{TABLE}",
                    params={"id": f"in.({quoted})"},
                    headers=dict(_headers(secret), Prefer="return=minimal"),
                    timeout=TIMEOUT)
    if r.status_code not in (200, 204):
        raise IntakeError(f"clearing collected entries failed: HTTP "
                          f"{r.status_code} {r.text[:200]}")


def _name_key(text):
    text = unicodedata.normalize("NFKD", str(text or "").casefold())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return " ".join(re.sub(r"[^\w\s]", " ", text).split())


def _phone_key(text):
    """The last nine digits: enough to be a number, and blind to whether
    it was typed +351, 00351 or 0 in front."""
    digits = re.sub(r"\D", "", str(text or ""))
    return digits[-9:] if len(digits) >= 8 else ""


# Strongest first. An address is a person; a number nearly so; a full name
# is only a hint, which is why one word never counts.
WHY = ("same email", "same phone number", "same name")


def possible_duplicates(contact, others, limit=3):
    """Who in `others` this might be, as [{id, name, why}], strongest first.

    A hint for the reader, never an action: nothing is merged or dropped on
    the strength of it. `others` is the CRM plus the additions still waiting
    on Apply, so two form entries from one person find each other too.
    """
    email = (contact.get("email") or "").casefold()
    phones = {_phone_key(p) for p in contact.get("phone") or []} - {""}
    name = _name_key(contact.get("display_name"))
    if len(name.split()) < 2:
        name = ""
    found = {}
    for other in others:
        oid = other.get("id")
        if not oid or oid == contact.get("id"):
            continue
        addrs = {str(a).casefold() for a in
                 [other.get("email")] + list(other.get("alternate_emails") or [])
                 if a}
        why = None
        if email and email in addrs:
            why = WHY[0]
        elif phones & {_phone_key(p) for p in other.get("phone") or []}:
            why = WHY[1]
        elif name and name == _name_key(other.get("display_name")):
            why = WHY[2]
        if why:
            found[oid] = {"id": oid, "why": why,
                          "name": other.get("display_name")
                          or other.get("email") or oid}
    ranked = sorted(found.values(), key=lambda d: WHY.index(d["why"]))
    return ranked[:limit]


def _already_have(db, cid):
    if store.get_contact(db, cid):
        return "in the CRM"
    row = db.execute("SELECT 1 FROM pending WHERE kind = 'added' AND key = ?",
                     (cid,)).fetchone()
    return "waiting on Apply" if row else None


def pull(db=None, http=requests):
    """Move every form entry into `pending`. Returns a summary dict.

    Raises IntakeError when it is not set up or Supabase will not answer;
    in that case nothing was deleted anywhere.

    The welcome mail is normally sent by the Supabase function the moment
    the entry lands (supabase/functions/welcome), which writes what it did
    on the row. So each row says one of: done there (recorded here), still
    in flight (left in Supabase for the next pull, so its outcome is not
    lost with the row), or nobody took it — then this Mac claims it the
    same way the function would and sends it itself, after collecting.
    """
    url, secret = settings()
    if not secret:
        raise IntakeError("MAILROOM_SUPABASE_SECRET_KEY is not in .env")
    rows = fetch_rows(url, secret, http=http)

    own = db is None
    db = db or store.open_db()
    added, skipped, refused, done, entries = [], [], [], [], []
    fresh = []          # proposed by this pull, and this Mac is to welcome
    try:
        welcome_on = bool(rows) and welcome.load(db).get("enabled")
        others = (store.all_contacts(db) + store.load_pending(db)["added"]
                  if rows else [])
        disciplines = store.load_disciplines(db) if rows else None
        projects = []
        for row in rows:
            rid = row.get("id")
            if not rid:
                continue
            contact = to_contact(row, place=place_name)
            if contact is None:
                # Junk that got past the table's checks: nothing to propose,
                # and leaving it would re-refuse it on every pull.
                refused.append(str(rid))
                store.log(db, "intake", "intake:refused", str(rid),
                          {"name": _clean(row.get("name"), 60)})
                db.commit()
                done.append(rid)
                continue
            entry = None
            # The project first, so a pull that dies before the row is
            # deleted finds it on the next one and makes it once: keyed on
            # the contact and the title, not on whether the contact is new.
            opp = to_opportunity(row, contact["id"], disciplines)
            if opp and not _has_project(db, contact["id"], opp["title"]):
                opp = store.save_opportunity(db, opp, actor="intake")
                projects.append({"id": opp["id"], "title": opp["title"],
                                 "contact": contact["display_name"]})
            else:
                opp = None
            have = _already_have(db, contact["id"])
            if have:
                skipped.append((contact["id"], have))
            else:
                # Underscored, so apply_edits.py strips it: a hint for the
                # page, not a field on the contact.
                contact["_duplicates"] = possible_duplicates(contact, others)
                store.save_pending(db, "added", contact["id"], contact,
                                   actor="intake")
                others.append(contact)
                added.append(contact["display_name"])
                entry = {"id": contact["id"], "name": contact["display_name"],
                         "duplicates": contact["_duplicates"]}
                if opp:
                    entry["project"] = {"id": opp["id"], "title": opp["title"]}
                entries.append(entry)

            status = row.get("welcome_status")
            if status in welcome.CLOUD_FINAL:
                got = welcome.record_cloud(db, contact, status,
                                           row.get("welcome_detail"))
            elif status == "sending" and _recent(row.get("welcome_at")):
                # In flight in Supabase. Keep the row one more pull so the
                # outcome arrives with it; the contact is already proposed.
                got = {"status": "sending"}
                if entry:
                    entry["welcome"] = got
                continue
            elif status is None and entry and welcome_on:
                claim = claim_row(url, secret, rid, http=http)
                if claim is False:
                    # The function took it between our read and now.
                    got = {"status": "sending"}
                    entry["welcome"] = got
                    continue
                fresh.append(contact)
                got = None
            else:
                got = None
            if entry and got:
                entry["welcome"] = {"status": got["status"],
                                    "detail": got.get("detail")}
            done.append(rid)
    finally:
        if own:
            db.close()

    # Only now: everything in `done` is safely in the store.
    delete_rows(url, secret, done, http=http)

    # And only after that, the welcome mails this Mac claimed (welcome.py):
    # a mail that cannot go must not be able to undo a collection that did.
    welcomed = [e["name"] for e in entries
                if (e.get("welcome") or {}).get("status") == "sent"]
    unwelcomed = []
    if fresh:
        wdb = db if not own else store.open_db()
        try:
            by_id = {e["id"]: e for e in entries}
            for contact in fresh:
                got = welcome_sender(wdb, contact)
                by_id[contact["id"]]["welcome"] = {
                    "status": got["status"], "detail": got.get("detail")}
                if got["status"] == "sent":
                    welcomed.append(contact["display_name"])
                elif got["status"] == "failed":
                    unwelcomed.append({"name": contact["display_name"],
                                       "why": got.get("detail")})
        finally:
            if own:
                wdb.close()
    return {"added": added, "entries": entries, "skipped": skipped,
            "refused": refused, "more": len(rows) >= BATCH,
            "projects": projects,
            "welcomed": welcomed, "unwelcomed": unwelcomed}


# How long a welcome may sit "sending" before the row is collected anyway.
# The function answers in seconds; ten minutes means it died mid-way, and
# the entry itself matters more than learning how its welcome went.
SENDING_GRACE = dt.timedelta(minutes=10)


def _recent(stamp):
    try:
        at = dt.datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return False
    if at.tzinfo is None:
        at = at.replace(tzinfo=dt.timezone.utc)
    return dt.datetime.now(dt.timezone.utc) - at < SENDING_GRACE


def claim_row(url, secret, rid, http=requests):
    """Take this entry's welcome for this Mac, if nobody has.

    The same conditional update the function makes — welcome_status from
    null to 'mac' — so whichever gets there first sends and the other does
    nothing. True: ours. False: the function has it. None: the claim could
    not be asked (no such column yet, Supabase hiccup) — then nothing in
    the cloud can have it either, since the function claims the same way,
    and this Mac sends as it did before the function existed.
    """
    try:
        r = http.patch(f"{url}/rest/v1/{TABLE}",
                       params={"id": f"eq.{rid}", "welcome_status": "is.null"},
                       headers=dict(_headers(secret),
                                    **{"Content-Type": "application/json",
                                       "Prefer": "return=representation"}),
                       json={"welcome_status": "mac"}, timeout=TIMEOUT)
    except Exception:                               # noqa: BLE001
        return None
    if r.status_code != 200:
        return None
    try:
        return bool(r.json())
    except ValueError:
        return None


def welcome_sender(db, contact):
    """Seam for tests; the real one sends through welcome.send_for."""
    try:
        return welcome.send_for(db, contact)
    except Exception as exc:                        # noqa: BLE001
        return {"status": "failed", "detail": str(exc)[:300]}
