#!/usr/bin/env python3
"""The intake form: what a stranger types reaches Mailroom as a proposal.

    ./venv/bin/python test_intake.py

What is checked is what the feature promises:

  * an entry becomes a hand-added contact in `pending`, kind `added`, so it
    waits on Apply — never a contact on its own;
  * rows are deleted in Supabase only after they are in the store, and a
    failure in between proposes nobody twice;
  * an entry with no name, or no way to reach them, is discarded, not kept;
  * a failed read deletes nothing and saves nothing;
  * the only thing sent back to Supabase is the ids being cleared;
  * a position from the phone becomes a line in the notes and a Maps pin;
  * the form, the SQL and this module agree on the fields, and the page
    carries the publishable key and never a secret one.

Scratch database and scratch contacts file; a fake Supabase; no network.
"""

import json
import os
import re
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="mailroom-intake-")
# Both, before anything imports the store: a test that sets only one of
# them writes into real contacts.
os.environ["MAILROOM_DB"] = os.path.join(TMP, "scratch.db")
os.environ["MAILROOM_CONTACTS"] = os.path.join(TMP, "scratch-contacts.json")

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
from mailroom import intake, store                           # noqa: E402

failures = []


def check(cond, label):
    print(("ok   " if cond else "FAIL ") + label)
    if not cond:
        failures.append(label)


class Reply:
    def __init__(self, status, body=None):
        self.status_code = status
        self._body = body
        self.text = json.dumps(body) if body is not None else ""

    def json(self):
        return self._body


class FakeSupabase:
    """The table, and a record of every request made to it."""

    def __init__(self, rows):
        self.rows = list(rows)
        self.calls = []
        self.fail_get = False
        self.fail_delete = False

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append(("GET", url, params, headers))
        if self.fail_get:
            return Reply(500, {"message": "down"})
        return Reply(200, list(self.rows))

    def delete(self, url, params=None, headers=None, timeout=None):
        self.calls.append(("DELETE", url, params, headers))
        if self.fail_delete:
            return Reply(503, {"message": "down"})
        ids = re.findall(r'"([^"]+)"', params["id"])
        self.rows = [r for r in self.rows if r["id"] not in ids]
        return Reply(204)


def row(rid, **f):
    base = {"id": rid, "created_at": "2026-09-23T15:00:00+00:00",
            "name": None, "email": None, "phone": None, "company": None,
            "job_title": None, "note": None}
    base.update(f)
    return base


intake.settings = lambda: ("https://example.supabase.co", "sb_secret_test")
# No test asks Apple where anything is.
intake.place_name = lambda lat, lon: "Stub Street 1, Amsterdam"

A = "0f8e1d2c-0000-4000-8000-00000000000a"
B = "0f8e1d2c-0000-4000-8000-00000000000b"
C = "0f8e1d2c-0000-4000-8000-00000000000c"
D = "0f8e1d2c-0000-4000-8000-00000000000d"

# --- the shape ------------------------------------------------------------
c = intake.to_contact(row(A, name="  Ana  Sousa ", email="Ana@Example.PT",
                          phone="+351 912 000 000", company="Luz",
                          note="Met at ADE.\nTalk about the tour."))
check(c["display_name"] == "Ana Sousa", "whitespace in a name is tidied")
check(c["email"] == "ana@example.pt", "an address is lowercased")
check(c["phone"] == ["+351912000000"], "a phone is a list, like the CRM's, and dialable")
check(c["_added"] is True and c["confirmed"] is False,
      "it is drawn as a hand addition and is not confirmed")
check(c["id"].startswith("intake-ana-sousa-"), "the id says where it came from")
check("Met at ADE.\nTalk about the tour." in c["notes"],
      "the note keeps its line breaks")
check(c["source"]["import"] == "intake-form", "the source says intake form")
check(intake.contact_id(row(A, name="x")) == intake.contact_id(row(A, name="x")),
      "the same row always gets the same id")

