"""Per-account message cache.

Keyed by account + direction + the route's stable per-message id, so a re-run
only fetches what it has not already seen.
"""

import json
import os
import tempfile

from . import normalize

from .config import CACHE_DIR


def _path(account_key, direction):
    return os.path.join(CACHE_DIR, f"{account_key}_{direction}.json")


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
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
