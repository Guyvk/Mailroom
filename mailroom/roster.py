#!/usr/bin/env python3
"""Add an account to accounts.yaml, from the page.

"Adding a fifth account is a change to this file only" has been true since
the roster existed. This makes it a change to a form instead, without
making it a change to anything else: the entry written here is exactly the
entry someone would have typed, and `config.load_roster()` is still what
reads it.

What this must never do, and what the checks below are for:

- **No credentials in the roster.** `config.load_roster()` rejects the file
  outright if a credential-shaped key appears in an entry, so a mistake
  here would not quietly weaken the rule — it would break every script at
  once. `mailroom/envfile.py` is where a password goes, and the two are
  kept apart on purpose.
- **The key is used to build filenames and environment variable names.**
  `token_<key>.json`, `data/<key>_*.json`, `MAILROOM_IMAP_<KEY>_HOST`. A
  key with a dot, a slash or a space in it would produce a path or a
  variable name nobody intended, so the allowed shape is narrow and
  checked before anything is written.
- **The file is edited, not regenerated.** Round-tripping through
  `yaml.safe_dump` would drop every comment in it, and those comments are
  the documentation for the fields. The entry is appended as text.

The write is verified before it is kept: the file is re-parsed through
`config.load_roster()`, and if that raises for any reason the original
file is put back. A roster that will not parse stops the fetcher, the
digest and the endpoint together, so it is worth the extra read.
"""

import os
import re
import shutil
import tempfile

from . import config

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Narrow on purpose: this becomes part of a filename and of an environment
# variable name. Lowercase so the derived MAILROOM_IMAP_<KEY>_* is
# predictable, and no leading digit so it is a valid identifier fragment.
KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,30}$")

ADDRESS_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

ROUTES = ("gmail", "imap")

# Anything that would end an entry early or smuggle YAML into it. Values
# are quoted on the way out, but a value containing a quote or a newline is
# a caller doing something other than naming a mailbox.
BAD_VALUE_RE = re.compile(r"[\r\n\"'#]")


class RosterError(Exception):
    pass


def suggest_key(address, existing=()):
    """A key derived from an address, unique against what is already there.

    The reader can override it; this exists so they usually do not have to.
    """
    local = (address or "").split("@")[0].lower()
    base = re.sub(r"[^a-z0-9_]+", "_", local).strip("_") or "account"
    if not re.match(r"^[a-z]", base):
        base = f"a{base}"
    base = base[:24]
    if base not in existing:
        return base
    for n in range(2, 100):
        candidate = f"{base}{n}"
        if candidate not in existing:
            return candidate
    raise RosterError("could not derive a free account key")


def _validate(entry, existing_keys):
    key = (entry.get("key") or "").strip().lower()
    address = (entry.get("address") or "").strip()
    route = (entry.get("route") or "").strip().lower()
    label = (entry.get("label") or "").strip()
    host = (entry.get("host") or "").strip()
    port = entry.get("port")

    if not KEY_RE.match(key):
        raise RosterError(
            f"{key!r} is not a usable account key. Lowercase letters, digits "
            "and underscores, starting with a letter — it becomes part of "
            "token_<key>.json and of the MAILROOM_IMAP_<KEY>_* variable "
            "names.")
    if key in existing_keys:
        raise RosterError(f"there is already an account called {key!r}")
    if not ADDRESS_RE.match(address):
        raise RosterError(f"{address!r} does not look like an address")
    if route not in ROUTES:
        raise RosterError(f"route must be one of {', '.join(ROUTES)}")
    if not label:
        label = address
    for name, value in (("address", address), ("label", label),
                        ("host", host)):
        if value and BAD_VALUE_RE.search(value):
            raise RosterError(f"{name} cannot contain quotes, # or a newline")

    # The rule from CLAUDE.md, enforced here as well as in load_roster.
    # Failing at the point of writing names the mistake; failing at load
    # time breaks every script at once and names only the file.
    leaked = config.SECRET_KEYS & {k.lower() for k in entry}
    if leaked:
        raise RosterError(
            f"{sorted(leaked)} must not go in accounts.yaml — credentials "
            "belong in .env. Add the account first, then fill in its "
            "password.")

    if port not in (None, ""):
        try:
            port = int(port)
        except (TypeError, ValueError):
            raise RosterError(f"port must be a number, not {port!r}")
        if not 1 <= port <= 65535:
            raise RosterError("port must be between 1 and 65535")
    else:
        port = None

    return {"key": key, "address": address, "route": route, "label": label,
            "host": host or None, "port": port}


def _render(entry):
    """The entry as YAML text, shaped like the ones already in the file."""
    lines = [f"  - key: {entry['key']}",
             f"    address: {entry['address']}",
             f"    route: {entry['route']}",
             f"    label: \"{entry['label']}\""]
    if entry["route"] == "imap":
        # Written even when empty, because an operator reading this file
        # should see the shape of what is missing. null is what the existing
        # IMAP entries carry when the host lives in .env instead.
        lines.append(f"    host: {entry['host'] or 'null'}")
        lines.append(f"    port: {entry['port'] or 993}")
    return "\n".join(lines)


def add_account(entry, path=None):
    """Append one account to the roster. Returns the stored entry.

    Verified by re-parsing, and rolled back if the result does not load.
    """
    path = path or config._find_roster()
    if not path.endswith((".yaml", ".yml")):
        raise RosterError(
            f"{os.path.basename(path)} is not YAML — add the account by hand")

    existing = {a["key"] for a in config.load_roster()}
    stored = _validate(entry, existing)

    with open(path, encoding="utf-8") as handle:
        original = handle.read()

    if not re.search(r"^accounts:", original, re.M):
        raise RosterError(f"{os.path.basename(path)} has no accounts: block")

    updated = original.rstrip("\n") + "\n\n" + _render(stored) + "\n"

    backup = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=os.path.dirname(path) or ".",
        prefix=".accounts.", suffix=".bak", delete=False)
    backup.write(original)
    backup.close()

    try:
        _write(path, updated)
        # The check that makes this safe to do from a form: the roster is
        # read by the fetcher, the digest and the endpoint, and one that
        # will not parse stops all three.
        after = {a["key"] for a in config.load_roster()}
        if stored["key"] not in after:
            raise RosterError("the account did not appear after writing")
    except Exception:
        shutil.copyfile(backup.name, path)
        raise
    finally:
        try:
            os.unlink(backup.name)
        except OSError:
            pass

    return stored


def _write(path, text):
    directory = os.path.dirname(path) or "."
    handle = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=directory, prefix=".accounts.",
        suffix=".tmp", delete=False)
    try:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
        handle.close()
        os.replace(handle.name, path)
    except BaseException:
        handle.close()
        try:
            os.unlink(handle.name)
        except OSError:
            pass
        raise