check(intake.to_contact(row(B, email="a@b.co")) is None, "no name is refused")
check(intake.to_contact(row(B, name="Bo")) is None,
      "a name with no way to reach them is refused")
check(intake.to_contact(row(B, name="Bo", email="not an address")) is None,
      "a malformed address does not count as a way to reach them")
check(intake.to_contact(row(B, name="Bo", phone="0612345678")) is not None,
      "a phone number alone is enough")
long = intake.to_contact(row(B, name="N" * 500, email="n@n.nl"))
check(len(long["display_name"]) == 120, "a long field is cut to the limit")

# --- a pull ---------------------------------------------------------------
db = store.open_db()
fake = FakeSupabase([row(A, name="Ana Sousa", email="ana@example.pt"),
                     row(B, name="", email="junk@x.co"),
                     row(C, name="Cor", phone="0612345678")])
result = intake.pull(db, http=fake)
pend = store.load_pending(db)
names = sorted(a["display_name"] for a in pend["added"])
check(names == ["Ana Sousa", "Cor"], "both usable entries are proposed")
check(result["refused"] == [B], "the unusable one is reported as refused")
check(not store.all_contacts(db), "nothing became a contact without Apply")
check(fake.rows == [], "all three are cleared from the form table")
methods = [m for m, *_ in fake.calls]
check(methods == ["GET", "DELETE"], "one read, then one delete")
check(all(h.get("apikey") == "sb_secret_test" for *_, h in fake.calls),
      "the secret key goes in the apikey header")
hist = db.execute("SELECT actor, action FROM history "
                  "WHERE actor = 'intake'").fetchall()
check(any(h["action"] == "pending:added" for h in hist),
      "each proposal is logged to history as the intake's")

# --- a failed delete proposes nobody twice ---------------------------------
fake = FakeSupabase([row(D, name="Dee", email="dee@d.nl")])
fake.fail_delete = True
try:
    intake.pull(db, http=fake)
    check(False, "a failed delete is an error")
except intake.IntakeError:
    check(True, "a failed delete is an error")
check(any(a["display_name"] == "Dee" for a in store.load_pending(db)["added"]),
      "but the entry is already safe in pending")
check(len(fake.rows) == 1, "and still in the form table")
fake.fail_delete = False
again = intake.pull(db, http=fake)
dees = [a for a in store.load_pending(db)["added"] if a["display_name"] == "Dee"]
check(len(dees) == 1 and not again["added"],
      "the next pull does not propose them twice")
check(again["skipped"] and again["skipped"][0][1] == "waiting on Apply",
      "it says they are already waiting")
check(fake.rows == [], "and clears the table")

# --- someone already applied -----------------------------------------------
applied = intake.to_contact(row(A, name="Ana Sousa", email="ana@example.pt"))
store.put_contact(db, {k: v for k, v in applied.items()
                       if not k.startswith("_")})
db.commit()
fake = FakeSupabase([row(A, name="Ana Sousa", email="ana@example.pt")])
res = intake.pull(db, http=fake)
check(res["skipped"] and res["skipped"][0][1] == "in the CRM",
      "an entry already applied is not proposed again, which would jam Apply")

# --- a failed read changes nothing -----------------------------------------
before = json.dumps(store.load_pending(db)["added"], sort_keys=True)
fake = FakeSupabase([row(C, name="Cor", phone="1")])
fake.fail_get = True
try:
    intake.pull(db, http=fake)
    check(False, "a failed read is an error")
except intake.IntakeError:
    check(True, "a failed read is an error")
check([m for m, *_ in fake.calls] == ["GET"], "and nothing is deleted")
check(json.dumps(store.load_pending(db)["added"], sort_keys=True) == before,
      "and nothing is saved")

# --- not set up -------------------------------------------------------------
real_settings = intake.settings
intake.settings = lambda: ("https://example.supabase.co", "")
try:
    intake.pull(db, http=FakeSupabase([]))
    check(False, "no secret key is an error")
