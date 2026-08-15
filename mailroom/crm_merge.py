"""Deduplicate CRM records into one set of people.

Deliberately conservative. A wrong merge silently fuses two people and may
never be noticed; a missed merge is visible and fixable. So:

  - merge on email, on exact normalised company name, or on full contact
    name plus company
  - never on a first name alone, and never on a single-token name
  - near misses are reported as candidates rather than merged

Nothing here reads or branches on `stage`.
"""

import re
from collections import defaultdict

LEGAL_SUFFIXES = {
    "bv", "b.v", "nv", "inc", "inc.", "ltd", "ltd.", "llc", "gmbh", "sa",
    "lda", "corp", "co", "company", "group", "holding", "labs", "studio",
}

# Style variation the sheet actually contains: PR.co vs PR_co.
PUNCT_RE = re.compile(r"[^\w\s]+")
WS_RE = re.compile(r"\s+")


# Domain endings the sheet writes inconsistently: "Allfeat.com" vs "Allfeat",
# "supercollector.xyz" vs "Super Collector".
TLD_SUFFIXES = {"com", "io", "xyz", "net", "org", "app", "fm", "life", "nl",
                "de", "pt", "co", "stream", "tickets"}


def norm_company(name):
    if not name:
        return None
    text = PUNCT_RE.sub(" ", name.lower())
    tokens = [t for t in WS_RE.split(text) if t and t not in LEGAL_SUFFIXES]
    # Only a trailing domain ending is dropped, and only when something
    # remains — "Fizzbake.com" and "Fizzbake" are one company.
    if len(tokens) > 1 and tokens[-1] in TLD_SUFFIXES:
        tokens = tokens[:-1]
    return "".join(tokens) or None


def norm_person(name):
    if not name:
        return None
    text = PUNCT_RE.sub(" ", name.lower())
    tokens = [t for t in WS_RE.split(text) if t]
    return " ".join(tokens) or None


def is_full_name(name):
    """Two or more tokens. 'Chris' and 'Jan' must never key a merge."""
    normalised = norm_person(name)
    return bool(normalised) and len(normalised.split()) >= 2


class Union:
    def __init__(self, n):
        self.parent = list(range(n))

    def find(self, i):
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)
            return True
        return False


def names_compatible(a, b):
    """Can these two contact names be the same person?

    Returns (compatible, strength). Two different full names at the same
    company are two different people — Mike Walsh and Svet both work at
    Serenade, and merging them would be exactly the silent fusion we must
    avoid. A bare first name matching the first token of a full name at the
    same company is allowed but marked weak, for review.
    """
    na, nb = norm_person(a), norm_person(b)
    if not na or not nb:
        return True, "strong"          # one side unnamed: company match stands
    if na == nb:
        return True, "strong"
    ta, tb = na.split(), nb.split()
    if len(ta) == 1 or len(tb) == 1:
        return (ta[0] == tb[0]), "weak"
    return False, None


def build_keys(record):
    """The identity keys a record claims, each tagged with why."""
    keys = []
    for email in record.get("email", []):
        keys.append(("email", email.lower().strip()))
    company = norm_company(record.get("company"))
    contact = record.get("contact_name")
    if company:
        keys.append(("company", company))
    if company and is_full_name(contact):
        keys.append(("person+company", f"{norm_person(contact)}|{company}"))
    return keys


def dedupe(records):
    """Merge records into people. Returns (merged, merge_log, candidates)."""
    union = Union(len(records))
    key_owner = defaultdict(list)
    for index, record in enumerate(records):
        for kind, key in build_keys(record):
            key_owner[(kind, key)].append(index)

    reasons = defaultdict(list)
    blocked = []
    for (kind, key), members in key_owner.items():
        if len(members) < 2:
            continue
        for position, first in enumerate(members):
            for other in members[position + 1:]:
                strength = "strong"
                if kind == "company":
                    # Company alone must never fuse two named people.
                    ok, strength = names_compatible(
                        records[first].get("contact_name"),
                        records[other].get("contact_name"))
                    if not ok:
                        blocked.append({
                            "company": records[first].get("company"),
                            "rows": [
                                {"ref": _ref(records[first]),
                                 "company": records[first].get("company"),
                                 "contact_name": records[first].get("contact_name")},
                                {"ref": _ref(records[other]),
                                 "company": records[other].get("company"),
                                 "contact_name": records[other].get("contact_name")},
                            ],
                            "why": "same company, different people",
                        })
                        continue
                union.union(first, other)
                reasons[union.find(first)].append(
                    {"reason": kind, "key": key, "strength": strength,
                     "rows": [_ref(records[first]), _ref(records[other])]})

    settled = defaultdict(list)
    for root, entries in reasons.items():
        settled[union.find(root)].extend(entries)
    reasons = settled

    clusters = defaultdict(list)
    for index in range(len(records)):
        clusters[union.find(index)].append(index)

    merged, log = [], []
    for root, members in sorted(clusters.items()):
        group = [records[i] for i in members]
        record = _combine(group)
        merged.append(record)
        if len(group) > 1:
            log.append({
                "contact_name": record["contact_name"],
                "company": record["company"],
                "sources": record["sources"],
                "reasons": _dedupe_reasons(reasons.get(root, [])),
                "conflicts": record["conflicts"],
                "originals": group,
            })

    return (merged, log,
            _candidates(records, union) + blocked
            + _same_name_candidates(records, union))


