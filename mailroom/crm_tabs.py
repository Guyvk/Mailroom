"""Per-tab column maps and row classification for the CRM sheet.

Each tab is hand-maintained and has its own grammar. Nothing here assumes a
shared schema; the maps below are transcribed from the real shapes found in
raw_tabs.json.
"""

import re

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
URL_RE = re.compile(r"https?://[^\s|,;]+")
PHONE_RE = re.compile(r"(?:tel[:.]?\s*)?(\+?\d[\d\s().-]{7,}\d)")

# column index -> role. Any column not listed is "extra" and becomes unmapped.
#   company / contact  : scalar fields
#   note               : freeform, joins status_text
#   email / phone      : typed columns (still harvested from every cell)
#   tag                : the undocumented discipline tag in column 0
TAB_COLUMNS = {
    "WORK": {0: "tag", 1: "company", 2: "contact", 3: "note", 4: "note",
             5: "note", 6: "note"},
    "PR.co": {0: "tag", 1: "company", 2: "contact", 3: "note", 4: "note"},
    "Web3": {0: "tag", 1: "company", 2: "contact", 3: "email", 4: "note",
             5: "note"},
    "SK/NL": {0: "tag", 1: "company", 2: "contact", 3: "note", 4: "note",
              5: "note", 6: "note", 7: "note", 8: "email", 9: "note"},
    "PLAYLISTS": {0: "tag", 1: "company", 2: "contact", 3: "note", 4: "note",
                  5: "note", 6: "note", 7: "note", 8: "email", 9: "phone"},
}

# Rows that head a section. Detected, not listed — see classify_row.
YEAR_RE = re.compile(r"^(19|20)\d{2}$")

# Discipline inferred from the tab when column 0 carries no tag. Only tabs
# whose subject matter the data itself establishes get a value; the rest
# stay null rather than being guessed at.
TAB_DISCIPLINE = {
    "Web3": "web3",
    "Web3xMusic tools": "web3",
    "SK/NL": "music",
    "PLAYLISTS": "music",
    "DJ DTRH": "music",
    "PR.co": "pr",
    "WORK": None,
    # ReGen is a discipline, not just a tab. It was mapped to None here,
    # which left the 23 contacts sourced from that tab with no discipline
    # at all and no way to set one.
    "ReGen": "regen",
    "Teal Organisations": None,
}

TAG_DISCIPLINE = {
    "MUSIC": "music",
    "PR": "pr",
    "PR_CO": "pr_co",
}


def cells(row, width=0):
    out = [str(c).strip() for c in row]
    if width:
        out += [""] * (width - len(out))
    return out


def classify_row(row):
    """Return ('section', text, annotation) | ('year', text, None) | ('data', ...).

    A row heads a section when it has at most two non-empty cells, the first
    of which sits in column 0 or 2, and that cell reads as a label: all-caps,
    a bare year, or ending in a colon. Everything else is data — including
    bare rows in mixed case, which in this sheet are entries, not headers.
    """
    filled = [(i, c) for i, c in enumerate(cells(row)) if c]
    if not filled:
        return ("blank", None, None)
    if len(filled) > 2:
        return ("data", None, None)
    first_col, first_text = filled[0]
    if first_col not in (0, 2):
        return ("data", None, None)
    annotation = filled[1][1] if len(filled) > 1 else None
    if YEAR_RE.match(first_text):
        return ("year", first_text, annotation)
    label = (first_text.isupper() and len(first_text) > 2) or \
        first_text.endswith(":")
    if label:
        return ("section", first_text.rstrip(":").upper(), annotation)
    return ("data", None, None)


def harvest(text, into):
    """Collect emails, links and phone numbers from any cell."""
    for match in EMAIL_RE.findall(text):
        if match.lower() not in [e.lower() for e in into["email"]]:
            into["email"].append(match)
    for match in URL_RE.findall(text):
        if match not in into["links"]:
            into["links"].append(match)
    for match in PHONE_RE.findall(text):
        digits = re.sub(r"\D", "", match)
        if len(digits) >= 9 and match.strip() not in into["phone"]:
            into["phone"].append(match.strip())


def looks_like_note(text):
    """A company cell that is really a sentence of notes."""
    return len(text) > 40 or text.count(" ") >= 6
