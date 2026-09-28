#!/usr/bin/env python3
"""The welcome mail: what someone who fills in the form gets back.

    ./venv/bin/python test_welcome.py

It is the one mail Mailroom sends without a press, to an address a
stranger typed into a public page, so the tests are mostly about what it
refuses to do:

  * off until switched on — a template nobody has looked at sends nothing;
  * exactly one recipient, the address from the entry, and nothing a
    caller can add;
  * once per address, ever, and at most DAILY_CAP a day;
  * a stranger's name cannot write a link or markup into Guy's mail;
  * the template's links go through the same allowlist as a reply's;
  * a welcome that fails never breaks the pull that collected the entry.

Scratch store, a fake transport, the journal stubbed; nothing is sent.
"""

import datetime as dt
import os
import re
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="mailroom-welcome-")
os.environ["MAILROOM_DB"] = os.path.join(TMP, "scratch.db")
os.environ["MAILROOM_CONTACTS"] = os.path.join(TMP, "scratch-contacts.json")

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
from mailroom import intake, send_mail, store, welcome      # noqa: E402

failures = []


def check(cond, label):
    print(("  ok   " if cond else "  FAIL ") + label)
    if not cond:
        failures.append(label)


# Nothing here may write the real outbox journal, or reach Supabase.
JOURNAL = []
welcome._journal = JOURNAL.append
PUSHED, LOGGED = [], []
real_push_template = welcome.push_template
welcome.push_template = lambda db, s, roster=None: PUSHED.append(s)
welcome.push_log = lambda address, status: LOGGED.append((address, status))
intake.settings = lambda: ("https://example.supabase.co", "sb_secret_test")

ROSTER = [{"key": "personal", "address": "guyvankool@gmail.com",
           "route": "gmail"},
          {"key": "business", "address": "info@guyvankoolwijk.nl",
           "route": "imap"}]


class Transport:
    def __init__(self, fail=None):
        self.sent, self.fail = [], fail

    def __call__(self, account, message, env):
        if self.fail:
            raise send_mail.SendError(self.fail)
        self.sent.append((account["key"], message))
        return "id-1", True, "SENT", None


def contact(email, name="Ana Sousa", cid=None):
    return {"id": cid or f"intake-{email}", "display_name": name,
            "email": email}


def parts(message):
    plain = message.get_body(("plain",)).get_content()
    html = message.get_body(("html",))
    return plain, (html.get_content() if html else "")


db = store.open_db()
SETTINGS = {"enabled": True, "account": "personal",
            "subject": "Good to meet you",
            "body": "Hi {first_name},\n\nThanks for connecting.",
            "links": [{"label": "LinkedIn",
                       "url": "https://www.linkedin.com/in/guyvk"},
                      {"label": "Instagram", "url": ""}]}

# --- off until switched on ------------------------------------------------
print("off until switched on")
t = Transport()
check(welcome.load(db)["enabled"] is False, "a store with no template is off")
check(welcome.send_for(db, contact("ana@x.pt"), dispatch=t, roster=ROSTER)
      == {"status": "off"} and not t.sent, "and off sends nothing")

# --- the settings ----------------------------------------------------------
print("what Settings may save")


def refused(settings, label):
    try:
        welcome.validate(settings, ROSTER)
        check(False, label)
    except welcome.WelcomeError:
        check(True, label)


refused(dict(SETTINGS, account="nobody"), "an unknown mailbox is refused")
refused(dict(SETTINGS, links=[{"label": "x", "url": "javascript:alert(1)"}]),
        "a javascript: link is refused")
refused(dict(SETTINGS, links=[{"label": "x", "url": "https://a b.com"}]),
        "an address with a space is refused")
refused(dict(SETTINGS, subject=""), "switching on without a subject is refused")
refused(dict(SETTINGS, body="x" * 5000), "an overlong text is refused")
clean = welcome.save(db, SETTINGS, ROSTER)
check(clean["links"][1] == {"label": "Instagram", "url": ""},
      "a link with no address yet is kept in the template")