except intake.IntakeError as exc:
    check("MAILROOM_SUPABASE_SECRET_KEY" in str(exc),
          "no secret key is an error that names it")
intake.settings = real_settings

# --- phone numbers and the catch-up date --------------------------------------
check(intake.clean_phone("+31625084017") == "+31625084017",
      "the form's number is kept exactly")
check(intake.clean_phone("+31 6 2508 4017") == "+31625084017",
      "spaces in an international number are taken out")
check(intake.clean_phone("0031 6 25084017") == "+31625084017",
      "00 in front becomes +")
check(intake.clean_phone("06 2508 4017") == "06 2508 4017",
      "a number with no country is left as typed, not guessed at")
import datetime as _dt                                        # noqa: E402
day = _dt.date(2026, 9, 23)
check(intake.clean_date("2026-10-23", today=day) == "2026-10-23",
      "a catch-up date a month ahead is kept")
check(intake.clean_date("2026-09-01", today=day) == "",
      "one in the past is dropped")
check(intake.clean_date("2031-01-01", today=day) == "",
      "one more than three years ahead is dropped")
check(intake.clean_date("next week", today=day) == "", "and so is not-a-date")
soon = (_dt.date.today() + _dt.timedelta(days=30)).isoformat()
c = intake.to_contact(row(A, name="Guy Test", phone="+31625084017",
                          follow_up=soon))
check(c["phone"] == ["+31625084017"] and c["follow_up"] == soon,
      "an entry carries its dialable number and its catch-up date as the reminder")

# --- where the form was filled in -------------------------------------------
here = dict(latitude=52.362201, longitude=4.883249, accuracy_m=18)
check(intake.clean_location(here) == (52.3622, 4.88325, 18),
      "a position is kept, to five decimals and whole metres")
check(intake.clean_location(dict(latitude=52.36, longitude=4.88)) is None,
      "half a position is no position")
check(intake.clean_location(dict(latitude=91, longitude=4.8, accuracy_m=5)) is None
      and intake.clean_location(dict(latitude=52, longitude=4.8,
                                     accuracy_m=200_000)) is None
      and intake.clean_location(dict(latitude="x", longitude=4.8,
                                     accuracy_m=5)) is None,
      "an impossible or vague position is dropped")
asked = []
c = intake.to_contact(row(A, name="Guy Test", phone="+31625084017", **here),
                      place=lambda la, lo: asked.append((la, lo)) or "Paradiso, Amsterdam")
check(asked == [(52.3622, 4.88325)], "the place is looked up once, by the cleaned point")
check("at Paradiso, Amsterdam (to within 18 m)." in c["notes"].splitlines()[0],
      "the note says where, and how sure the phone was")
check(c["links"] == ["https://maps.apple.com/?ll=52.36220,4.88325&q=Where%20we%20met"],
      "and the contact carries a Maps pin for it")
c = intake.to_contact(row(A, name="Guy Test", phone="+31625084017",
                          latitude=38.71, longitude=-9.13, accuracy_m=2500),
                      place=lambda la, lo: "")
check("at 38.71000, -9.13000 (to within 2.5 km)." in c["notes"],
      "with no place name the note gives the coordinates")
c = intake.to_contact(row(A, name="Guy Test", phone="+31625084017"),
                      place=lambda la, lo: 1 / 0)
check(c["links"] == []
      and re.search(r"intake form on \d{4}-\d\d-\d\d\.$", c["notes"].splitlines()[0]),
      "no position: no lookup, no link, the note as before")
E = "0f8e1d2c-0000-4000-8000-00000000000e"
intake.pull(db, http=FakeSupabase([row(E, name="Eva Located", email="eva@e.nl", **here)]))
eva = next(a for a in store.load_pending(db)["added"] if a["display_name"] == "Eva Located")
check("at Stub Street 1, Amsterdam (to within 18 m)" in eva["notes"]
      and eva["links"] and eva["links"][0].startswith("https://maps.apple.com/"),
      "a pull names the place and pins it on the proposed contact")

