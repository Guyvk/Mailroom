"""Collect what people typed into the intake form, into `pending`.

The form (intake/index.html) runs on a phone, on any network, and cannot
reach this machine: serve.py binds 127.0.0.1 and must go on doing so. So it
writes one row into a Supabase table instead, and this module is the other
half — run from refresh.py and pull_intake.py, never from the page.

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
import unicodedata

import requests

from . import envfile, store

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
          "job_title": 120, "note": 1000}
EMAIL_SHAPE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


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


def contact_id(row):
    """Stable across pulls, so a row collected twice is proposed once."""
    rid = re.sub(r"[^0-9a-f]", "", str(row.get("id", "")).lower())[:12]
    if not rid:
        raise IntakeError("row has no id")
    return f"intake-{_slug(row.get('name'))[:40]}-{rid}"


def to_contact(row):
    """A form row as the page's hand-added contact, or None if unusable.

    Shaped like blankContact() in build_app.py so the page draws it as one
    of its own additions (`_added`), and apply_edits.py accepts it: an id,
    and a name or an address.
    """
    f = {k: _clean(row.get(k), n) for k, n in LIMITS.items()}
    if f["note"]:
        # Notes keep their line breaks; everything else is one line.
        f["note"] = str(row.get("note") or "").strip()[:LIMITS["note"]]
    email = f["email"].lower()
    if email and not EMAIL_SHAPE.match(email):
        email = ""
    if not f["name"] or not (email or f["phone"]):
        return None

    when = str(row.get("created_at") or "")[:10] or dt.date.today().isoformat()
    note = f"Added themselves through the intake form on {when}."
    if f["note"]:
        note += "\n\n" + f["note"]
    return {
        "id": contact_id(row), "_added": True,
        "display_name": f["name"], "job_title": f["job_title"],
        "email": email, "alternate_emails": [], "email_tags": {},
        "company": f["company"], "kind": "person", "discipline": "",
        "stage": "", "follow_up": "", "notes": note,
        "phone": [f["phone"]] if f["phone"] else [], "links": [],
        "confirmed": False, "confirmed_at": None, "match_confidence": None,
        "match_evidence": ["added through the intake form"],
        "candidates": [], "first_seen": None, "last_seen": None,
        "message_count": 0, "same_company_others": [], "source_rows": [],
        "meetings": None,
        "source": {"import": "intake-form", "rows": []},
    }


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
    """
    url, secret = settings()
    if not secret:
        raise IntakeError("MAILROOM_SUPABASE_SECRET_KEY is not in .env")
    rows = fetch_rows(url, secret, http=http)

    own = db is None
    db = db or store.open_db()
    added, skipped, refused, done = [], [], [], []
    try:
        for row in rows:
            rid = row.get("id")
            if not rid:
                continue
            contact = to_contact(row)
            if contact is None:
                # Junk that got past the table's checks: nothing to propose,
                # and leaving it would re-refuse it on every pull.
                refused.append(str(rid))
                store.log(db, "intake", "intake:refused", str(rid),
                          {"name": _clean(row.get("name"), 60)})
                db.commit()
                done.append(rid)
                continue
            have = _already_have(db, contact["id"])
            if have:
                skipped.append((contact["id"], have))
            else:
                store.save_pending(db, "added", contact["id"], contact,
                                   actor="intake")
                added.append(contact["display_name"])
            done.append(rid)
    finally:
        if own:
            db.close()

    # Only now: everything in `done` is safely in the store.
    delete_rows(url, secret, done, http=http)
    return {"added": added, "skipped": skipped, "refused": refused,
            "more": len(rows) >= BATCH}