check(welcome.load(db)["enabled"] is True, "saved, it is on")
check(PUSHED and PUSHED[-1]["enabled"] is True,
      "and every save is handed to Supabase for the function")

# --- what goes to the cloud ------------------------------------------------
print("what the cloud is given")
plain, html = welcome.rendered(welcome.validate(SETTINGS, ROSTER))
check(plain.startswith("Hi {first_name},")
      and "LinkedIn <https://www.linkedin.com/in/guyvk>" in plain,
      "the template is rendered here, the name left for the function")
check('<a href="https://www.linkedin.com/in/guyvk">LinkedIn</a>' in html,
      "HTML too, through the same renderer a reply uses")


class Post:
    def __init__(self, status=201):
        self.calls, self.status = [], status

    def post(self, url, headers=None, data=None, timeout=None):
        self.calls.append((url, headers, data))
        return type("R", (), {"status_code": self.status, "text": ""})()


fake = Post()
state = real_push_template(db, welcome.validate(SETTINGS, ROSTER), ROSTER,
                           http=fake)
url, headers, data = fake.calls[0]
import json as _json                                          # noqa: E402
row = _json.loads(data)
check(url.endswith("/rest/v1/welcome_template") and row["id"] == 1
      and row["from_address"] == "guyvankool@gmail.com" and row["enabled"],
      "one template row, from the chosen mailbox")
check(set(row) == {"id", "enabled", "from_name", "from_address", "subject",
                   "body_plain", "body_html", "updated_at"},
      "and nothing else from Mailroom — no contacts, no mail")
check(state["ok"] and welcome.cloud_state(db)["ok"],
      "the push is remembered as in step")
state = real_push_template(db, welcome.validate(SETTINGS, ROSTER), ROSTER,
                           http=Post(500))
check(not state["ok"] and not welcome.cloud_state(db)["ok"]
      and welcome.load(db)["enabled"],
      "a push that fails says so, and the local save still stands")

# --- sending ---------------------------------------------------------------
print("what it sends, and to whom")
t = Transport()
got = welcome.send_for(db, contact("Ana@X.pt"), dispatch=t, roster=ROSTER)
check(got == {"status": "sent"} and len(t.sent) == 1, "one entry, one mail")
acct, msg = t.sent[0]
check(acct == "personal", "from the mailbox the template names")
check(msg["To"] == "ana@x.pt" and msg["Cc"] is None and msg["Bcc"] is None,
      "to exactly the address typed, lowercased, and nobody else")
plain, html = parts(msg)
check(plain.startswith("Hi Ana,"), "the first name is filled in")
check("LinkedIn <https://www.linkedin.com/in/guyvk>" in plain
      and "Instagram" not in plain,
      "a link with an address is listed; one without is left out")
check('<a href="https://www.linkedin.com/in/guyvk">LinkedIn</a>' in html,
      "and the HTML part links it")
check(LOGGED == [("ana@x.pt", "sent")],
      "the cloud's count is told about a welcome sent from here")
check(JOURNAL and JOURNAL[-1]["status"] == "sent"
      and JOURNAL[-1]["to"] == ["ana@x.pt"],
      "the outbox journal records it, without the words")

again = welcome.send_for(db, contact("ana@x.pt", cid="other"), dispatch=t,
                         roster=ROSTER)
check(again["status"] == "skipped" and len(t.sent) == 1,
      "the same address is never welcomed twice")

# A stranger's name cannot write a link or markup into Guy's mail.
t = Transport()
welcome.send_for(db, contact("mallory@x.nl",
                             name="[Click](https://evil.example)<b>x</b>"),
                 dispatch=t, roster=ROSTER)
plain, html = parts(t.sent[0][1])
check("evil.example" not in re.sub(r"\s", "", "".join(
      re.findall(r'href="([^"]*)"', html))) and "<b>" not in html,
      "a name shaped like a link or a tag becomes neither")
