#!/usr/bin/env python3
"""Parse WhatsApp chat exports.

An export is a .zip holding one `_chat.txt`. Lines look like:

    [30/01/2024, 12:54:13] Jonathan Oudekerk: hoi hoe is het ?

Day-first, which matters: 03/07 is 3 July, not 7 March. WhatsApp writes
the format of the exporting phone's locale, so a US-locale phone would
produce month-first and every date here would be wrong. `ambiguous_dates`
reports whether a file could be read either way, so the caller can say so
rather than quietly getting it backwards.

Message content is read but never written to disk by this module. It is
returned to the caller, which keeps the only durable copy inside the
original .zip.

Not parsed as messages, deliberately:
  - the end-to-end-encryption notice WhatsApp puts at the top
  - "<Media omitted>" / "image omitted" placeholders, counted separately
  - system lines with no speaker (joins, leaves, name changes)
"""

import io
import os
import re
import zipfile
from collections import Counter, defaultdict
from datetime import datetime

# The most an export may be for the CRM to take it. A text-only export is
# a few hundred KB; one with media is larger but not this large. Lives here
# because both the endpoint that enforces it and the page that warns about
# it need the same number, and two copies of a limit drift.
MAX_EXPORT_BYTES = 64 * 1024 * 1024

# [30/01/2024, 12:54:13] Speaker: text
LINE_RE = re.compile(
    r"^\[(?P<d>\d{1,2})/(?P<m>\d{1,2})/(?P<y>\d{2,4}),\s+"
    r"(?P<time>\d{1,2}:\d{2}(?::\d{2})?)\s*(?: |\s)?(?P<ampm>[AaPp]\.?[Mm]\.?)?\]\s*"
    r"(?P<rest>.*)$")

SPEAKER_RE = re.compile(r"^(?P<who>[^:]{1,60}?):\s?(?P<text>.*)$", re.S)

# Invisible marks WhatsApp sprinkles through the file.
INVISIBLE = dict.fromkeys(map(ord, "‎‏‪‬ "), None)

MEDIA_RE = re.compile(
    r"<attached:|image omitted|video omitted|audio omitted|sticker omitted|"
    r"document omitted|GIF omitted|Contact card omitted|<Media omitted>",
    re.I)

SYSTEM_RE = re.compile(
    r"end-to-end encrypted|created group|added you|changed the subject|"
    r"changed this group's icon|joined using this group's invite link|"
    r"left$|removed |changed their phone number|"
    r"Missed voice call|Missed video call|"
    r"messages and calls are end-to-end encrypted", re.I)

URL_RE = re.compile(r"https?://([^\s/]+)", re.I)

# A phone number as WhatsApp writes an unknown participant.
PHONE_RE = re.compile(r"^\+[\d\s\-()]{7,}$")


def _clean(text):
    return (text or "").translate(INVISIBLE)


def chat_files(folder):
    """Every export in `folder`, newest first."""
    out = []
    for name in os.listdir(folder):
        if name.lower().endswith(".zip") and "chat" in name.lower():
            out.append(os.path.join(folder, name))
    out.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return out


def chat_title(path):
    """"WhatsApp Chat - Jane Bloggs.zip" -> "Jane Bloggs"."""
    stem = os.path.splitext(os.path.basename(path))[0]
    stem = re.sub(r"^WhatsApp Chat(?:\s*[-–])?\s*", "", stem, flags=re.I)
    # Trailing " 2" on a re-export is not part of the name.
    stem = re.sub(r"\s+\d+$", "", stem)
    return stem.strip() or os.path.basename(path)


def read_export(path):
    """Return the raw text of the _chat.txt inside a .zip, or None."""
    try:
        with zipfile.ZipFile(path) as bundle:
            names = [n for n in bundle.namelist()
                     if n.lower().endswith(".txt")
                     and not n.startswith("__MACOSX")]
            if not names:
                return None
            # `_chat.txt` when present, else the largest .txt.
            pick = next((n for n in names if n.endswith("_chat.txt")), None)
            if not pick:
                pick = max(names, key=lambda n: bundle.getinfo(n).file_size)
            with bundle.open(pick) as handle:
                return io.TextIOWrapper(handle, encoding="utf-8",
                                        errors="replace").read()
    except (zipfile.BadZipFile, OSError, KeyError):
        return None


