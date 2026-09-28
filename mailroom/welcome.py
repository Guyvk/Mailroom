"""A welcome mail to someone who filled in the intake form.

Asked for 2026-09-25: when a person adds themselves on Guy's iPhone, they
get a short mail back — thanks for connecting, a few words of welcome, and
where else to find him (LinkedIn, Instagram, …). The words and the links
are Guy's, set in Settings → Welcome mail and kept in `meta` as
`welcome_mail`; this module is the only thing that sends one.

It is the one mail Mailroom sends without a press, to an address a
stranger typed into a public page. So it is held in by rules that do not
depend on anyone behaving:

  * **Off until switched on.** A template nobody has looked at sends
    nothing.
  * **One recipient, the address the person typed**, taken from the entry
    as intake.pull() collected it. Nothing a caller passes can add
    another, and send_mail.build_welcome() refuses anything but one plain
    address.
  * **Once per address, ever.** Filling the form in twice is one welcome.
  * **At most DAILY_CAP a day.** Anyone holding the form link can make
    this mail an address they type; the cap is how much of Guy's mailbox
    that can ever be worth.
  * **The name is sanitised before it goes in.** A name is a stranger's
    typing, and the body is rendered with [words](url) links — so the
    brackets and angle brackets a name could use to write a link or
    markup into Guy's mail are taken out first.

Every attempt is a row in `welcomes` (sent, failed or skipped, and why)
and a line in the outbox journal, so Settings → Sent shows a welcome that
went like any reply. A failure never breaks a pull: the entry is already
safe in `pending` by the time this runs.
"""

import datetime as dt
import hashlib
import json
import os
import re

import requests

from . import config, send_mail, store

META_KEY = "welcome_mail"
DAILY_CAP = 20
LIMITS = {"subject": 150, "body": 4000, "label": 40, "url": 500}
MAX_LINKS = 10

DEFAULTS = {
    "enabled": False,
    "account": "personal",
    "subject": "Good to meet you",
    "body": ("Hi {first_name},\n\n"
             "Thanks for connecting — it was good to meet you. You're in my "
             "contacts now, so I'll be in touch.\n\n"
             "In the meantime, this is where else you can find me:"),
    "links": [{"label": "LinkedIn", "url": ""},
              {"label": "Instagram", "url": ""}],
}


class WelcomeError(ValueError):
    pass


# --- the settings -----------------------------------------------------------

def load(db):
    """The saved settings, with the defaults filling anything unset."""
    row = db.execute("SELECT value FROM meta WHERE key = ?",
                     (META_KEY,)).fetchone()
    saved = {}
    if row:
        try:
            saved = json.loads(row["value"])
        except ValueError:
            saved = {}
    out = dict(DEFAULTS)
    if isinstance(saved, dict):
        out.update({k: saved[k] for k in DEFAULTS if k in saved})
    return out


def _one_line(text, limit):
    return " ".join(str(text or "").split())[:limit]


def validate(settings, roster=None):
    """A clean copy, or WelcomeError saying what is wrong."""
    if not isinstance(settings, dict):
        raise WelcomeError("the settings are an object")
    roster = roster if roster is not None else config.load_roster()
    keys = {a["key"]: a for a in roster}
    account = str(settings.get("account") or "")
    if account not in keys:
        raise WelcomeError(f"no mailbox called {account!r} in accounts.yaml")

    subject = _one_line(settings.get("subject"), LIMITS["subject"])
    body = str(settings.get("body") or "").replace("\r\n", "\n").strip()
    if len(body) > LIMITS["body"]:
        raise WelcomeError(f"the text is longer than {LIMITS['body']} "
                           "characters")
    links = []
    for item in settings.get("links") or []:
        if not isinstance(item, dict):
            raise WelcomeError("each link is a label and an address")
        label = _one_line(item.get("label"), LIMITS["label"])
        url = str(item.get("url") or "").strip()
        if len(url) > LIMITS["url"]:
            raise WelcomeError(f"the address for {label or 'a link'} is too "
                               "long")
        if url and not re.match(r"^https?://\S+$|^mailto:\S+$", url, re.I):
            raise WelcomeError(f"{label or 'a link'}: an address starts "
                               "with https:// (or mailto:) and has no spaces")
        if label or url:
            links.append({"label": label, "url": url})
    if len(links) > MAX_LINKS:
        raise WelcomeError(f"at most {MAX_LINKS} links")

    enabled = settings.get("enabled") is True
    if enabled and not (subject and body):
        raise WelcomeError("it needs a subject and some text before it can "
                           "be switched on")
    return {"enabled": enabled, "account": account, "subject": subject,
            "body": body, "links": links,
            # Off only when switched off: a template saved before the
            # switch existed gets the link (asked for 2026-09-28).
            "met_link": settings.get("met_link") is not False,
            # Where among the links it goes, 0 = first (dragged into
            # place in Settings, 2026-09-28).
            "met_index": _met_index(settings.get("met_index"), len(links))}


