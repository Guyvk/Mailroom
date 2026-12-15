"""Per-account message cache.

Keyed by account + direction + the route's stable per-message id, so a re-run
only fetches what it has not already seen.
"""

import hashlib
import json
import os
import tempfile

from . import normalize

from .config import CACHE_DIR


def _path(account_key, direction):
    return os.path.join(CACHE_DIR, f"{account_key}_{direction}.json")


def fingerprint(account, sent_ids, inbox_ids, unread_ids):
    """What an account's fetch depends on, small enough to keep.

    The same fingerprint as last time means the same messages with the same
    read flags, so there is nothing to load, merge or write. Ids are hashed
    in order, because the order decides what the limits cut off.
    """
    def digest(ids):
        joined = "\n".join(str(i) for i in ids)
        return hashlib.sha256(joined.encode()).hexdigest()

    inbox = set(inbox_ids)
    return {
        "schema_version": normalize.SCHEMA_VERSION,
        "account": digest(f"{k}={account.get(k)}" for k in (
            "key", "address", "label", "route", "inbox_days", "sent_limit",
            "sent_folder")),
        "sent": digest(sent_ids),
        "inbox": digest(inbox_ids),
        "unread": digest(sorted(i for i in unread_ids if i in inbox)),
    }


def load(account_key, direction):
    """Return {source_id: record}. A corrupt cache is discarded, not fatal."""
    path = _path(account_key, direction)
    if not os.path.exists(path):
        return {}
    try:
        with open(path) as f:
            data = json.load(f)
        records = data.get("records", {})
        # Records written by an older schema are dropped rather than served.
        # Without this, adding a field means every cached message silently
        # lacks it until someone remembers --clear-cache, and the gap shows
        # up as a classification bug months later.
        return {k: v for k, v in records.items()
                if v.get("schema_version") == normalize.SCHEMA_VERSION}
    except (json.JSONDecodeError, OSError):
        return {}


def save(account_key, direction, records):
    os.makedirs(CACHE_DIR, exist_ok=True)
    path = _path(account_key, direction)
    payload = {"account_key": account_key, "direction": direction,
               "records": records}
    # Write via temp file so an interrupted run cannot truncate a good cache.
    fd, tmp = tempfile.mkstemp(dir=CACHE_DIR, suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            # ASCII on purpose: one emoji in a file makes Python hold the
            # whole text at four bytes a character while parsing it.
            json.dump(payload, f)
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