def _ref(record):
    return f"{record['source_tab']}:{record['source_row']}"


def _dedupe_reasons(reasons):
    seen, out = set(), []
    for reason in reasons:
        key = (reason["reason"], reason["key"])
        if key not in seen:
            seen.add(key)
            out.append(reason)
    return out


def _first_non_null(values):
    for value in values:
        if value:
            return value
    return None


def _combine(group):
    """Union list fields, keep every scalar variant, flag disagreements."""
    def variants(field):
        seen, out = set(), []
        for record in group:
            value = record.get(field)
            if value and value not in seen:
                seen.add(value)
                out.append(value)
        return out

    def union_list(field):
        seen, out = set(), []
        for record in group:
            for value in record.get(field, []):
                key = value.lower().strip() if isinstance(value, str) else value
                if key not in seen:
                    seen.add(key)
                    out.append(value)
        return out

    companies = variants("company")
    contacts = variants("contact_name")
    disciplines = variants("discipline")
    stages = variants("stage")

    conflicts = []
    for field, values in (("company", companies), ("contact_name", contacts),
                          ("discipline", disciplines), ("stage", stages)):
        if len(values) > 1:
            conflicts.append({"field": field, "values": values})

    status_parts = []
    for record in group:
        if record.get("status_text"):
            status_parts.append(
                f"[{record['source_tab']}:{record['source_row']}] "
                f"{record['status_text']}")

    confidence = "high"
    order = {"low": 0, "medium": 1, "high": 2}
    for record in group:
        if order[record["parse_confidence"]] < order[confidence]:
            confidence = record["parse_confidence"]

    return {
        "contact_name": _first_non_null(contacts),
        "contact_name_variants": contacts,
        "company": _first_non_null(companies),
        "company_variants": companies,
        "discipline": _first_non_null(disciplines),
        "discipline_variants": disciplines,
        "stage": _first_non_null(stages),
        "stage_variants": stages,
        "email": union_list("email"),
        "phone": union_list("phone"),
        "links": union_list("links"),
        "status_text": "\n".join(status_parts),
        "dates_mentioned": [d for r in group for d in r.get("dates_mentioned", [])],
        "sources": [{"source_tab": r["source_tab"], "source_row": r["source_row"]}
                    for r in group],
        "unmapped_cells": union_list("unmapped_cells"),
        "parse_confidence": confidence,
        "merged_from": len(group),
        "conflicts": conflicts,
    }


def _same_name_candidates(records, union):
    """Identical full names that did not merge, usually because the company
    string differs ("GUTS Ticketing" vs "GUTS"). Surfaced, never merged —
    merging on a name alone is exactly what we refuse to do."""
    by_name = defaultdict(list)
    for index, record in enumerate(records):
        name = record.get("contact_name")
        if is_full_name(name):
            by_name[norm_person(name)].append(index)

    out = []
    for name, members in by_name.items():
        roots = {union.find(m) for m in members}
        if len(members) > 1 and len(roots) > 1:
            out.append({
                "why": "same full name, different company string",
                "company": name,
                "rows": [{"ref": _ref(records[m]),
                          "company": records[m].get("company"),
                          "contact_name": records[m].get("contact_name")}
                         for m in members],
            })
    return out


def _candidates(records, union):
    """Near misses: same first company token, but not merged.

    Reported so a missed merge is visible, never acted on automatically.
    """
    by_token = defaultdict(list)
    for index, record in enumerate(records):
        company = norm_company(record.get("company"))
        if company and len(company) >= 4:
            by_token[company[:5]].append(index)

    out = []
    for token, members in by_token.items():
        roots = {union.find(m) for m in members}
        if len(members) > 1 and len(roots) > 1:
            out.append({
                "shared_prefix": token,
                "rows": [{"ref": _ref(records[m]),
                          "company": records[m].get("company"),
                          "contact_name": records[m].get("contact_name")}
                         for m in members],
            })
    return out
