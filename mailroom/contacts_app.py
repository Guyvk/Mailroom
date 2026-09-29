"""Read and write cards in Contacts.app. THE ONLY MODULE THAT TOUCHES CONTACTS.

Asked for on 2026-09-29, so that the people in Mailroom are on the iPhone
without copying them across by hand: Contacts.app syncs to iCloud, and
iCloud to the phone. contacts_sync.py decides *what* to write; this module
is the whole of *how*, kept apart for the reason mark_read.py and
calendar_app.py are:

  * It can read every card's name, organisation, job title, emails, phones
    and links — nothing else about a card is asked for.
  * It can create a card, and it can change those same fields on a card it
    is handed the id of. contacts_sync.py only ever hands it ids from the
    `contact_cards` table, i.e. cards linked to a Mailroom contact.
  * **There is no delete.** Not of a card, not of a group. A value can be
    taken off a card (an email address Mailroom no longer has), which is
    an edit of that card; the card itself is never removed.

**Everything crosses into AppleScript as arguments, never as script
text**, exactly as in calendar_app.py. A name or a company came from a
mail a stranger sent, so it may hold quotes and `end tell`. The scripts
here are constants; the values arrive in argv. Several values of one field
travel in one argument, separated by a control character that cannot be
typed into a contact (`_clean` strips it first).
"""

import json
import os
import subprocess
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKUP_DIR = os.environ.get("MAILROOM_CARDS_BACKUP") or os.path.join(
    ROOT, "data", "contacts_backup")
KEEP_BACKUPS = 14

READ_TIMEOUT = 180
WRITE_TIMEOUT = 300
BATCH = 20                 # cards per osascript call

RS, US, GS = "\x1e", "\x1f", "\x1d"      # record, field, value separators

# One constant script. Reads the whole book in ten bulk requests rather
# than one per card: 1,340 cards take ~17 s this way, minutes otherwise.
_READ = r'''
on joinList(xs, sep)
	set out to ""
	repeat with k from 1 to count of xs
		set v to item k of xs
		if v is missing value then set v to ""
		if k > 1 then set out to out & sep
		set out to out & v
	end repeat
	return out
end joinList
on run argv
	set RS to character id 30
	set US to character id 31
	set GS to character id 29
	tell application "Contacts"
		set ids to id of every person
		set fns to first name of every person
		set lns to last name of every person
		set orgs to organization of every person
		set jobs to job title of every person
		set cos to company of every person
		set ems to value of emails of every person
		set phs to value of phones of every person
		set uls to value of urls of every person
	end tell
	set out to ""
	repeat with i from 1 to count of ids
		set rec to {item i of ids, item i of fns, item i of lns, item i of orgs, item i of jobs, ((item i of cos) as text), my joinList(item i of ems, GS), my joinList(item i of phs, GS), my joinList(item i of uls, GS)}
		set out to out & my joinList(rec, US) & RS
	end repeat
	return out
end run
'''

# One constant script for writes. argv is a flat list, STRIDE items a
# card: op, id, first, last, org, job, company flag, emails, phones, urls,
# url labels. Multi-values are the whole list the card should end up with;
# anything on the card not in it is taken off, anything missing is added.
# Each card is tried on its own, so one refusal does not lose the batch.
STRIDE = 11
_WRITE = r'''
on splitText(t, sep)
	if t is "" then return {}
	set AppleScript's text item delimiters to sep
	set xs to text items of t
	set AppleScript's text item delimiters to ""
	return xs
end splitText
on run argv
	set GS to character id 29
	set out to ""
	set n to (count of argv) div 11
	tell application "Contacts"
		repeat with i from 0 to n - 1
			set b to i * 11
			set op to item (b + 1) of argv
			set cid to item (b + 2) of argv
			try
				set wantEmails to my splitText(item (b + 8) of argv, GS)
				set wantPhones to my splitText(item (b + 9) of argv, GS)
				set wantUrls to my splitText(item (b + 10) of argv, GS)
				set urlLabels to my splitText(item (b + 11) of argv, GS)
				if op is "create" then
					set p to make new person with properties {first name:(item (b + 3) of argv), last name:(item (b + 4) of argv)}
				else
					set p to person id cid
					set first name of p to (item (b + 3) of argv)
					set last name of p to (item (b + 4) of argv)
				end if
				set organization of p to (item (b + 5) of argv)
				set job title of p to (item (b + 6) of argv)
				set company of p to ((item (b + 7) of argv) is "1")
				repeat with e in (get emails of p)
					if wantEmails does not contain (value of e as text) then delete e
				end repeat
				set haveEmails to value of emails of p
				repeat with v in wantEmails
					if haveEmails does not contain (v as text) then make new email at end of emails of p with properties {label:"work", value:(v as text)}
				end repeat
				repeat with ph in (get phones of p)
					if wantPhones does not contain (value of ph as text) then delete ph
				end repeat
				set havePhones to value of phones of p
				repeat with v in wantPhones
					if havePhones does not contain (v as text) then make new phone at end of phones of p with properties {label:"mobile", value:(v as text)}
				end repeat
				repeat with u in (get urls of p)
					if wantUrls does not contain (value of u as text) then delete u
				end repeat
				set haveUrls to value of urls of p
				repeat with k from 1 to count of wantUrls
					set v to item k of wantUrls
					if haveUrls does not contain (v as text) then make new url at end of urls of p with properties {label:(item k of urlLabels), value:(v as text)}
				end repeat
				set out to out & i & tab & (id of p) & linefeed
			on error msg
				set out to out & i & tab & "!" & tab & msg & linefeed
			end try
		end repeat
		save
	end tell
	return out
end run
'''


