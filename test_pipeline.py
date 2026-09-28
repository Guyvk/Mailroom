#!/usr/bin/env python3
"""The pipeline: an opportunity is a stored fact you typed.

    ./venv/bin/python test_pipeline.py

An opportunity is who, what, the next step and when, on a board of four
stages after the reminders. What is checked here is what the feature
promises:

  * the store validates, not the page — an unknown stage, a closed row
    with no outcome, a date that is not one, a row with no title or no
    contact, are refused rather than stored and drawn wrong for ever;
  * a change is a merge over the stored row, so the page can send one
    field and the rest is untouched;
  * closing stamps `closed_at` and reopening clears it and the outcome;
  * deleting is one call and one route, refused without `confirm: true`,
    and the whole row and its files go into history before they go;
  * it is its own table, kept away from `pending`, which apply_edits.py
    clears;
  * the stage list on the page mirrors the store's, in order.

Scratch database and scratch contacts file throughout; the real store is
never opened.
"""

import http.client
import json
import os
import re
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer

TMP = tempfile.mkdtemp(prefix="mailroom-pipeline-")
# Both, before anything imports the store: a test that sets only one of
# them writes into real contacts.
os.environ["MAILROOM_DB"] = os.path.join(TMP, "scratch.db")
os.environ["MAILROOM_CONTACTS"] = os.path.join(TMP, "scratch-contacts.json")
os.environ["MAILROOM_ATTACH"] = os.path.join(TMP, "attachments")

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
from mailroom import store                                  # noqa: E402

failures = []


def check(ok, label):
    print(("  ok   " if ok else "  FAIL ") + label)
    if not ok:
        failures.append(label)


def refused(fields, label):
    try:
        store.save_opportunity(db, fields)
        check(False, label)
    except ValueError:
        check(True, label)


db = store.open_db()

print("making one")
row = store.save_opportunity(db, {"contact_id": "c-1", "title": "Tour crew",
                                  "next_step": "Send the quote",
                                  "due": "2026-10-01",
                                  "message_id": "<ABC@Example.com>"})
check(row["id"].startswith("opp-"), "it gets an id")
check(row["stage"] == "open", "and starts in Open when no stage is given")
check(row["outcome"] is None and row["closed_at"] is None,
      "with no outcome and no closed_at")
check(row["message_id"] == "<ABC@Example.com>",
      "the message id is kept exactly as given — it is the raw one, and "
      "lowercasing it is what breaks the Mail link")
oid = row["id"]

print("changing one field leaves the rest alone")
row = store.save_opportunity(db, {"id": oid, "stage": "talking"})
check(row["stage"] == "talking", "the stage moved")
check(row["title"] == "Tour crew" and row["next_step"] == "Send the quote"
      and row["due"] == "2026-10-01", "everything else is as it was")
row = store.save_opportunity(db, {"id": oid, "due": ""})
check(row["due"] is None, "an empty date clears the date")

print("closing and reopening")
row = store.save_opportunity(db, {"id": oid, "stage": "closed",
                                  "outcome": "won"})
check(row["closed_at"] is not None, "closing stamps when")
closed_at = row["closed_at"]
row = store.save_opportunity(db, {"id": oid, "notes": "Signed on the 3rd"})
check(row["closed_at"] == closed_at,
      "editing a closed row does not move the closing date")
row = store.save_opportunity(db, {"id": oid, "stage": "open"})
check(row["outcome"] is None and row["closed_at"] is None,
      "reopening clears the outcome and the closing date together")

print("what it refuses")
refused({"contact_id": "c-1", "title": ""}, "no title")
refused({"contact_id": "", "title": "x"}, "no contact")
refused({"contact_id": "c-1", "title": "x", "stage": "won"},
        "a stage that is not one of the four")
refused({"contact_id": "c-1", "title": "x", "stage": "closed"},
        "closed with no outcome")
refused({"contact_id": "c-1", "title": "x", "stage": "closed",
         "outcome": "maybe"}, "closed with an outcome that is not one")