def _met_index(value, count):
    try:
        return max(0, min(count, int(value or 0)))
    except (TypeError, ValueError):
        return 0


def save(db, settings, roster=None, actor="page", push=None):
    """Store the template here, then hand it to Supabase so the function
    sends the same thing. The local save stands even if the push does
    not: `cloud_state()` says which, and the next save tries again."""
    clean = validate(settings, roster)
    with db:
        store.log(db, actor, "welcome:settings", None,
                  {"enabled": clean["enabled"], "account": clean["account"]})
        store.set_meta(db, META_KEY, clean)
    (push or push_template)(db, clean, roster)
    return clean


# --- the message ------------------------------------------------------------

def safe_name(name):
    """A stranger's name, fit to put in Guy's mail: one line, short, and
    with nothing that could make a link or a tag out of it."""
    return _one_line(re.sub(r"[\[\]()<>{}\\`*_|]", " ", str(name or "")), 60)


def first_name(name):
    parts = safe_name(name).split()
    return parts[0] if parts else ""


# "Where we met" (asked for 2026-09-28): the first of the links, a map
# pin of where the form was filled in — only when the entry has a place.
# The cloud gets the template with MET_MARK on that line and puts the pin
# in, or takes the line out, with the row's own position; nothing else
# about the entry reaches the template. The address is intake.maps_link's,
# the same one the contact's notes carry.
MET_MARK = "{where_we_met}"
MET_LABEL = "Where we met"
MAPS_PREFIX = "https://maps.apple.com/?ll="
# What the mail links to: Google Maps at the same point (2026-09-28),
# which opens on any phone. Built from the two numbers only.
GOOGLE_MAPS = "https://www.google.com/maps/search/?api=1&query="


def google_pin(url):
    """The Google Maps address for an intake pin, or None."""
    m = re.match(r"^https://maps\.apple\.com/\?ll=(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)",
                 str(url or ""))
    return f"{GOOGLE_MAPS}{m.group(1)},{m.group(2)}" if m else None


def _link_lines(settings, met_url=None, keep_mark=False):
    lines = [f"[{l['label'] or l['url']}]({l['url']})"
             for l in settings.get("links") or [] if l.get("url")]
    met = None
    if settings.get("met_link", True):
        if keep_mark:
            met = MET_MARK
        elif google_pin(met_url):
            met = f"[{MET_LABEL}]({google_pin(met_url)})"
    if met:
        lines.insert(_met_index(settings.get("met_index"), len(lines)), met)
    return lines


def met_url_of(contact):
    """The map pin the intake form put on the contact, if it has one."""
    for link in (contact or {}).get("links") or []:
        if str(link).startswith(MAPS_PREFIX):
            return str(link)
    return None


def compose(settings, name, met_url=None):
    """(subject, body) with the name filled in and the links under it.

    {first_name} and {name} are the two placeholders. A link with no
    address is left out rather than sent as a label pointing nowhere, and
    Where we met is left out when there is no place to point at.
    """
    first = first_name(name) or "there"
    body = (settings["body"].replace("{first_name}", first)
            .replace("{name}", safe_name(name) or first))
    lines = _link_lines(settings, met_url)
    if lines:
        body += "\n\n" + "\n".join(lines)
    # The subject takes the same two placeholders (2026-09-28: "can start
    # with the first name"). safe_name is one line, so it cannot break
    # the header.
    subject = (settings["subject"].replace("{first_name}", first)
               .replace("{name}", safe_name(name) or first))
    return subject, body


def build(settings, account, to_address, name, met_url=None):
    subject, body = compose(settings, name, met_url)
    return send_mail.build_welcome(
        to_address, subject, body,
        from_name=os.environ.get("MAILROOM_FROM_NAME") or "",
        from_address=account["address"])


# --- the cloud half ---------------------------------------------------------
#
# supabase/functions/welcome sends the welcome the moment an entry lands,
# so it does not wait for this Mac to wake up (2026-09-25). It needs the
# template, which lives here: rendered on this side, plain and HTML, with
# {first_name} left in, and pushed on every save. It knows nothing else
# about Mailroom.

