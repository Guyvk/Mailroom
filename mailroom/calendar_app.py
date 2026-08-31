"""Put an event into Calendar.app. THE ONLY MODULE THAT WRITES A CALENDAR.

Asked for on 2026-08-31: saving an .ics and opening it was a second step
for something already decided by pressing the button.

This is a new kind of write for this project, so it is shaped like the
other two (mark_read.py, send_mail.py) rather than scattered:

  * One event, from one message, that a person pressed a button for and
    saw the fields of first. No bulk path, no scheduled path.
  * It can create an event and nothing else. There is no delete, no move,
    no edit of anything already in the calendar, and no read of your
    existing events beyond the list of calendar names.
  * The calendar is chosen by name, from the list this module reports.

**Everything crosses into AppleScript as arguments, never as script
text.** The description carries a whole email body, which is attacker-
controlled text — someone can put quotes, backslashes and `end tell` in a
message they send you. Interpolating that into a script is a command
injection with extra steps. `osascript - a b c` reads the script from
stdin and the values from argv, so the script is a constant and the
values are only ever data.
"""

import subprocess
from datetime import date, datetime, timedelta

# Listing calendars is quick. Creating an event is not always: Calendar
# can be mid-sync, and it answers when it is ready. The write gets longer
# because a timeout there is the expensive kind — see add_event.
TIMEOUT = 20
WRITE_TIMEOUT = 60

# One constant script. Values arrive in argv; nothing is formatted in.
_SCRIPT = r'''
on run argv
	set calName to item 1 of argv
	set theSummary to item 2 of argv
	set theLocation to item 3 of argv
	set theDescription to item 4 of argv
	set allDay to item 5 of argv
	set y to (item 6 of argv) as integer
	set m to (item 7 of argv) as integer
	set d to (item 8 of argv) as integer
	set sh to (item 9 of argv) as integer
	set sm to (item 10 of argv) as integer
	set spanDays to (item 11 of argv) as integer
	set eh to (item 12 of argv) as integer
	set em to (item 13 of argv) as integer

	-- day 1 first: setting the month while the day is 31 rolls the date
	-- into the next month on the way past a short one.
	set startDate to current date
	set day of startDate to 1
	set year of startDate to y
	set month of startDate to m
	set day of startDate to d
	set time of startDate to (sh * 3600) + (sm * 60)

	set endDate to startDate + (spanDays * days)
	set time of endDate to (eh * 3600) + (em * 60)

	tell application "Calendar"
		set targets to (every calendar whose name is calName)
		if (count of targets) is 0 then error "no calendar named " & calName
		tell item 1 of targets
			if allDay is "1" then
				set newEvent to make new event with properties ¬
					{summary:theSummary, start date:startDate, ¬
					 end date:endDate, allday event:true}
			else
				set newEvent to make new event with properties ¬
					{summary:theSummary, start date:startDate, ¬
					 end date:endDate}
			end if
			if theLocation is not "" then
				set location of newEvent to theLocation
			end if
			if theDescription is not "" then
				set description of newEvent to theDescription
			end if
			return uid of newEvent
		end tell
	end tell
end run
'''

_LIST_SCRIPT = 'tell application "Calendar" to get name of every calendar'


class CalendarError(RuntimeError):
    """Something the caller should show the reader, verbatim."""


class TimedOut(CalendarError):
    """Calendar did not answer. Separate because after a write it means
    something different from every other failure: the event may well have
    been created, and saying "not added" would be a lie that leads to a
    duplicate the next time the button is pressed."""


def _osascript(args, script, timeout=TIMEOUT):
    try:
        done = subprocess.run(["osascript", "-"] + list(args),
                              input=script, capture_output=True, text=True,
                              timeout=timeout)
    except FileNotFoundError:
        raise CalendarError("osascript is missing — this needs macOS")
    except subprocess.TimeoutExpired:
        raise TimedOut(
            "Calendar did not answer. It may be showing a permission "
            "dialog — allow it and press the button again.")
    if done.returncode != 0:
        message = (done.stderr or "").strip() or "Calendar refused it"
        if "-1743" in message or "not allowed" in message.lower():
            raise CalendarError(
                "macOS has not granted access to Calendar. Allow it in "
                "System Settings > Privacy & Security > Automation.")
        raise CalendarError(message.splitlines()[-1][:300])
    return done.stdout.strip()


def calendars():
    """Every calendar you could file this in, by name.

    Duplicates are real — two accounts can both have a "MEETINGS" — and
    are left in rather than collapsed, because collapsing them would make
    the picker lie about which one an event went to. The first match by
    name is what gets written; that is a known limitation, not a bug to
    fix silently.
    """
    raw = _osascript([], _LIST_SCRIPT)
    names, seen = [], set()
    for name in [part.strip() for part in raw.split(",")]:
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    return names


def _as_time(text, fallback=(0, 0)):
    text = (text or "").strip()
    if not text:
        return fallback
    hour, _, minute = text.partition(":")
    try:
        return int(hour), int(minute or 0)
    except ValueError:
        raise CalendarError(f"{text!r} is not a time of the form HH:MM")


def add_event(fields, calendar_name):
    """Create one event. Returns Calendar's own id for it.

    An end at or before the start means the event runs past midnight,
    which is what "10pm - 5am" says. A date with no time becomes a
    whole-day entry rather than a guessed hour.
    """
    if not calendar_name:
        raise CalendarError("no calendar chosen")
    when = str(fields.get("date") or "").strip()
    try:
        day = date.fromisoformat(when)
    except ValueError:
        raise CalendarError(
            f"{when or 'no date'} is not a date of the form YYYY-MM-DD")

    start = str(fields.get("start") or "").strip()
    all_day = "0" if start else "1"
    if start:
        start_h, start_m = _as_time(start)
        end = str(fields.get("end") or "").strip()
        if end:
            end_h, end_m = _as_time(end)
        else:
            end_h, end_m = (start_h + 2) % 24, start_m
        crosses = (end_h, end_m) <= (start_h, start_m)
        span = 1 if crosses else 0
    else:
        start_h = start_m = 0
        end_h, end_m = 0, 0
        span = 1                       # a whole day ends on the next one

    args = [calendar_name,
            str(fields.get("title") or "Event"),
            str(fields.get("location") or ""),
            str(fields.get("notes") or ""),
            all_day,
            str(day.year), str(day.month), str(day.day),
            str(start_h), str(start_m), str(span), str(end_h), str(end_m)]
    try:
        uid = _osascript(args, _SCRIPT, timeout=WRITE_TIMEOUT)
    except TimedOut:
        # The event is very likely there. It was seen once: Calendar took
        # longer than the timeout, the caller was told it failed, and a
        # second press left two. Say what is actually known.
        raise CalendarError(
            "Calendar did not answer in time — but it may have made the "
            "event anyway. Look in Calendar before adding it again.")
    if not uid:
        raise CalendarError("Calendar created nothing and said nothing")
    return uid