refused({"contact_id": "c-1", "title": "x", "due": "1/10/2026"},
        "a date that is not YYYY-MM-DD")
try:
    store.save_opportunity(db, {"id": "opp-never", "title": "x"})
    check(False, "an id that does not exist is refused")
except KeyError:
    check(True, "an id that does not exist is refused")
row = store.save_opportunity(db, {"contact_id": "c-2", "title": "Stray",
                                  "created_at": "1999-01-01T00:00:00",
                                  "extra": "field"})
check(row["created_at"] != "1999-01-01T00:00:00",
      "a field outside OPPORTUNITY_FIELDS is dropped, not stored")

print("the reader's order")
a = store.save_opportunity(db, {"contact_id": "c-3", "title": "A"})
b = store.save_opportunity(db, {"contact_id": "c-3", "title": "B",
                                "organisation": "Acme"})
check(a["rank"] < b["rank"], "a new row goes to the bottom of its column")
check(b["organisation"] == "Acme", "an organisation set on the opp is kept")
rows = store.order_opportunities(db, "open", [b["id"], a["id"]])
titles = [r["title"] for r in rows if r["stage"] == "open"]
check(titles.index("B") < titles.index("A"), "ordering a column is kept")
rows = store.order_opportunities(db, "talking", [a["id"]])
moved = next(r for r in rows if r["id"] == a["id"])
check(moved["stage"] == "talking" and moved["rank"] == 1.0,
      "a row named in another column moves there, at that place")
store.save_opportunity(db, {"id": a["id"], "stage": "closed", "outcome": "won"})
rows = store.order_opportunities(db, "open", [a["id"]])
moved = next(r for r in rows if r["id"] == a["id"])
check(moved["outcome"] is None and moved["closed_at"] is None,
      "dragged out of Closed, the outcome goes with it")
for bad, label in (([a["id"], a["id"]], "an id twice"),
                   (["opp-nope"], "an id that does not exist")):
    try:
        store.order_opportunities(db, "open", bad)
        check(False, f"{label} is refused")
    except (ValueError, KeyError):
        check(True, f"{label} is refused")
try:
    store.order_opportunities(db, "closed", [b["id"]])
    check(False, "a drop into Closed is refused — it needs an outcome")
except ValueError:
    check(True, "a drop into Closed is refused — it needs an outcome")

print("a database from before organisation and rank")
old_db = os.path.join(TMP, "old.db")
import sqlite3
raw = sqlite3.connect(old_db)
raw.executescript("""
CREATE TABLE opportunities (id TEXT PRIMARY KEY, contact_id TEXT NOT NULL,
  title TEXT NOT NULL, notes TEXT, next_step TEXT, due TEXT,
  stage TEXT NOT NULL, outcome TEXT, message_id TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, closed_at TEXT);
INSERT INTO opportunities VALUES ('opp-old','c','Old',NULL,NULL,NULL,'open',
  NULL,NULL,'2026-09-01T00:00:00','2026-09-01T00:00:00',NULL);
""")
raw.commit(); raw.close()
odb = store.open_db(old_db)
cols = {r["name"] for r in odb.execute("PRAGMA table_info(opportunities)")}
check({"organisation", "rank"} <= cols, "opening it adds the two columns")
check(store.load_opportunities(odb)[0]["title"] == "Old",
      "and the row it held is still there")
odb.close()

print("a file on an opportunity")
att = store.add_attachment(db, b["id"], "../Proposal v2.pdf",
                           b"%PDF-1.4 not really")
check(att["name"] == "_Proposal v2.pdf" and "/" not in att["stored"],
      "the display name cannot be a path, and the name on disk is ours")
check(os.path.exists(store.attachment_path(store.get_attachment(db, att["id"]))),
      "the bytes are on disk")
check(store.load_opportunities(db)[0]["attachments"] or
      any(o["attachments"] for o in store.load_opportunities(db)),
      "and the row lists it on its opportunity")
for name, data, label in (("page.html", b"<html>", "an html file"),
                          ("x.pdf", b"", "an empty file"),
                          ("noext", b"abc", "a file with no extension")):
    try:
        store.add_attachment(db, b["id"], name, data)
        check(False, f"{label} is refused")
    except ValueError:
        check(True, f"{label} is refused")