check(welcome.first_name("[Click](x)") == "Click",
      "brackets are taken out of the name, the words stay")

# --- the daily cap -----------------------------------------------------------
print("the daily cap")
t = Transport()
now = dt.datetime.now(dt.timezone.utc)
for n in range(welcome.DAILY_CAP):
    welcome.record(db, f"filler{n}@x.nl", None, "personal", "sent", None, now)
got = welcome.send_for(db, contact("late@x.nl"), dispatch=t, roster=ROSTER,
                       now=now)
check(got["status"] == "skipped" and "daily limit" in got["detail"]
      and not t.sent, f"the {welcome.DAILY_CAP + 1}st in a day is not sent")
check(welcome.recent(db)[0]["status"] == "skipped",
      "and the skip is on the record, with its reason")
later = now + dt.timedelta(days=1, minutes=1)
got = welcome.send_for(db, contact("late@x.nl"), dispatch=t, roster=ROSTER,
                       now=later)
check(got["status"] == "sent", "a day later it goes")

# --- failure -----------------------------------------------------------------
print("when it cannot send")
got = welcome.send_for(db, contact("fail@x.nl"),
                       dispatch=Transport(fail="no write token"),
                       roster=ROSTER, now=later + dt.timedelta(days=2))
check(got["status"] == "failed" and "no write token" in got["detail"],
      "a failure is reported with its reason")
check(not welcome.already_welcomed(db, "fail@x.nl"),
      "and does not count as welcomed")

# --- one recipient, whatever is passed -------------------------------------
print("build_welcome takes one address")
for bad in ["a@b.nl, c@d.nl", "a@b.nl\nBcc: c@d.nl", "Name <a@b.nl>", ""]:
    try:
        send_mail.build_welcome(bad, "s", "b", "Guy", "guy@x.nl")
        check(False, f"refuses {bad!r}")
    except send_mail.SendError:
        check(True, f"refuses {bad!r}")

# --- the test send ----------------------------------------------------------
print("Send me a test")
before = len(welcome.recent(db, 500))
t = Transport()
to = welcome.send_test(db, dict(SETTINGS, account="business"), dispatch=t,
                       roster=ROSTER)
check(to == "info@guyvankoolwijk.nl" and t.sent[0][1]["To"] == to,
      "goes to the sending mailbox's own address and nowhere else")
check(len(welcome.recent(db, 500)) == before,
      "and is not recorded as a welcome")

# --- apply never learns about it -------------------------------------------
n = db.execute("SELECT COUNT(*) FROM welcomes").fetchone()[0]
store.clear_pending(db)
check(db.execute("SELECT COUNT(*) FROM welcomes").fetchone()[0] == n,
      "clear_pending() leaves the welcome record alone")

# --- inside a pull -----------------------------------------------------------
print("inside a pull")


class Reply:
    def __init__(self, status, payload=None):
        self.status_code, self._p, self.text = status, payload, ""

    def json(self):
        return self._p


class FakeSupabase:
    def __init__(self, rows):
        self.rows, self.calls = list(rows), []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append("GET")
        return Reply(200, list(self.rows))

    def delete(self, url, params=None, headers=None, timeout=None):
        self.calls.append("DELETE")
        gone = set(re.findall(r'"([^"]+)"', params["id"]))
        self.rows = [r for r in self.rows if r["id"] not in gone]
        return Reply(204)

    claim = True            # what a PATCH claim finds: ours, or taken

    def patch(self, url, params=None, headers=None, json=None, timeout=None):
        self.calls.append("PATCH")
        return Reply(200, [{"id": params["id"][3:]}] if self.claim else [])


intake.settings = lambda: ("https://example.supabase.co", "sb_secret_test")
order = []
fake = FakeSupabase([{"id": "0f8e1d2c-0000-4000-8000-0000000000a1",
                      "created_at": "2026-09-25T10:00:00+00:00",
                      "name": "Bea Pull", "email": "bea@pull.nl"}])
