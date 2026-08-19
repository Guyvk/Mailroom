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
        # A message sent from one of your accounts to another is both.
        directions = {o["direction"] for o in occurrences}
        out["is_self_mail"] = len(directions) > 1

        if "inbox" in directions:
            # It arrived somewhere, so it is inbox mail — whatever the copy
            # that won on richness happened to be. Without this, mail you
            # send to another of your own addresses is filed as `sent` and
            # vanishes from the digest, because the surviving record is
            # whichever copy had the fuller body and a Sent copy usually
            # does. The message is really there; only the label was wrong.
            out["direction"] = "inbox"
            inbox_seen = [o for o in occurrences if o["direction"] == "inbox"]
            # Unread everywhere it ARRIVED. Counting the Sent copy here
            # would mark every self-addressed message read on arrival: a
            # copy in your own Sent folder is read by definition.
            out["unread"] = all(o["unread"] for o in inbox_seen)
        else:
            out["unread"] = all(o["unread"] for o in occurrences)
        merged.append(out)

    merged.sort(key=lambda r: r["date"] or "", reverse=True)
    return merged


def _richness(rec):
    """Prefer the copy with the most usable content."""
    return (len(rec.get("body_text") or ""), len(rec.get("body_raw") or ""),
            len(rec.get("subject") or ""))