try:
    store.add_attachment(db, "opp-nope", "x.pdf", b"x")
    check(False, "a file on an opportunity that does not exist is refused")
except KeyError:
    check(True, "a file on an opportunity that does not exist is refused")
path = store.attachment_path(store.get_attachment(db, att["id"]))
store.remove_attachment(db, att["id"])
check(not os.path.exists(path) and store.get_attachment(db, att["id"]) is None,
      "removing one takes the file and the row")
check(any(r["action"] == "attachment:remove" for r in
          db.execute("SELECT action FROM history")),
      "and the history keeps that it was there")

print("the discipline list")
check(store.load_disciplines(db) is None, "unset means the page's defaults")
got = store.save_disciplines(db, [{"name": "PR.co", "color": "#16A34A"},
                                  {"name": "music", "color": "#22d3ee"}])
check(got[0] == {"name": "PR.co", "color": "#16a34a"},
      "a name keeps its case and its dot; the colour is lowercased")
check(store.load_disciplines(db) == got, "and read back as saved")
for bad, label in (([{"name": "<b>", "color": "#000000"}], "a name with markup"),
                   ([{"name": "x", "color": "red"}], "a colour that is not #rrggbb"),
                   ([{"name": "x", "color": "#000000"},
                     {"name": "X", "color": "#111111"}], "a name twice, in any case"),
                   (["x"], "an item that is not name and colour")):
    try:
        store.save_disciplines(db, bad)
        check(False, f"{label} is refused")
    except ValueError:
        check(True, f"{label} is refused")

print("renaming a discipline")
d1 = store.save_opportunity(db, {"contact_id": "c-5", "title": "D1",
                                 "discipline": "regen"})
store.save_disciplines(db, [{"name": "regen", "color": "#16a34a"},
                            {"name": "music", "color": "#22d3ee"}])
got = store.rename_discipline(db, "Regen", "Regeneration")
check(got["disciplines"][0]["name"] == "Regeneration" and got["opportunities"] >= 1,
      "the list entry and every opp carrying it follow, matched without case")
check(next(o for o in store.load_opportunities(db) if o["id"] == d1["id"])
      ["discipline"] == "Regeneration", "and the opp reads the new name")
try:
    store.rename_discipline(db, "regeneration", "music")
    check(False, "renaming onto a name already on the list is refused")
except ValueError:
    check(True, "renaming onto a name already on the list is refused")

print("deleting")
before = len(store.load_opportunities(db))
gone = store.save_opportunity(db, {"contact_id": "c-9", "title": "Made by mistake"})
gatt = store.add_attachment(db, gone["id"], "wrong.pdf", b"%PDF-1.4 oops")
gpath = store.attachment_path(store.get_attachment(db, gatt["id"]))
got = store.delete_opportunity(db, gone["id"])
check(got["id"] == gone["id"] and got["title"] == "Made by mistake",
      "delete_opportunity says what went")
check(all(o["id"] != gone["id"] for o in store.load_opportunities(db))
      and len(store.load_opportunities(db)) == before,
      "and the row is gone, and no other")
check(store.get_attachment(db, gatt["id"]) is None and not os.path.exists(gpath)
      and not os.path.exists(os.path.dirname(gpath)),
      "its files go with it, rows and bytes and folder")
aside = os.path.join(os.environ["MAILROOM_ATTACH"], ".deleted", gone["id"],
                     os.path.basename(gpath))
check(os.path.isfile(aside), "but the bytes are set aside, not unlinked")
hist = [json.loads(r["payload"]) for r in
        db.execute("SELECT payload FROM history WHERE action = 'opportunity:delete'")]
check(len(hist) == 1 and hist[0]["opportunity"]["title"] == "Made by mistake"
      and hist[0]["attachments"][0]["name"] == "wrong.pdf",
      "the history has the whole row and the file list, written first")
