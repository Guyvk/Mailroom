#!/usr/bin/env python3
"""Stage 2: resolve merged CRM records to real addresses.

Reads contacts_merged.json and correspondents.json. Optionally reads the
copied Envelope Index (read-only) for per-message dates, used only as
supporting evidence.

Design stance: an unresolved record beats a guessed one. A wrong address
silently puts the wrong history in front of the user later, and they may
never notice. So nothing is auto-accepted below `high`, a bare first name
with competitors is never auto-accepted at all, and every candidate
considered is kept — including the near-misses.

Two paths, chosen per record and reported:
  person        — display-name matching is meaningful
  organisation  — domain matching is meaningful, personal names are not
"""

import json
import os
import re
import sqlite3
import sys
import unicodedata
from collections import defaultdict
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
MERGED_FILE = os.path.join(ROOT, "contacts_merged.json")
CORRESPONDENTS_FILE = os.path.join(ROOT, "correspondents.json")
MATCHES_FILE = os.path.join(ROOT, "crm_matches.json")
REVIEW_FILE = os.path.join(ROOT, "review_queue.md")

# Accounts whose traffic supports a discipline. Supporting evidence only:
# this can raise confidence between competing candidates, never create a
# match on its own.
DISCIPLINE_ACCOUNTS = {
    "music": {"spacekadettinspace@gmail.com", "guy@spacekadett.de",
              "recordsoforigin@gmail.com"},
    "pr": {"guy@pr.co", "press@smartlabel.media"},
    "pr_co": {"guy@pr.co", "press@smartlabel.media"},
}

GENERIC_DOMAINS = {
    "gmail.com", "googlemail.com", "hotmail.com", "outlook.com", "yahoo.com",
    "icloud.com", "me.com", "live.com", "protonmail.com", "proton.me",
    "gmx.net", "web.de", "aol.com", "mac.com", "msn.com",
}

ORG_WORDS = {"bar", "cafe", "café", "club", "hotel", "restaurant", "studio",
             "radio", "festival", "collective", "records", "venue", "crew",
             "where", "group", "agency", "shop", "company"}

STRENGTH = {"none": 0, "low": 1, "medium": 2, "high": 3}
BAND = ["none", "low", "medium", "high"]


def strip_accents(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text)
                   if not unicodedata.combining(c))


def norm_name(text):
    if not text:
        return ""
    text = strip_accents(text).lower()
    text = re.sub(r"[^\w\s]", " ", text)
    return " ".join(text.split())


def company_token(name):
    """Lowercase alphanumeric form of a company name, for domain testing."""
    if not name:
        return ""
    return re.sub(r"[^a-z0-9]", "", strip_accents(name).lower())


def looks_like_person(name):
    """Conservative: a plausible personal name, not a venue or a sentence."""
    if not name:
        return False
    normalised = norm_name(name)
    tokens = normalised.split()
    if not 1 <= len(tokens) <= 4:
        return False
    if any(t in ORG_WORDS for t in tokens):
        return False
    if re.search(r"\d", normalised):
        return False
    if "/" in name or " or " in normalised:
        return False              # "Chad or Carolien", "Mark / Magik Bear"
    return True


def raise_band(confidence, steps=1):
    return BAND[min(len(BAND) - 1, STRENGTH[confidence] + steps)]


class Index:
    def __init__(self, correspondents):
        self.all = correspondents
        self.by_email = {c["email"]: c for c in correspondents}
        self.by_name = defaultdict(list)
        self.by_first = defaultdict(list)
        self.by_domain_token = defaultdict(list)
        for entry in correspondents:
            if entry.get("is_own_address"):
                continue
            for display in entry["display_names"]:
                normalised = norm_name(display["name"])
                if not normalised:
                    continue
                self.by_name[normalised].append(entry)
                tokens = normalised.split()
                if tokens:
                    self.by_first[tokens[0]].append(entry)
            root = entry["domain"].rsplit(".", 2)[0] if "." in entry["domain"] \
                else entry["domain"]
            self.by_domain_token[company_token(entry["domain"])].append(entry)
            self.by_domain_token[company_token(root)].append(entry)

    def by_company_domain(self, company):
        token = company_token(company)
        if len(token) < 4:
            return []
        hits = []
        seen = set()
        for key, entries in self.by_domain_token.items():
            if token and (token == key or token in key):
                for entry in entries:
                    if entry["domain"] in GENERIC_DOMAINS:
                        continue
                    if entry["email"] not in seen:
                        seen.add(entry["email"])
                        hits.append(entry)
        return hits