real_delete = fake.delete


def delete(*a, **k):
    order.append("delete")
    return real_delete(*a, **k)


fake.delete = delete
intake.welcome_sender = lambda db, c: (order.append("welcome")
                                       or {"status": "sent"})
res = intake.pull(db, http=fake)
check(order == ["delete", "welcome"],
      "the welcome goes only after the entry is stored and cleared")
check(res["entries"][0]["welcome"]["status"] == "sent"
      and res["welcomed"] == ["Bea Pull"],
      "and the page is told, entry by entry")

fake = FakeSupabase([{"id": "0f8e1d2c-0000-4000-8000-0000000000a2",
                      "created_at": "2026-09-25T10:00:00+00:00",
                      "name": "Cas Fail", "email": "cas@fail.nl"}])
intake.welcome_sender = lambda db, c: {"status": "failed", "detail": "down"}
res = intake.pull(db, http=fake)
check(res["added"] == ["Cas Fail"] and fake.rows == []
      and res["unwelcomed"][0]["why"] == "down",
      "a welcome that fails leaves the collection whole, and says so")

import base64 as _b64                                        # noqa: E402
intake.VOICE_DIR = os.path.join(tempfile.mkdtemp(), "voice")
sent = []
intake.welcome_sender = lambda db, c: (sent.append(c.get("email"))
                                       or {"status": "sent"})
real_hear = intake.hear
intake.hear = lambda row, transcriber=None: real_hear(
    row, transcriber=lambda d, m: "I'm Dee Voice, my email is dee@heard.nl")
real_fill = intake.voice_fill
intake.voice_fill = lambda c, t, call=None, today=None: real_fill(
    c, t, call=lambda p: {}, today=today)
fake = FakeSupabase([{"id": "0f8e1d2c-0000-4000-8000-0000000000a3",
                      "created_at": "2026-09-28T10:00:00+00:00",
                      "audio": _b64.b64encode(b"x" * 3000).decode(),
                      "audio_type": "audio/mp4"}])
res = intake.pull(db, http=fake)
check(res["added"] and sent == [] and "PATCH" not in fake.calls
      and res["entries"][0]["welcome"]["detail"] == "the address was spoken, not typed",
      "an address only heard in a recording is never mailed — only a typed "
      "one is (a misheard space@gmail.com was, once)")
intake.hear, intake.voice_fill = real_hear, real_fill

# --- the cloud's outcomes arrive with the row ----------------------------
print("what the function did, collected")


def entry(n, **f):
    base = {"id": f"0f8e1d2c-0000-4000-8000-0000000001{n:02d}",
            "created_at": "2026-09-25T10:00:00+00:00",
            "name": f"Person {n}", "email": f"p{n}@cloud.nl"}
    base.update(f)
    return base


sent_here = []
intake.welcome_sender = lambda db, c: (sent_here.append(c["email"])
                                       or {"status": "sent"})
fake = FakeSupabase([entry(1, welcome_status="sent")])
res = intake.pull(db, http=fake)
check(res["entries"][0]["welcome"]["status"] == "sent" and not sent_here
      and "PATCH" not in fake.calls,
      "sent by the function: recorded here, not sent again")
check(db.execute("SELECT status FROM welcomes WHERE address = 'p1@cloud.nl'")
      .fetchone()[0] == "sent", "and on the Mac's own record")
check(fake.rows == [], "the row is cleared as usual")

now = dt.datetime.now(dt.timezone.utc).isoformat()
fake = FakeSupabase([entry(2, welcome_status="sending", welcome_at=now)])
res = intake.pull(db, http=fake)
check(res["added"] == ["Person 2"] and len(fake.rows) == 1 and not sent_here,
      "in flight: the contact is proposed, the row kept for its outcome")