try:
    store.delete_opportunity(db, "opp-nope")
    check(False, "deleting a row that is not there is a KeyError")
except KeyError:
    check(True, "deleting a row that is not there is a KeyError")

print("restoring")
back = store.restore_opportunity(db, gone["id"])
check(back["id"] == gone["id"] and back["title"] == "Made by mistake"
      and back["contact_id"] == "c-9" and back["stage"] == "open",
      "restore puts the row back under its own id, every column intact")
check(len(store.load_opportunities(db)) == before + 1, "and it is on the board")
check(len(back["attachments"]) == 1 and back["attachments"][0]["name"] == "wrong.pdf"
      and os.path.isfile(gpath) and not os.path.exists(aside)
      and back["lost_files"] == [],
      "the file row and the bytes come back with it")
check(store.get_attachment(db, gatt["id"])["opp_id"] == gone["id"],
      "under the same attachment id")
try:
    store.restore_opportunity(db, gone["id"])
    check(False, "restoring one that is on the board already is refused")
except ValueError:
    check(True, "restoring one that is on the board already is refused")
try:
    store.restore_opportunity(db, "opp-never-deleted")
    check(False, "restoring an id never deleted is a KeyError")
except KeyError:
    check(True, "restoring an id never deleted is a KeyError")
check(any(r["action"] == "opportunity:restore" for r in
          db.execute("SELECT action FROM history")),
      "and the restore is in the history too")
store.delete_opportunity(db, gone["id"])

print("archiving")
count = len(store.load_opportunities(db))
arc = store.save_opportunity(db, {"contact_id": "c-7", "title": "Old gig",
                                  "stage": "talking", "notes": "kept"})
aatt = store.add_attachment(db, arc["id"], "deck.pdf", b"%PDF-1.4 deck")
got = store.archive_opportunity(db, arc["id"])
check(got["archived_at"] and got["title"] == "Old gig",
      "archive_opportunity stamps archived_at and says what it was")
rows = {o["id"]: o for o in store.load_opportunities(db)}
check(arc["id"] in rows and rows[arc["id"]]["archived_at"]
      and rows[arc["id"]]["notes"] == "kept"
      and rows[arc["id"]]["stage"] == "talking",
      "the row is still stored, every column as it was — the page keeps it "
      "off the board and lists it on the contact")
check(store.get_attachment(db, aatt["id"]) is not None
      and os.path.isfile(store.attachment_path(store.get_attachment(db, aatt["id"]))),
      "its files stay where they were")
try:
    store.archive_opportunity(db, arc["id"])
    check(False, "archiving twice is refused")
except ValueError:
    check(True, "archiving twice is refused")
arank = rows[arc["id"]]["rank"]
store.save_opportunity(db, {"contact_id": "c-7", "title": "Live one",
                            "stage": "talking"})
live_ids = [o["id"] for o in store.load_opportunities(db)
            if o["stage"] == "talking" and not o.get("archived_at")]
store.order_opportunities(db, "talking", live_ids)
check(all(o["rank"] == arank and o["archived_at"]
          for o in store.load_opportunities(db) if o["id"] == arc["id"]),
      "ordering a column is not upset by an archived row in it")
back = store.unarchive_opportunity(db, arc["id"])
top = max(o["rank"] for o in store.load_opportunities(db)
          if o["stage"] == "talking" and o["id"] != arc["id"])
check(back["archived_at"] is None and back["rank"] > top,
      "unarchive brings it back, at the bottom of its column")
try:
    store.unarchive_opportunity(db, arc["id"])
    check(False, "bringing back one on the board is refused")
except ValueError:
    check(True, "bringing back one on the board is refused")
acts = [r["action"] for r in db.execute("SELECT action FROM history")]
check("opportunity:archive" in acts and "opportunity:unarchive" in acts,
      "both are in the history")
for o in store.load_opportunities(db):
    if o["contact_id"] == "c-7":
        store.delete_opportunity(db, o["id"])
check(len(store.load_opportunities(db)) == count, "(scratch rows cleared)")