def load_message_dates(db_path, emails):
    """Per-message dates for candidate addresses only. Read-only."""
    if not db_path or not os.path.exists(db_path):
        return {}
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    wanted = {e.lower() for e in emails}
    ids = {}
    for rowid, address in conn.execute("SELECT ROWID, address FROM addresses"):
        if address and address.strip().lower() in wanted:
            ids[rowid] = address.strip().lower()
    if not ids:
        return {}
    dates = defaultdict(list)
    for rowid, sender, date_sent in conn.execute(
            "SELECT ROWID, sender, date_sent FROM messages"):
        if sender in ids and date_sent:
            dates[ids[sender]].append(date_sent)
    for message, address_id in conn.execute(
            "SELECT message, address FROM recipients"):
        if address_id in ids:
            row = conn.execute(
                "SELECT date_sent FROM messages WHERE ROWID=?",
                (message,)).fetchone()
            if row and row[0]:
                dates[ids[address_id]].append(row[0])
    conn.close()
    return dates


def date_evidence(record, entry, message_dates):
    """Supporting evidence only. Most CRM dates carry no year, so this
    matches on day-and-month across any year, and says so plainly."""
    out = []
    stamps = message_dates.get(entry["email"], [])
    if not stamps:
        return out
    seen = {(datetime.fromtimestamp(s, timezone.utc).month,
             datetime.fromtimestamp(s, timezone.utc).day,
             datetime.fromtimestamp(s, timezone.utc).year) for s in stamps}
    for mention in record.get("dates_mentioned", []):
        raw = mention["raw_text"]
        parsed = mention.get("parsed_iso_or_null")
        if parsed:
            target = datetime.fromisoformat(parsed)
            for month, day, year in seen:
                if (month, day, year) == (target.month, target.day, target.year):
                    out.append(f"has mail dated exactly {parsed}, "
                               f"matching the note \"{raw}\"")
                    break
            continue
        numbers = re.findall(r"\d{1,2}", raw)
        if len(numbers) >= 2:
            day, month = int(numbers[0]), int(numbers[1])
            years = sorted({y for m, d, y in seen if m == month and d == day})
            if years:
                out.append(
                    f"has mail on {day}/{month} in {', '.join(map(str, years))} "
                    f"— the note says \"{raw}\" but carries no year")
    return out


def summarise(entry):
    return {
        "email": entry["email"],
        "message_count": entry["message_count"],
        "first_seen": (entry["first_seen_iso"] or "")[:10],
        "last_seen": (entry["last_seen_iso"] or "")[:10],
        "accounts": entry["accounts"],
        "display_names": [d["name"] for d in entry["display_names"][:4]],
        "direction_counts": entry["direction_counts"],
        "co_recipient_count": entry.get("co_recipient_count", 0),
    }