def parse(text):
    """Split an export into messages and counters.

    Returns a dict. `messages` is a list of
    {when: datetime, who: str, text: str}; media and system lines are
    counted rather than kept, because neither carries anything the CRM
    wants and both would dominate the volume.
    """
    messages = []
    media = 0
    system = 0
    domains = Counter()
    ambiguous = True          # until a day > 12 proves the order
    day_first_proven = False

    current = None
    for raw in _clean(text).splitlines():
        match = LINE_RE.match(raw)
        if not match:
            # Continuation of the previous message.
            if current is not None and raw.strip():
                current["text"] += "\n" + raw.rstrip()
            continue

        rest = match.group("rest").strip()
        day, month = int(match.group("d")), int(match.group("m"))
        if day > 12:
            day_first_proven = True
        if month > 12:
            ambiguous = False          # only month-first could explain it

        speaker = SPEAKER_RE.match(rest)
        if not speaker:
            system += 1
            current = None
            continue

        who = speaker.group("who").strip()
        body = speaker.group("text").strip()

        if SYSTEM_RE.search(body) and len(body) > 40:
            system += 1
            current = None
            continue
        if MEDIA_RE.search(body):
            media += 1
            current = None
            continue

        year = int(match.group("y"))
        if year < 100:
            year += 2000
        time_part = match.group("time")
        hour, minute = (int(x) for x in time_part.split(":")[:2])
        ampm = (match.group("ampm") or "").lower().replace(".", "")
        if ampm == "pm" and hour < 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0
        try:
            when = datetime(year, month, day, hour, minute)
        except ValueError:
            system += 1
            current = None
            continue

        for host in URL_RE.findall(body):
            domains[host.lower().lstrip("www.")] += 1

        current = {"when": when, "who": who, "text": body}
        messages.append(current)

    return {
        "messages": messages,
        "media": media,
        "system": system,
        "domains": domains,
        # Day-first is assumed. Flagged when nothing in the file proves it.
        "dates_unambiguous": day_first_proven or not ambiguous,
    }


def speakers(messages):
    return Counter(m["who"] for m in messages)


def profile_facts(parsed, own_names):
    """Everything the CRM can learn without reading a single message.

    `own_names` is the set of speaker labels that are me. Whoever is left
    is the counterpart. Group chats have several.
    """
    messages = parsed["messages"]
    if not messages:
        return None

    counts = speakers(messages)
    mine = {w for w in counts if w.lower() in own_names}
    theirs = [w for w in counts if w not in mine]

    first, last = messages[0]["when"], messages[-1]["when"]
    span_days = max(1, (last - first).days)

    # Who opens a conversation, counting a gap of 12h+ as a fresh start.
    openers = Counter()
    previous = None
    for message in messages:
        if previous is None or (message["when"] - previous).total_seconds() > 43200:
            openers[message["who"]] += 1
        previous = message["when"]

    # Median reply latency, my message -> their next message.
    gaps = []
    for earlier, later in zip(messages, messages[1:]):
        if earlier["who"] in mine and later["who"] not in mine:
            delta = (later["when"] - earlier["when"]).total_seconds()
            if 0 < delta < 604800:
                gaps.append(delta)
    gaps.sort()
    median_reply = gaps[len(gaps) // 2] if gaps else None

    by_year = Counter(m["when"].year for m in messages)
    phones = [w for w in theirs if PHONE_RE.match(w)]

    return {
        "messages_total": len(messages),
        "messages_from_them": sum(counts[w] for w in theirs),
        "messages_from_me": sum(counts[w] for w in mine),
        "media_shared": parsed["media"],
        "first": first.date().isoformat(),
        "last": last.date().isoformat(),
        "span_days": span_days,
        "per_month": round(len(messages) / max(1, span_days / 30.0), 1),
        "they_open": sum(openers[w] for w in theirs),
        "i_open": sum(openers[w] for w in mine),
        "median_reply_minutes": (round(median_reply / 60) if median_reply
                                 else None),
        "busiest_year": by_year.most_common(1)[0][0] if by_year else None,
        "link_domains": [d for d, _ in parsed["domains"].most_common(6)],
        "participants": theirs,
        "phones": phones,
        "is_group": len(theirs) > 1,
        "dates_unambiguous": parsed["dates_unambiguous"],
    }


def transcript(messages, limit_chars=60000, tail=True):
    """A flat transcript for summarisation.

    Trimmed from the front by default: the recent end of a years-long chat
    says more about who someone is now than its opening does.
    """
    lines = [f"{m['when']:%Y-%m-%d} {m['who']}: {m['text']}" for m in messages]
    text = "\n".join(lines)
    if len(text) <= limit_chars:
        return text, False
    return (text[-limit_chars:] if tail else text[:limit_chars]), True