print("it is kept apart from the tables it must not join")
store.save_pending(db, "edit", "contact-1", {"company": "Somewhere"})
store.clear_pending(db)
check(len(store.load_opportunities(db)) == 5,
      "apply_edits.py clearing the pending set leaves the pipeline alone")
check(store.load_pending(db).get("edit") in (None, {}, []),
      "and the pending set really was cleared")
check(store.load_reminders(db) == [],
      "an opportunity is not a reminder — the reminders table is untouched")

print("the history remembers")
actions = [r["action"] for r in db.execute(
    "SELECT action FROM history ORDER BY seq")]
check(actions.count("opportunity") >= 6, "every write is recorded")
db.close()

print("the page mirrors the store")
page = open(os.path.join(ROOT, "build_app.py"), encoding="utf-8").read()
found = re.search(r"const PIPELINE_STAGES=\[(.*?)\];", page, re.S)
keys = re.findall(r"\['([a-z_]+)',", found.group(1)) if found else []
check(tuple(keys) == store.PIPELINE_STAGES,
      f"PIPELINE_STAGES on the page is {keys}, the store's is "
      f"{list(store.PIPELINE_STAGES)}")
found = re.search(r"const OUTCOMES=\[(.*?)\];", page, re.S)
keys = re.findall(r"\['([a-z_]+)',", found.group(1)) if found else []
check(tuple(keys) == store.OUTCOMES,
      f"OUTCOMES on the page is {keys}, the store's is {list(store.OUTCOMES)}")

print("over the route")
import serve                                               # noqa: E402

httpd = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
port = httpd.server_address[1]
threading.Thread(target=httpd.serve_forever, daemon=True).start()