fake.rows[0].update(welcome_status="failed", welcome_detail="token expired")
res = intake.pull(db, http=fake)
check(fake.rows == [] and db.execute(
      "SELECT status FROM welcomes WHERE address = 'p2@cloud.nl'"
      ).fetchone()[0] == "failed",
      "the next pull records how it went, and clears the row")

fake = FakeSupabase([entry(3)])
fake.claim = False
res = intake.pull(db, http=fake)
check(not sent_here and len(fake.rows) == 1
      and res["entries"][0]["welcome"]["status"] == "sending",
      "unclaimed but taken by the function mid-pull: this Mac stays out")

fake = FakeSupabase([entry(4)])
res = intake.pull(db, http=fake)
check(sent_here == ["p4@cloud.nl"] and fake.calls.index("PATCH")
      < fake.calls.index("DELETE"),
      "nobody took it: this Mac claims it first, then sends")

print("where we met")
PIN = "https://maps.apple.com/?ll=38.00313,-8.55946&q=Where%20we%20met"
v = welcome.validate(SETTINGS, ROSTER)
check(v["met_link"] is True, "Where we met is on unless switched off")
_s, b = welcome.compose(v, "Mel", PIN)
lines = b.splitlines()
first_link = next(l for l in lines if l.startswith("["))
check(first_link == "[Where we met](https://www.google.com/maps/search/?api=1&query=38.00313,-8.55946)",
      "and it is the first of the links, to Google Maps at the same point")
_s, b = welcome.compose(v, "Mel", None)
check("Where we met" not in b, "no place, no line — a label never points nowhere")
_s, b = welcome.compose(v, "Mel", "https://evil.example/?ll=1,2")
check("Where we met" not in b, "only a maps.apple.com pin is ever linked")
off = welcome.validate(dict(SETTINGS, met_link=False), ROSTER)
_s, b = welcome.compose(off, "Mel", PIN)
check("Where we met" not in b and off["met_link"] is False, "switched off, it stays off")
pl, ht = welcome.rendered(v)
check(welcome.MET_MARK in pl and (ht is None or welcome.MET_MARK in ht),
      "the cloud gets the marker on its own line, to fill or drop")
pl, ht = welcome.rendered(off)
check(welcome.MET_MARK not in pl, "and no marker when it is switched off")
check(welcome.met_url_of({"links": ["https://x.nl", PIN]}) == PIN
      and welcome.met_url_of({"links": []}) is None,
      "the pin is found on the contact the intake form made")
fn = open(os.path.join(ROOT, "supabase", "functions", "welcome", "index.ts")).read()
check(f'MET_MARK = "{welcome.MET_MARK}"' in fn
      and "latitude, longitude" in fn
      and "https://www.google.com/maps/search/?api=1&query=" in fn
      and welcome.GOOGLE_MAPS == "https://www.google.com/maps/search/?api=1&query=",
      "the function knows the same marker, reads the row's position and "
      "builds the same address as intake.maps_link")

mid = welcome.validate(dict(SETTINGS, met_index=1), ROSTER)
_s, b = welcome.compose(mid, "Mel", PIN)
order = [l.split("]")[0][1:] for l in b.splitlines() if l.startswith("[")]
check(order[1] == "Where we met" and len(order) == sum(1 for l in mid["links"] if l["url"]) + 1,
      "dragged to second, Where we met goes out second")
check(welcome.validate(dict(SETTINGS, met_index=99), ROSTER)["met_index"]
      == len(welcome.validate(SETTINGS, ROSTER)["links"])
      and welcome.validate(dict(SETTINGS, met_index="x"), ROSTER)["met_index"] == 0,
      "a place past the end is the end; nonsense is first")
pl, _ht = welcome.rendered(mid)
check(pl.splitlines().index("{where_we_met}") > 0,
      "and the cloud's marker sits in the same place")

if failures:
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1)
print("\nwelcome: all checks passed")
