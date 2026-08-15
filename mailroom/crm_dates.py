"""Date extraction for hand-written CRM notes, Dutch and English.

Parsing policy — deliberately conservative:

A raw date string is only converted to ISO when BOTH hold:
  1. the year is explicit ("31/10/24", "17 sept 2024"), and
  2. the day/month order is unambiguous — either a component exceeds 12,
     or the month is written as a name.

Everything else keeps parsed_iso = null with raw_text intact. That leaves
most of this sheet unparsed, which is correct: "1/2/25" could be 1 February
or January 2nd, "17 sept" has no year, and "begin nov" is a vague intention.
A wrong date silently corrupts a follow-up schedule; a null one does not.
"""

import re

MONTHS = {
    # English
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11,
    "dec": 12, "december": 12,
    # Dutch
    "januari": 1, "februari": 2, "maart": 3, "mrt": 3, "maa": 3,
    "mei": 5, "juni": 6, "juli": 7, "augustus": 8, "aug.": 8,
    "okt": 10, "oktober": 10, "dec.": 12,
}

MONTH_ALT = "|".join(sorted(MONTHS, key=len, reverse=True))

# "31/10", "8/11", "1/2/25", "22-10-2024"
NUMERIC_RE = re.compile(r"\b(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?\b")
# "17 sept", "3 december 2024", "26 Aug"
DAY_MONTH_RE = re.compile(
    rf"\b(\d{{1,2}})\s*(?:e|de|th|st|nd|rd)?\s+({MONTH_ALT})\b\.?\s*(\d{{4}})?",
    re.I)
# "begin nov", "eind maart", "medio dec" — intentions, never parsed
VAGUE_RE = re.compile(
    rf"\b(begin|eind|einde|half|medio|mid|early|late|end of)\s+({MONTH_ALT})\b",
    re.I)

KIND_PATTERNS = [
    ("sent", re.compile(
        r"\b(sent|send|sending|emailed|e-mailed|mailed|gestuurd|verstuurd|"
        r"gemaild|proposal sent|shared|afgeleverd|applied)\b", re.I)),
    ("followup", re.compile(
        r"\b(fu|f/u|follow[\s-]?up|opvolgen|reminder|reach out|rechecked|"
        r"check in|checking in|again|terugkomen|na)\b", re.I)),
    ("meeting", re.compile(
        r"\b(meeting|meet|call|talk|talking|convo|conversation|afspreken|"
        r"afspraak|gesprek|koffie|coffee|borrel|intro|gathering)\b", re.I)),
]


def _kind_for(text, span):
    """Classify by the words leading up to the date, then the whole cell."""
    start, end = span
    lead = text[max(0, start - 40):start]
    for kind, pattern in KIND_PATTERNS:
        if pattern.search(lead):
            return kind
    for kind, pattern in KIND_PATTERNS:
        if pattern.search(text):
            return kind
    return "unknown"


def _iso(year, month, day):
    try:
        from datetime import date
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def _expand_year(value):
    year = int(value)
    if year < 100:
        year += 2000
    return year


def find_dates(text):
    """Return [{raw_text, parsed_iso_or_null, kind}] for one cell of notes."""
    if not text:
        return []
    found = []
    claimed = []

    def overlaps(span):
        return any(not (span[1] <= s or span[0] >= e) for s, e in claimed)

    # Vague first, so "begin nov" is never mined for a bare month later.
    for match in VAGUE_RE.finditer(text):
        claimed.append(match.span())
        found.append({"raw_text": match.group(0).strip(),
                      "parsed_iso_or_null": None,
                      "kind": _kind_for(text, match.span())})

    for match in DAY_MONTH_RE.finditer(text):
        if overlaps(match.span()):
            continue
        claimed.append(match.span())
        day = int(match.group(1))
        month = MONTHS[match.group(2).lower().rstrip(".")]
        year = match.group(3)
        # Month is named, so order is unambiguous; only the year can block us.
        iso = _iso(_expand_year(year), month, day) if year else None
        found.append({"raw_text": match.group(0).strip(),
                      "parsed_iso_or_null": iso,
                      "kind": _kind_for(text, match.span())})

    for match in NUMERIC_RE.finditer(text):
        if overlaps(match.span()):
            continue
        claimed.append(match.span())
        first, second, year = match.group(1), match.group(2), match.group(3)
        iso = None
        if year:
            a, b = int(first), int(second)
            if a > 12 and b <= 12:          # unambiguous: DD/MM
                iso = _iso(_expand_year(year), b, a)
            elif b > 12 and a <= 12:        # unambiguous: MM/DD
                iso = _iso(_expand_year(year), a, b)
            # both <= 12 -> genuinely ambiguous, stays null
        found.append({"raw_text": match.group(0).strip(),
                      "parsed_iso_or_null": iso,
                      "kind": _kind_for(text, match.span())})

    found.sort(key=lambda d: text.find(d["raw_text"]))
    return found
