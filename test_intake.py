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
  * the form, the SQL and this module agree on the six fields, and the page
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
check(c["phone"] == ["+351 912 000 000"], "a phone is a list, like the CRM's")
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

# --- the three copies of the field list agree ------------------------------
with open(os.path.join(ROOT, "intake", "index.html"), encoding="utf-8") as h:
    page = h.read()
with open(os.path.join(ROOT, "supabase", "intake.sql"), encoding="utf-8") as h:
    sql = h.read()
page_fields = json.loads(
    re.search(r"const FIELDS = (\[.*?\]);", page).group(1).replace("'", '"'))
check(page_fields == list(intake.LIMITS), "the form sends the module's fields")
grant = re.search(r"grant insert \(([^)]*)\)", sql).group(1)
check([g.strip() for g in grant.split(",")] == list(intake.LIMITS),
      "the table grants insert on exactly those fields")
check("sb_secret_" not in page, "the form page carries no secret key")
check("sb_publishable_" in page, "it carries the publishable one")
check(re.search(r"create policy[^;]*for insert", sql, re.S)
      and not re.search(r"for (select|update|delete|all)", sql),
      "the table's only policy is insert")
for n, lim in intake.LIMITS.items():
    check(f'id="{n}"' in page and f'maxlength="{lim}"' in page,
          f"the form caps {n} at {lim}, as the table does")

if failures:
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1)
print("\nintake: all checks passed")
