#!/usr/bin/env python3
"""Reading an event out of a mail, and writing a file a calendar accepts.

    ./venv/bin/python test_calendar.py

Two things are being pinned here.

**The parsing**, because it is rules and rules misread dates. Every case
below is a shape that actually turns up in invitations: a day written
before its month and after it, a year left off, a party that runs past
midnight, a European date written with slashes.

**The escaping and the redaction**, because an .ics is not a local file.
Calendar syncs to iCloud and to Google, so anything in DESCRIPTION is on
its way off the machine and gets the same pass the outbound routes get.

Fixtures only — never real mail pasted into a test file.
"""

import sys
from datetime import date, datetime

sys.path.insert(0, __file__.rsplit("/", 1)[0])
from mailroom import calendar_event as cal              # noqa: E402

failures = []


def check(got, want, label):
    if got == want:
        print("  ok   " + label)
    else:
        print("  FAIL " + label)
        print(f"         got:  {got!r}")
        print(f"         want: {want!r}")
        failures.append(label)


AUG = date(2026, 8, 31)

print("dates, in the shapes invitations actually use")
for text, want, label in [
    ("on Saturday, September 12, and", "2026-09-12", "Month Day"),
    ("Saturday 12th September at ours", "2026-09-12", "Day-th Month"),
    ("see you 12 September 2026", "2026-09-12", "Day Month Year"),
    ("starts 2026-09-12 sharp", "2026-09-12", "ISO"),
    ("on 12/09/2026", "2026-09-12", "day-first slashes"),
    ("Sept 12", "2026-09-12", "abbreviated month"),
]:
    check(str(cal.find_date(text, AUG)), want, label)

check(str(cal.find_date("party on 3 January", AUG)), "2027-01-03",
      "a January date in an August mail is next year, not this one")
check(cal.find_date("no date in here at all", AUG), None,
      "no date found is None, not a guess")
check(cal.find_date("costs 45 and 99 euros", AUG), None,
      "bare numbers are not dates")

print("times")
check(cal.find_times("10pm - 5am (doors close at 2am)"), ("22:00", "05:00"),
      "a pm-am range crossing midnight")
check(cal.find_times("22:00 - 05:00"), ("22:00", "05:00"), "24-hour range")
check(cal.find_times("from 9.30pm until 2am"), ("21:30", "02:00"),
      "half past, with a word for the dash")
check(cal.find_times("doors at 21:00"), ("21:00", None),
      "a single time gives a start and no end")
check(cal.find_times("Entrance: 13 EUR before midnight"), (None, None),
      "a price is not a time")

print("where")
check(cal.find_location("Location: Fabrica Braco de Prata"),
      "Fabrica Braco de Prata", "a labelled location")
check(cal.find_location("gather at our beloved *Fabrica Braco de Prata* !"),
      "Fabrica Braco de Prata", "the venue the message emphasised")
check(cal.find_location("we will meet somewhere nice"), "",
      "nothing plainly stated is left blank, not guessed")

print("the notes are redacted — a calendar entry syncs off this machine")
message = {"subject": "Party", "date": "2026-08-31T10:00:00+00:00",
           "from": [{"name": "Them", "email": "them@example.com"}],
           "body_text": "Doors 10pm.\nwachtwoord: hunter2playtime\n"
                        "See https://example.com/policy"}
fields = cal.extract(message)
check("hunter2playtime" not in fields["notes"], True,
      "a labelled password does not reach the notes")
check("[REDACTED:" in fields["notes"], True, "and is marked as removed")
check("https://example.com/policy" in fields["notes"], True,
      "the links in the message are kept")
check(message["body_text"].count("hunter2playtime"), 1,
      "the archive record itself is not touched")

print("the file")
built = cal.build_ics({"title": "Beija Flor", "date": "2026-09-12",
                       "start": "22:00", "end": "05:00",
                       "location": "Fabrica; Braco, de Prata",
                       "notes": "line one\nline two",
                       "message_id": "abc@example.com"},
                      now=datetime(2026, 8, 31, 12, 0, 0))
check("\r\n" in built, True, "lines end CRLF, as the format requires")
check("DTSTART:20260912T220000" in built, True, "start")
check("DTEND:20260913T050000" in built, True,
      "an end before its start runs past midnight, to the next day")
check("UID:abc@example.com@mailroom" in built, True,
      "the uid is the message, so pressing twice updates one entry")
check("LOCATION:Fabrica\; Braco\\, de Prata" in built, True,
      "semicolons and commas are escaped, not left to split the field")
check("line one\\nline two" in built, True, "newlines are escaped")

allday = cal.build_ics({"title": "No time given", "date": "2026-09-12",
                        "message_id": "x"},
                       now=datetime(2026, 8, 31, 12, 0, 0))
check("DTSTART;VALUE=DATE:20260912" in allday, True,
      "no time makes a whole-day entry rather than a guessed hour")
check("DTEND;VALUE=DATE:20260913" in allday, True, "and ends the next day")

check(max(len(line.encode("utf-8"))
          for line in cal.build_ics(
              {"title": "T", "date": "2026-09-12", "message_id": "x",
               "notes": "Fabrica Braco de Prata " * 40},
              now=datetime(2026, 8, 31)).split("\r\n")) <= 75, True,
      "long lines are folded under 75 octets, counted as bytes")

for bad, label in [("", "no date"), ("next tuesday", "not a date")]:
    try:
        cal.build_ics({"title": "x", "date": bad})
        check(False, True, f"{label} is refused")
    except ValueError:
        check(True, True, f"{label} is refused")

print("the prompt — the third thing that sends mail off this machine")
secret = {"subject": "Party", "date": "2026-08-31T10:00:00+00:00",
          "from": [{"name": "Them", "email": "them@example.com"}],
          "body_text": "Doors 10pm.\nwachtwoord: hunter2playtime\n"
                       "api key: sk-ant-abcdefghijklmnopqrstuvwxyz012345"}
prompt, tally = cal.build_prompt(secret)
check("hunter2playtime" not in prompt, True,
      "a password never reaches the prompt — redaction is inside "
      "build_prompt, so no caller can skip it")
check("sk-ant-abcdefghijklmnopqrstuvwxyz012345" not in prompt, True,
      "nor does a key")
check("[REDACTED:" in prompt, True, "and the model is told one was removed")
check(bool(tally), True, "the tally says what went")
check(secret["body_text"].count("hunter2playtime"), 1,
      "the archive record itself is untouched")
check(cal.MODEL, "claude-sonnet-5", "the model asked for")

print("what comes back from the model is checked, not trusted")
check(cal._valid_date("2026-09-12"), "2026-09-12", "a real date passes")
for bad in ("next tuesday", "2026-13-45", "", None, "12/09/2026"):
    check(cal._valid_date(bad), "", f"{bad!r} is not accepted as a date")
check(cal._valid_time("22:00"), "22:00", "a real time passes")
check(cal._valid_time("9:05"), "09:05", "and is normalised")
for bad in ("25:00", "22:99", "later", "", None):
    check(cal._valid_time(bad), "", f"{bad!r} is not accepted as a time")

if failures:
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1)
print("\ncalendar: all checks passed")