def match_record(record, index, message_dates):
    names = [n for n in record.get("contact_name_variants", []) if n]
    company = record.get("company")
    discipline = record.get("discipline")
    is_person = any(looks_like_person(n) for n in names)
    path = "person" if is_person else ("organisation" if company else "none")

    candidates = {}

    def add(entry, confidence, evidence):
        existing = candidates.get(entry["email"])
        if existing:
            existing["evidence"].append(evidence)
            if STRENGTH[confidence] > STRENGTH[existing["confidence"]]:
                existing["confidence"] = confidence
        else:
            candidates[entry["email"]] = {
                **summarise(entry), "confidence": confidence,
                "evidence": [evidence]}

    # 1. explicit address on the record
    for email in record.get("email", []):
        entry = index.by_email.get(email.lower().strip())
        if entry:
            add(entry, "high",
                f"the CRM row already carries this address, and it appears in "
                f"the mail index with {entry['message_count']} messages")
            candidates[entry["email"]]["explicit"] = True
        else:
            candidates.setdefault(email.lower().strip(), {
                "email": email.lower().strip(), "message_count": 0,
                "first_seen": "", "last_seen": "", "accounts": [],
                "display_names": [], "direction_counts": {},
                "co_recipient_count": 0, "confidence": "high",
                "explicit": True,
                "evidence": ["the CRM row carries this address; it does not "
                             "appear in the mail index at all"]})

    domain_hits = index.by_company_domain(company) if company else []

    if path == "person":
        for name in names:
            normalised = norm_name(name)
            if not normalised:
                continue
            exact = index.by_name.get(normalised, [])
            tokens = normalised.split()
            full = len(tokens) >= 2

            for entry in exact:
                if full:
                    confidence = "high" if len(exact) == 1 else "medium"
                    add(entry, confidence,
                        f"display name \"{name}\" matches exactly"
                        + ("" if len(exact) == 1
                           else f", but {len(exact)} addresses share that name"))
                else:
                    add(entry, "low",
                        f"display name matches the single name \"{name}\"")

            # first name + company domain
            if tokens:
                first = tokens[0]
                for entry in index.by_first.get(first, []):
                    if entry in domain_hits:
                        add(entry, "medium",
                            f"first name \"{first}\" matches a display name and "
                            f"the company \"{company}\" appears in the domain "
                            f"{entry['domain']}")

            # bare first name, nothing else
            if not full and not exact:
                pool = index.by_first.get(normalised, [])
                if len(pool) == 1:
                    add(pool[0], "low",
                        f"\"{name}\" is the only correspondent in the whole "
                        f"index whose display name starts with that first name")
                elif pool:
                    for entry in pool[:8]:
                        add(entry, "low",
                            f"first name \"{name}\" matches {len(pool)} "
                            f"correspondents — never auto-accepted")

        for entry in domain_hits:
            add(entry, "low",
                f"company \"{company}\" appears in the domain "
                f"{entry['domain']}, but the name was not confirmed")

    elif path == "organisation":
        for entry in domain_hits:
            confidence = "high" if len(domain_hits) == 1 else "medium"
            add(entry, confidence,
                f"organisation record: \"{company}\" appears in the domain "
                f"{entry['domain']}"
                + ("" if len(domain_hits) == 1
                   else f", one of {len(domain_hits)} addresses at that domain"))
        # An org name used as a display name (e.g. a venue mailbox).
        for name in ([company] if company else []):
            for entry in index.by_name.get(norm_name(name), []):
                add(entry, "medium",
                    f"organisation name \"{name}\" is used as a display name "
                    f"on this address")

    # discipline as a disambiguator, never as a matcher
    expected = DISCIPLINE_ACCOUNTS.get(discipline or "")
    if expected and len(candidates) > 1:
        for candidate in candidates.values():
            if candidate["confidence"] == "none":
                continue
            overlap = expected.intersection(candidate["accounts"])
            if overlap:
                before = candidate["confidence"]
                # Never promote a bare-first-name match to auto-acceptable.
                bare = any("never auto-accepted" in e
                           for e in candidate["evidence"])
                # Supporting evidence only: it can separate competing
                # candidates but must never lift one into the auto-acceptable
                # band on its own.
                if not bare and STRENGTH[before] < STRENGTH["medium"]:
                    candidate["confidence"] = raise_band(before)
                candidate["evidence"].append(
                    f"supporting: this is a {discipline} record and the mail "
                    f"went through {', '.join(sorted(overlap))}"
                    + ("" if bare else f" (confidence {before} → "
                       f"{candidate['confidence']})"))

    for candidate in candidates.values():
        extra = date_evidence(record, candidate, message_dates)
        candidate["evidence"].extend(extra)

    ranked = sorted(candidates.values(),
                    key=lambda c: (-STRENGTH[c["confidence"]],
                                   -c["message_count"]))
    best = ranked[0]["confidence"] if ranked else "none"

    # Auto-acceptable only when a single high candidate stands alone.
    explicit = [c for c in ranked if c.get("explicit")]
    highs = [c for c in ranked if c["confidence"] == "high"]
    if len(explicit) == 1:
        # The row already told us the address; nothing inferred outranks that.
        resolved = explicit[0]["email"]
    else:
        resolved = highs[0]["email"] if len(highs) == 1 else None

    return {
        "contact_name": record.get("contact_name"),
        "company": record.get("company"),
        "discipline": discipline,
        "stage": record.get("stage"),
        "sources": record.get("sources"),
        "status_text": record.get("status_text"),
        "crm_email": record.get("email", []),
        "path": path,
        "confidence": best,
        "resolved_email": resolved,
        "competing_candidates": len(ranked),
        "candidates": ranked,
    }


def main():
    sys.stdout.reconfigure(line_buffering=True)
    db_path = sys.argv[1] if len(sys.argv) > 1 else None

    with open(MERGED_FILE) as f:
        merged = json.load(f)["records"]
    with open(CORRESPONDENTS_FILE) as f:
        correspondents = json.load(f)["correspondents"]

    index = Index(correspondents)

    first_pass = [match_record(r, index, {}) for r in merged]
    wanted = {c["email"] for m in first_pass for c in m["candidates"]}
    message_dates = load_message_dates(db_path, wanted)
    results = [match_record(r, index, message_dates) for r in merged]

    with open(MATCHES_FILE, "w") as f:
        json.dump({
            "built_at": datetime.now(timezone.utc).isoformat(),
            "input_records": len(merged),
            "index_size": len(correspondents),
            "matches": results,
        }, f, indent=2, ensure_ascii=False)
    os.chmod(MATCHES_FILE, 0o600)

    write_review(results)
    report(results)


