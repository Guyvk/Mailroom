"""Merge per-account records into one deduplicated dataset."""

from collections import defaultdict


def dedupe(all_records):
    """Collapse on Message-ID, keeping one record per unique message.

    Mail you sent from one of your addresses to another legitimately appears
    in several accounts. The surviving record keeps the richest body and
    records every (account, direction) it was seen in, so nothing is lost.
    """
    by_id = {}
    seen_in = defaultdict(list)

    for rec in all_records:
        mid = rec["message_id"]
        seen_in[mid].append({
            "account_key": rec["account_key"],
            "direction": rec["direction"],
            "source_id": rec["source_id"],
            "unread": rec["unread"],
        })
        existing = by_id.get(mid)
        if existing is None or _richness(rec) > _richness(existing):
            by_id[mid] = rec

    merged = []
    for mid, rec in by_id.items():
        out = dict(rec)
        occurrences = seen_in[mid]
        out["seen_in"] = occurrences
        out["duplicate_count"] = len(occurrences)
        # A message is unread only if unread everywhere it was found.
        out["unread"] = all(o["unread"] for o in occurrences)
        # A message sent from one of your accounts to another is both.
        directions = {o["direction"] for o in occurrences}
        out["is_self_mail"] = len(directions) > 1
        merged.append(out)

    merged.sort(key=lambda r: r["date"] or "", reverse=True)
    return merged


def _richness(rec):
    """Prefer the copy with the most usable content."""
    return (len(rec.get("body_text") or ""), len(rec.get("body_raw") or ""),
            len(rec.get("subject") or ""))