# --- possible duplicates ---------------------------------------------------
crm = [
    {"id": "c-ana", "display_name": "Ana Sousa", "email": "ana@work.pt",
     "alternate_emails": ["ANA@home.pt"], "phone": ["+351 912 345 678"]},
    {"id": "c-joao", "display_name": "João  Silva", "email": "", "phone": []},
    {"id": "c-sam", "display_name": "Sam", "email": "", "phone": []},
]
new = intake.to_contact(row(A, name="Someone", email="ana@home.pt"))
check([d["id"] for d in intake.possible_duplicates(new, crm)] == ["c-ana"]
      and intake.possible_duplicates(new, crm)[0]["why"] == "same email",
      "an alternate address, any case, is the same email")
new = intake.to_contact(row(A, name="Someone", phone="0912 345 678"))
check([d["why"] for d in intake.possible_duplicates(new, crm)]
      == ["same phone number"], "a number typed without +351 still matches")
new = intake.to_contact(row(A, name="joao silva", phone="1234 5678"))
check([d["id"] for d in intake.possible_duplicates(new, crm)] == ["c-joao"],
      "a full name matches across accents, case and spacing")
new = intake.to_contact(row(A, name="Sam", phone="1234 5678"))
check(intake.possible_duplicates(new, crm) == [],
      "one word of name is never enough")
new = intake.to_contact(row(A, name="Nobody Known", email="n@k.nl"))
check(intake.possible_duplicates(new, crm) == [], "a stranger matches no one")

db2 = store.open_db(os.path.join(TMP, "dups.db"))
store.put_contact(db2, {"id": "c-ana", "display_name": "Ana Sousa",
                        "email": "ana@work.pt", "phone": []})
db2.commit()
fake = FakeSupabase([row(A, name="Ana S", email="ana@work.pt"),
                     row(B, name="Twice Over", email="t@o.nl"),
                     row(C, name="Twice Over", phone="0612345678")])
res = intake.pull(db2, http=fake)
by = {e["name"] + e["id"][-1]: e["duplicates"] for e in res["entries"]}
got = {a["id"]: a.get("_duplicates") for a in store.load_pending(db2)["added"]}
check(got[intake.contact_id(row(A, name="Ana S"))][0]["id"] == "c-ana",
      "a pull marks an entry that matches the CRM")
check(got[intake.contact_id(row(C, name="Twice Over"))][0]["id"]
      == intake.contact_id(row(B, name="Twice Over")),
      "and two entries from one person in the same pull find each other")
check(all("duplicates" in e for e in res["entries"]),
      "the summary carries the hints for the page's toast")

# --- the route --------------------------------------------------------------
import http.client                                            # noqa: E402
import threading                                              # noqa: E402
from http.server import ThreadingHTTPServer                   # noqa: E402
import serve                                                  # noqa: E402

route_fake = FakeSupabase([row(D, name="Route Person", email="r@p.nl")])
real_pull = intake.pull
intake.pull = lambda: real_pull(store.open_db(), http=route_fake)
httpd = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
threading.Thread(target=httpd.serve_forever, daemon=True).start()


def post(path):
    conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1])
    conn.request("POST", path, body="{}",
                 headers={"Content-Type": "application/json", "Origin": "null"})
    r = conn.getresponse()
    return r.status, json.loads(r.read() or b"{}")


try:
    status, data = post("/crm/intake")
    check(status == 200 and [e["name"] for e in data["entries"]]
          == ["Route Person"], "the route collects and names who came in")
    check(route_fake.rows == [], "and clears them from the form table")
    status, data = post("/crm/intake")
    check(status == 200 and data["entries"] == [], "a second call finds none")
    route_fake.fail_get = True
    status, data = post("/crm/intake")
    check(status == 502 and "error" in data, "Supabase down is a 502")
    intake.settings = lambda: ("https://example.supabase.co", "")
    status, data = post("/crm/intake")
    check(status == 200 and data.get("set_up") is False,
          "no key is a quiet 200 saying it is not set up")