def write_review(results):
    queue = [r for r in results if r["confidence"] in ("medium", "low")]

    def decidability(match):
        return (match["competing_candidates"],
                -STRENGTH[match["confidence"]],
                -max((c["message_count"] for c in match["candidates"]),
                     default=0))

    queue.sort(key=decidability)

    lines = ["# Review queue", "",
             f"{len(queue)} records need a decision. Sorted easiest first: "
             "fewest candidates and strongest evidence at the top.", "",
             "For each, either pick an address or mark it unresolved. "
             "Leaving one unresolved is always safe.", "", "---", ""]

    for number, match in enumerate(queue, 1):
        title = match["contact_name"] or match["company"] or "(unnamed)"
        lines.append(f"## {number}. {title}")
        bits = []
        if match["company"]:
            bits.append(f"**{match['company']}**")
        if match["discipline"]:
            bits.append(f"discipline `{match['discipline']}`")
        bits.append(f"path `{match['path']}`")
        bits.append(f"{match['competing_candidates']} candidate(s)")
        lines.append(" · ".join(bits))
        refs = ", ".join(f"{s['source_tab']}:{s['source_row']}"
                         for s in match["sources"])
        lines.append(f"*from {refs}*")
        lines.append("")
        if match["status_text"]:
            note = match["status_text"].replace("\n", " ")
            lines.append(f"> {note[:300]}")
            lines.append("")
        for candidate in match["candidates"]:
            lines.append(f"- **`{candidate['email']}`** — "
                         f"{candidate['confidence'].upper()}")
            names = ", ".join(candidate["display_names"]) or "no display name"
            span = (f"{candidate['first_seen']} → {candidate['last_seen']}"
                    if candidate["first_seen"] else "no dates")
            lines.append(f"  - {candidate['message_count']} messages, {span}")
            lines.append(f"  - seen as: {names}")
            if candidate["accounts"]:
                lines.append(f"  - via: {', '.join(candidate['accounts'])}")
            for evidence in candidate["evidence"]:
                lines.append(f"  - {evidence}")
        lines.append("")

    with open(REVIEW_FILE, "w") as f:
        f.write("\n".join(lines))
    os.chmod(REVIEW_FILE, 0o600)


def report(results):
    from collections import Counter
    counts = Counter(r["confidence"] for r in results)
    total = len(results)
    print("\n" + "=" * 70)
    print("MATCH RESULTS")
    print("=" * 70)
    for band in ("high", "medium", "low", "none"):
        n = counts.get(band, 0)
        print(f"  {band:<8} {n:>4}   {n / total * 100:5.1f}%")
    resolvable = sum(1 for r in results if r["resolved_email"])
    print(f"\n  auto-resolvable (single high candidate)  {resolvable} "
          f"({resolvable / total * 100:.1f}%)")
    print(f"  in review queue (medium + low)           "
          f"{counts.get('medium', 0) + counts.get('low', 0)}")
    print(f"  unresolved (none)                        {counts.get('none', 0)}")

    print("\n  by path:")
    for path, group in _group(results, lambda r: r["path"]):
        print(f"    {path:<14} {len(group):>4}  " + _bands(group))

    print("\n  by discipline:")
    for value, group in _group(results, lambda r: r["discipline"] or "(none)"):
        print(f"    {value:<14} {len(group):>4}  " + _bands(group))

    print("\n  by source tab:")
    tabs = defaultdict(list)
    for match in results:
        for source in match["sources"]:
            tabs[source["source_tab"]].append(match)
    for tab, group in sorted(tabs.items(), key=lambda kv: -len(kv[1])):
        print(f"    {tab:<20} {len(group):>4}  " + _bands(group))


def _group(results, key):
    buckets = defaultdict(list)
    for match in results:
        buckets[key(match)].append(match)
    return sorted(buckets.items(), key=lambda kv: -len(kv[1]))


def _bands(group):
    from collections import Counter
    counts = Counter(r["confidence"] for r in group)
    return " ".join(f"{band}={counts.get(band, 0)}"
                    for band in ("high", "medium", "low", "none"))


if __name__ == "__main__":
    main()