CLOUD_META = "welcome_cloud"


def rendered(settings):
    """(plain, html or None) of the template, placeholders kept. The same
    rendering a sent welcome gets, so the cloud cannot drift from here."""
    body = settings["body"]
    lines = _link_lines(settings, keep_mark=True)
    if lines:
        body += "\n\n" + "\n".join(lines)
    html = (send_mail.render_html(body)
            if send_mail.LINK_RE.search(body) else None)
    return send_mail.render_plain(body), html


def _cloud():
    from . import intake                            # noqa: PLC0415
    return intake.settings()


def _cloud_headers(secret):
    return {"apikey": secret, "Content-Type": "application/json"}


def push_template(db, settings, roster=None, http=requests):
    """Upsert the one template row in Supabase. Records the outcome in
    `meta` as welcome_cloud; never raises — a push that fails leaves the
    Mac sending on collection, which is what it did before."""
    state = {"at": _now().isoformat(timespec="seconds")}
    try:
        url, secret = _cloud()
        if not secret:
            raise WelcomeError("MAILROOM_SUPABASE_SECRET_KEY is not in .env")
        config.load_dotenv()
        roster = roster if roster is not None else config.load_roster()
        account = next(a for a in roster if a["key"] == settings["account"])
        plain, html = rendered(settings)
        row = {"id": 1, "enabled": bool(settings["enabled"]),
               "from_name": os.environ.get("MAILROOM_FROM_NAME") or None,
               "from_address": account["address"],
               "subject": settings["subject"] or "Hello",
               "body_plain": plain, "body_html": html,
               "updated_at": state["at"]}
        r = http.post(f"{url}/rest/v1/welcome_template",
                      headers=dict(_cloud_headers(secret),
                                   Prefer="resolution=merge-duplicates,"
                                          "return=minimal"),
                      data=json.dumps(row), timeout=20)
        if r.status_code not in (200, 201, 204):
            raise WelcomeError(f"HTTP {r.status_code} {r.text[:200]}")
        state.update(ok=True, enabled=row["enabled"],
                     from_address=account["address"])
    except Exception as exc:                        # noqa: BLE001
        state.update(ok=False, error=str(exc)[:300])
    with db:
        store.set_meta(db, CLOUD_META, state)
    return state


def cloud_state(db):
    row = db.execute("SELECT value FROM meta WHERE key = ?",
                     (CLOUD_META,)).fetchone()
    try:
        return json.loads(row["value"]) if row else None
    except ValueError:
        return None


def address_hash(address):
    return hashlib.sha256(address.strip().lower().encode()).hexdigest()


def push_log(address, status, http=requests):
    """Tell the cloud this Mac welcomed an address, so the function's
    once-per-address rule and daily cap count it too. Best-effort."""
    try:
        url, secret = _cloud()
        if not secret:
            return
        http.post(f"{url}/rest/v1/welcome_log",
                  headers=dict(_cloud_headers(secret), Prefer="return=minimal"),
                  data=json.dumps({"address_hash": address_hash(address),
                                   "status": status, "source": "mac"}),
                  timeout=20)
    except Exception:                               # noqa: BLE001
        pass


# What the function writes on the row, and what the Mac does about it.
CLOUD_FINAL = ("sent", "failed", "skipped", "off")


def record_cloud(db, contact, status, detail, account=None):
    """Put the cloud's outcome for this entry on the Mac's record, once.

    The row in Supabase is deleted on collection, so this is the only
    place it survives: the `welcomes` table and the outbox journal, the
    same two places a welcome sent from here goes."""
    cid = contact.get("id")
    if db.execute("SELECT 1 FROM welcomes WHERE contact_id = ?",
                  (cid,)).fetchone():
        return {"status": status, "detail": detail}
    if status == "off":
        return {"status": "off"}
    address = str(contact.get("email") or "").strip().lower()
    settings = load(db)
    account = account or settings["account"]
    at = record(db, address, cid, account, status,
                (detail or "") + (" (from Supabase)" if detail else
                                  "from Supabase"))
    if status in ("sent", "failed"):
        _journal({"id": f"welcome-{cid}", "status": status, "kind": "welcome",
                  "to": [address], "cc": [], "subject": settings["subject"],
                  "account": account, "at": at, "filed": True,
                  "error": detail if status == "failed" else None})
    return {"status": status, "detail": detail}


# --- the rules and the record ----------------------------------------------