finally:
    httpd.shutdown()
    intake.pull = real_pull

# --- the page ----------------------------------------------------------------
with open(os.path.join(ROOT, "build_app.py"), encoding="utf-8") as h:
    app = h.read()
check(".then(pullIntake)" in app and "visibilitychange" in app,
      "the page collects on load and when the tab comes back")
check(re.search(r"function mergeIntoDup[\s\S]*?label:'Undo'", app)
      and re.search(r"function notDup[\s\S]*?label:'Undo'", app),
      "both duplicate actions carry Undo on their toast")

# --- the three copies of the field list agree ------------------------------
with open(os.path.join(ROOT, "intake", "index.html"), encoding="utf-8") as h:
    page = h.read()
with open(os.path.join(ROOT, "supabase", "intake.sql"), encoding="utf-8") as h:
    sql = h.read()
page_fields = json.loads(
    re.search(r"const FIELDS = (\[.*?\]);", page, re.S).group(1).replace("'", '"'))
check(page_fields == list(intake.FIELDS), "the form sends the module's fields")
grant = re.search(r"grant insert \(([^)]*)\)", sql).group(1)
check([g.strip() for g in grant.split(",")] == list(intake.FIELDS),
      "the table grants insert on exactly those fields")
check("sb_secret_" not in page, "the form page carries no secret key")
check("sb_publishable_" in page, "it carries the publishable one")
check(re.search(r"create policy[^;]*for insert", sql, re.S)
      and not re.search(r"for (select|update|delete|all)", sql),
      "the table's only policy is insert")
for n, lim in intake.LIMITS.items():
    check(f'id="{n}"' in page and f'maxlength="{lim}"' in page,
          f"the form caps {n} at {lim}, as the table does")

# --- by voice ---------------------------------------------------------------
import datetime as _dt
said = ("I'm Ana, I run a sound studio called Luz in Lisbon, "
        "password: hunter2 — let's talk next month")
v = intake.to_contact(row(D, name="Ana", email="ana@luz.pt", voice=said,
                          company="Typed Co"))
check("What they said (by voice):\n" + said in v["notes"],
      "the transcript goes into the notes word for word")
prompts = []
def fake(prompt):
    prompts.append(prompt)
    return {"name": "Somebody Else", "email": "not an email",
            "phone": "+351 912 345 678", "company": "Luz",
            "job_title": "Runs a sound studio", "follow_up": "2026-10-28",
            "follow_up_exact": True,
            "note": "Lisbon, wants to [REDACTED:password] collaborate"}
got = intake.voice_fill(v, said, call=fake, today=_dt.date(2026, 9, 28))
check(v["display_name"] == "Ana" and v["email"] == "ana@luz.pt"
      and v["company"] == "Typed Co",
      "what the person typed is never overwritten by the reading")
check(v["phone"] == ["+351912345678"] and v["job_title"] == "Runs a sound studio"
      and v["follow_up"] == "2026-10-28",
      "empty fields are filled, and checked the way typed ones are")
check(sorted(got) == ["follow_up", "job_title", "notes", "phone"],
      "voice_fill says which fields it filled")
check("hunter2" not in prompts[0] and "[REDACTED:" in prompts[0],
      "the transcript is redacted inside the prompt builder")
check("[REDACTED:" not in v["notes"].split("read by Claude:")[-1],
      "a marker echoed back is not pasted into the notes")
w = intake.to_contact(row(D, name="Bo", email="bo@x.nl", voice="hello"))
check(intake.voice_fill(w, "hello", call=lambda p: {"email": "junk"},
                        today=_dt.date(2026, 9, 28)) == []
      and w["email"] == "bo@x.nl", "a bad address is dropped, not stored")
def boom(prompt):
    raise RuntimeError("no network")
before = dict(w)
check(intake.voice_fill(w, "hello", call=boom) == [] and w == before,
      "a failed call leaves the entry exactly as it was")
check(intake.voice_fill(w, "   ", call=fake) == [] and len(prompts) == 1,
      "no transcript, no call")