def call(method, path, payload=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    body = json.dumps(payload).encode() if payload is not None else None
    conn.request(method, path, body,
                 {"Content-Type": "application/json", "Origin": "null"})
    response = conn.getresponse()
    status = response.status
    try:
        data = json.loads(response.read() or b"{}")
    except ValueError:
        data = {}
    conn.close()
    return status, data


try:
    status, data = call("POST", "/pipeline/save",
                        {"contact_id": "c-9", "title": "Festival slot",
                         "next_step": "Call back", "due": "2026-11-05"})
    check(status == 200 and data.get("ok"), "the route stores one")
    new_id = data.get("opportunity", {}).get("id")
    check(bool(new_id), "and answers with the row it made")
    check(any(o["id"] == new_id for o in data.get("opportunities", [])),
          "and the whole list, so the page never has to guess")

    status, data = call("POST", "/pipeline/save",
                        {"id": new_id, "stage": "closed"})
    check(status == 400, "closing with no outcome is a 400")

    status, data = call("POST", "/pipeline/save",
                        {"id": new_id, "due": "next tuesday"})
    check(status == 400 and "YYYY-MM-DD" in str(data.get("error", "")),
          "a date that is not one is a 400 that says what a date looks like")

    status, data = call("POST", "/pipeline/save", {"id": "opp-nope",
                                                   "title": "x"})
    check(status == 404, "an id that does not exist is a 404")

    status, data = call("POST", "/pipeline/save", {"title": "x"})
    check(status == 400, "no contact is a 400")

    status, data = call("POST", "/pipeline/order",
                        {"stage": "talking", "ids": [new_id]})
    check(status == 200 and any(o["id"] == new_id and o["stage"] == "talking"
                                for o in data.get("opportunities", [])),
          "the order route moves a row and answers with the whole list")
    status, data = call("POST", "/pipeline/order", {"stage": "open",
                                                    "ids": "x"})
    check(status == 400, "ids that are not a list is a 400")

    import base64
    status, data = call("POST", "/pipeline/attach",
                        {"id": new_id, "name": "quote.pdf",
                         "data_base64": base64.b64encode(b"%PDF-1.4 q").decode()})
    check(status == 200 and data.get("attachment", {}).get("name") == "quote.pdf",
          "the attach route keeps a file")
    aid = data.get("attachment", {}).get("id")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    conn.request("GET", f"/pipeline/file?id={aid}")
    resp = conn.getresponse(); raw = resp.read()
    check(resp.status == 200 and raw == b"%PDF-1.4 q"
          and resp.getheader("Content-Type") == "application/pdf"
          and resp.getheader("X-Content-Type-Options") == "nosniff",
          "the file route serves it back as a PDF, nosniff")
    conn.close()
    status, data = call("POST", "/pipeline/attach",
                        {"id": new_id, "name": "evil.html",
                         "data_base64": base64.b64encode(b"<script>").decode()})
    check(status == 400, "an html attachment is a 400")
    status, data = call("POST", "/pipeline/detach", {"id": aid})
    check(status == 200, "the detach route removes it")
    status, data = call("GET", f"/pipeline/file?id={aid}")
    check(status == 404, "and the file route no longer serves it")

    status, data = call("POST", "/pipeline/save",
                        {"contact_id": "c-9", "title": "Route delete"})
    del_id = data["opportunity"]["id"]
    status, data = call("POST", "/pipeline/delete", {"id": del_id})
    check(status == 400, "the delete route refuses without confirm: true")
    status, data = call("POST", "/pipeline/delete", {"id": del_id, "confirm": "yes"})
    check(status == 400, "and refuses a confirm that is not the boolean true")
    status, data = call("POST", "/pipeline/delete", {"id": del_id, "confirm": True})
    check(status == 200 and data.get("deleted", {}).get("id") == del_id
          and all(o["id"] != del_id for o in data.get("opportunities", [])),
          "with it, the row goes and the answer is the board without it")
    status, data = call("POST", "/pipeline/delete", {"id": del_id, "confirm": True})
    check(status == 404, "a second press is a 404, not a second delete")
    status, data = call("POST", "/pipeline/restore", {"id": del_id})
    check(status == 200 and data.get("restored", {}).get("id") == del_id
          and any(o["id"] == del_id for o in data.get("opportunities", [])),
          "the restore route puts it back and answers with the board")
    status, data = call("POST", "/pipeline/restore", {"id": del_id})
    check(status == 400, "restoring it again is a 400")
    status, data = call("POST", "/pipeline/restore", {"id": "opp-nope"})
    check(status == 404, "restoring an id never deleted is a 404")
    status, data = call("POST", "/pipeline/delete", {"id": del_id, "confirm": True})

    some = call("GET", "/pipeline")[1]["opportunities"][0]["id"]
    status, data = call("POST", "/pipeline/archive", {"id": some})
    check(status == 200 and data.get("opportunity", {}).get("archived_at")
          and any(o["id"] == some and o.get("archived_at")
                  for o in data.get("opportunities", [])),
          "the archive route needs no confirm, and the row comes back archived")
    status, data = call("POST", "/pipeline/archive", {"id": some})
    check(status == 400, "archiving it again is a 400")
    status, data = call("POST", "/pipeline/unarchive", {"id": some})
    check(status == 200 and not data.get("opportunity", {}).get("archived_at"),
          "the unarchive route puts it back on the board")
    status, data = call("POST", "/pipeline/archive", {"id": "opp-nope"})
    check(status == 404, "archiving an unknown id is a 404")

    status, data = call("POST", "/settings/disciplines",
                        {"disciplines": [{"name": "web3", "color": "#a855f7"}]})
    check(status == 200 and data.get("disciplines") == [
        {"name": "web3", "color": "#a855f7"}], "the disciplines route saves")
    status, data = call("GET", "/settings/disciplines")
    check(status == 200 and data.get("disciplines") == [
        {"name": "web3", "color": "#a855f7"}], "and reads back")
    status, data = call("POST", "/settings/disciplines",
                        {"disciplines": [{"name": "<b>", "color": "#000000"}]})
    check(status == 400, "a bad name is a 400")

    status, data = call("GET", "/pipeline")
    check(status == 200 and len(data.get("opportunities", [])) == 6,
          "the list route answers with what is stored")
    check(data.get("stages") == list(store.PIPELINE_STAGES),
          "and names the stages, in order")
finally:
    httpd.shutdown()

if failures:
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1)
print("\npipeline: all checks passed")