def _now():
    return dt.datetime.now(dt.timezone.utc)


def already_welcomed(db, address):
    return db.execute(
        "SELECT 1 FROM welcomes WHERE address = ? AND status = 'sent'",
        (address.lower(),)).fetchone() is not None


def sent_today(db, now=None):
    since = ((now or _now()) - dt.timedelta(days=1)).isoformat()
    return db.execute(
        "SELECT COUNT(*) FROM welcomes WHERE status = 'sent' AND at >= ?",
        (since,)).fetchone()[0]


def record(db, address, contact_id, account, status, detail=None, now=None):
    at = (now or _now()).isoformat(timespec="seconds")
    with db:
        db.execute("INSERT INTO welcomes (address, contact_id, account, "
                   "status, detail, at) VALUES (?, ?, ?, ?, ?, ?)",
                   (address.lower(), contact_id, account, status, detail, at))
    return at


def recent(db, limit=30):
    return [dict(r) for r in db.execute(
        "SELECT address, contact_id, account, status, detail, at "
        "FROM welcomes ORDER BY id DESC LIMIT ?", (limit,))]


def _journal(entry):
    """A line in the outbox journal, so Settings → Sent lists it beside
    the replies. Best-effort: the `welcomes` row is the record here."""
    try:
        import serve                                # noqa: PLC0415
        serve.journal(entry)
    except Exception:                               # noqa: BLE001
        pass


# --- sending ----------------------------------------------------------------

def send_for(db, contact, dispatch=None, roster=None, now=None):
    """Welcome one freshly collected entry, if the rules allow.

    Returns {"status": "sent"|"failed"|"skipped"|"off", "detail": ...}.
    Never raises: a welcome that does not go must not undo a collection
    that did.
    """
    settings = load(db)
    if not settings.get("enabled"):
        return {"status": "off"}
    address = str(contact.get("email") or "").strip().lower()
    if not address:
        return {"status": "skipped", "detail": "no email address"}
    cid = contact.get("id")
    if already_welcomed(db, address):
        return {"status": "skipped", "detail": "welcomed before"}
    if sent_today(db, now) >= DAILY_CAP:
        record(db, address, cid, settings["account"], "skipped",
               f"daily limit of {DAILY_CAP} reached", now)
        return {"status": "skipped",
                "detail": f"daily limit of {DAILY_CAP} reached"}

    try:
        config.load_dotenv()
        roster = roster if roster is not None else config.load_roster()
        account = next(a for a in roster if a["key"] == settings["account"])
        message = build(settings, account, address, contact.get("display_name"),
                        met_url_of(contact))
        _sent_id, filed, _to, filing_error = (dispatch or send_mail.dispatch)(
            account, message, os.environ)
    except StopIteration:
        detail = f"no mailbox called {settings['account']!r}"
    except Exception as exc:                        # noqa: BLE001
        detail = str(exc)[:300]
    else:
        at = record(db, address, cid, account["key"], "sent", None, now)
        push_log(address, "sent")
        _journal({"id": f"welcome-{cid}", "status": "sent", "kind": "welcome",
                  "to": [address], "cc": [], "subject": message["Subject"],
                  "account": account["key"], "from": account["address"],
                  "at": at, "filed": filed, "filing_error": filing_error})
        return {"status": "sent"}

    at = record(db, address, cid, settings["account"], "failed", detail, now)
    _journal({"id": f"welcome-{cid}", "status": "failed", "kind": "welcome",
              "to": [address], "cc": [], "subject": settings["subject"],
              "account": settings["account"], "at": at, "error": detail})
    return {"status": "failed", "detail": detail}


def send_test(db, settings, dispatch=None, roster=None):
    """The template as it stands, to the sending mailbox's own address.

    The only other recipient this module can reach, and fixed: it is the
    account's own address, never one a caller gives. Not recorded in
    `welcomes`, because it is not a welcome.
    """
    clean = validate(dict(settings, enabled=False), roster)
    config.load_dotenv()
    roster = roster if roster is not None else config.load_roster()
    account = next(a for a in roster if a["key"] == clean["account"])
    # A pin in the test, so the Where we met line can be seen; Dam
    # Square, since the test has no place of its own.
    message = build(clean, account, account["address"],
                    os.environ.get("MAILROOM_FROM_NAME") or "Test",
                    MAPS_PREFIX + "52.37310,4.89319&q=Where%20we%20met")
    (dispatch or send_mail.dispatch)(account, message, os.environ)
    return account["address"]