check(intake.voice_fill(w, "x", call=lambda p: {"follow_up": "2031-01-01"},
                        today=_dt.date(2026, 9, 28)) == [],
      "a catch-up date past three years is refused like a typed one")

# --- a recording (2026-09-28) ------------------------------------------------
import base64 as _b64
intake.VOICE_DIR = os.path.join(TMP, "voice")
E_ID = "0f8e1d2c-0000-4000-8000-00000000000e"
audio = _b64.b64encode(b"\x00\x00\x00\x18ftypM4A " + b"x" * 4000).decode()
rec = row(E_ID, audio=audio, audio_type="audio/mp4")
check(intake.to_contact(rec) is not None,
      "a recording with nothing typed is not refused: the name is in it")
heard = intake.hear(rec, transcriber=lambda data, mime: "I'm Rui, rui at luz dot pt")
kept = os.path.join(intake.VOICE_DIR, E_ID + ".m4a")
check(os.path.isfile(kept) and oct(os.stat(kept).st_mode)[-3:] == "600"
      and open(kept, "rb").read() == _b64.b64decode(audio),
      "the recording is kept on this Mac, whole, readable by Guy alone")
check(heard["voice"] == "I'm Rui, rui at luz dot pt" and E_ID + ".m4a" in heard["_heard"],
      "its words go on as what they said, and the note says where it is")
hc = intake.to_contact(heard)
check("What they said (by voice):\nI'm Rui" in hc["notes"]
      and "Read from their recording on this Mac" in hc["notes"],
      "the notes carry the words and where they came from")
def deaf(data, mime):
    raise RuntimeError("whisper.cpp is not installed")
bad = intake.hear(rec, transcriber=deaf)
check("could not be read (whisper.cpp is not installed)" in bad["_heard"]
      and not bad.get("voice") and os.path.isfile(kept),
      "a failed reading says why, and the recording is still kept")
blank = intake.to_contact(bad)
intake._fallback_name(blank)
check(blank["display_name"].startswith("Voice entry "),
      "an entry nobody could read still has a label to find it by")
check(tuple(intake.FIELDS[-2:]) == ("audio", "audio_type"),
      "the audio columns are among the form's fields")
sp = {"display_name": "", "email": "", "phone": [], "notes": "", "match_evidence": []}
got = intake.voice_fill(sp, "my email is ana.costa@luzstudio.pt, thanks", call=boom)
check(sp["email"] == "ana.costa@luzstudio.pt" and got == ["email"],
      "the spoken address is read here, not by the model — redaction "
      "hides addresses from it — so it lands even when the model fails")

m = {"display_name": "x", "email": "x@y.nl", "phone": [], "follow_up": "", "notes": "", "match_evidence": []}
intake.voice_fill(m, "let's talk next month", call=lambda p: {"follow_up": "2026-10-28"},
                  today=_dt.date(2026, 9, 28))
check(m["follow_up"] == "2026-10-26",
      "a loose 'next month' lands on the nearest Monday (Wed 28 Oct -> Mon 26)")
m["follow_up"] = ""
intake.voice_fill(m, "the 30th of October", call=lambda p: {"follow_up": "2026-10-30",
                                                            "follow_up_exact": True},
                  today=_dt.date(2026, 9, 28))
check(m["follow_up"] == "2026-10-30", "a day they named exactly stays that day")
nu = intake.to_contact(row(C, name="Bo", email="bo@x.nl",
                           note="my music: https://soundcloud.com/bo, and www.bo.nl"))
check(nu["links"] == ["https://soundcloud.com/bo", "https://www.bo.nl"]
      and "soundcloud" not in nu["notes"] and "my music" in nu["notes"],
      "a web address in the note moves to Links; the words stay")
check(intake.nearest_monday(_dt.date(2026, 9, 29), _dt.date(2026, 9, 28))
      == _dt.date(2026, 10, 5), "never today or earlier: a week on instead")

if failures:
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1)
print("\nintake: all checks passed")