class ContactsError(RuntimeError):
    """Something the caller should show the reader, verbatim."""


class TimedOut(ContactsError):
    """Contacts did not answer in time. After a write this means the
    cards may well be there — see write_cards."""


def _osascript(args, script, timeout):
    try:
        done = subprocess.run(["osascript", "-"] + list(args), input=script,
                              capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise ContactsError("osascript is missing — this needs macOS")
    except subprocess.TimeoutExpired:
        raise TimedOut("Contacts did not answer. It may be showing a "
                       "permission dialog — allow it and try again.")
    if done.returncode != 0:
        message = (done.stderr or "").strip() or "Contacts refused it"
        if "-1743" in message or "not allowed" in message.lower():
            raise ContactsError(
                "macOS has not granted access to Contacts. Allow it in "
                "System Settings > Privacy & Security > Automation.")
        raise ContactsError(message.splitlines()[-1][:300])
    return done.stdout


def _clean(value):
    """One line of printable text, with none of our separators in it."""
    text = "".join(ch for ch in str(value or "")
                   if ch.isprintable() and ch not in (RS, US, GS))
    return " ".join(text.split())


def read_cards():
    """Every card, as dicts: id, first, last, org, job, company, emails,
    phones, urls. Values exactly as Contacts holds them."""
    raw = _osascript([], _READ, READ_TIMEOUT)
    cards = []
    for rec in raw.rstrip("\n").split(RS):
        if not rec.strip():
            continue
        f = rec.split(US)
        if len(f) < 9:
            continue
        split = lambda s: [v for v in s.split(GS) if v.strip()]
        cards.append({"id": f[0], "first": f[1], "last": f[2], "org": f[3],
                      "job": f[4], "company": f[5].strip() == "true",
                      "emails": split(f[6]), "phones": split(f[7]),
                      "urls": split(f[8])})
    return cards


def write_cards(ops):
    """Create or update cards. `ops` is a list of dicts: op ('create' or
    'update'), id (for update), first, last, org, job, company, emails,
    phones, urls, url_labels. Returns one result per op, in order:
    {"id": card id} or {"error": message}.

    A timeout part-way is reported per card as `timed_out`, never as a
    plain failure: Contacts can take longer than we wait and still make
    the card, and a caller told "not made" would make a second one.
    """
    results = []
    for start in range(0, len(ops), BATCH):
        chunk = ops[start:start + BATCH]
        args = []
        for op in chunk:
            if op["op"] not in ("create", "update"):
                raise ContactsError(f"unknown operation {op['op']!r}")
            if op["op"] == "update" and not op.get("id"):
                raise ContactsError("an update needs a card id")
            urls = [_clean(u) for u in op.get("urls") or []]
            labels = list(op.get("url_labels") or [])
            labels = [_clean(labels[k]) if k < len(labels) and labels[k]
                      else "homepage" for k in range(len(urls))]
            args += [op["op"], _clean(op.get("id")),
                     _clean(op.get("first")), _clean(op.get("last")),
                     _clean(op.get("org")), _clean(op.get("job")),
                     "1" if op.get("company") else "0",
                     GS.join(_clean(v) for v in op.get("emails") or []),
                     GS.join(_clean(v) for v in op.get("phones") or []),
                     GS.join(urls), GS.join(labels)]
        try:
            out = _osascript(args, _WRITE, WRITE_TIMEOUT)
        except TimedOut:
            results += [{"timed_out": True} for _ in chunk]
            continue
        got = {}
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2 and parts[0].strip().isdigit():
                got[int(parts[0])] = parts[1:]
        for k in range(len(chunk)):
            part = got.get(k)
            if not part:
                results.append({"error": "Contacts said nothing about it"})
            elif part[0] == "!":
                results.append({"error": (part[1] if len(part) > 1
                                          else "refused")[:300]})
            else:
                results.append({"id": part[0].strip()})
    return results


def backup(cards):
    """Keep what the cards held before a run that writes to them.

    Only the fields this module can change, which is also everything it
    reads: that is enough to put any value it altered back by hand. A
    vCard export would be the fuller copy, but `vcard of every person`
    times out on this book. 0600, the last KEEP_BACKUPS kept.
    """
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = os.path.join(BACKUP_DIR, f"cards-{stamp}.json")
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(cards, handle, ensure_ascii=False)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    old = sorted(n for n in os.listdir(BACKUP_DIR)
                 if n.startswith("cards-") and n.endswith(".json"))
    for name in old[:-KEEP_BACKUPS]:
        try:
            os.remove(os.path.join(BACKUP_DIR, name))
        except OSError:
            pass
    return path
