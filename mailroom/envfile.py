#!/usr/bin/env python3
"""Read and update .env without a text editor.

CLAUDE.md is unambiguous that credentials live in .env and nowhere else,
and that accounts.yaml is rejected if one appears in it. Nothing here
changes that: this is a careful editor for the same file, so the
credentials tab in the page can fill it in. The file stays the only place
a password is written, and stays gitignored and mode 600.

Three rules the rest of the project depends on:

- **A value is never handed back.** `status()` reports whether a key is
  set and how long it is, and that is all. The page needs to know what is
  missing, not what the password is, and a route that could read a
  password back is a route that can leak one.
- **The file is edited, not rewritten.** Comments, ordering, blank lines
  and every key this module has no opinion about survive verbatim. The
  file is hand-written and hand-read; rewriting it from a dict would throw
  away the comments that explain it.
- **Written whole, then renamed.** A crash mid-write leaves the old file,
  not half of one — the same reason store.export_json() does it that way.
  The temporary file is created 0600 before anything is written into it,
  so the secret is never briefly world-readable.
"""

import os
import re
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_FILE = os.path.join(ROOT, ".env")

# What a key has to look like to be accepted from a request. Deliberately
# strict: the page names the variable it is filling in, and anything that
# is not a plain environment-variable name is a caller doing something
# other than what this is for.
KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")

# Values that would not survive the round trip through a shell-style .env
# file. A newline would split one assignment into two lines, the second of
# which is whatever the reader makes of it.
BAD_VALUE_RE = re.compile(r"[\r\n\x00]")

# Keys whose value is a secret. Everything else (host, port) is
# configuration and can be shown in the page so it is editable.
SECRET_RE = re.compile(r"PASSWORD|SECRET|TOKEN|API_KEY|KEY$")


class EnvError(Exception):
    pass


def _path(path):
    """Resolve the file to work on, at call time rather than import time.

    `path=ENV_FILE` as a default argument would bind the value when this
    module is first imported, which makes ENV_FILE look overridable and
    silently is not: a test that points it at a scratch file would write
    into the real .env instead. Which is exactly what happened.
    """
    return path or ENV_FILE


def is_secret(key):
    return bool(SECRET_RE.search(key))


def read(path=None):
    """Every assignment in the file, as a plain dict.

    Internal. Callers outside this module get status(), not this — the
    difference is the whole point.
    """
    path = _path(path)
    values = {}
    if not os.path.exists(path):
        return values
    with open(path, encoding="utf-8") as handle:
        for raw in handle:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def status(keys, path=None):
    """For each key: is it set, and how long is it — never what it is.

    Non-secret keys carry their value, because the page has to be able to
    show you the host you typed and let you change it. Secrets carry a
    length instead, which is enough to tell "I pasted it" from "I pasted
    half of it" without putting the password on the page.
    """
    values = read(_path(path))
    out = {}
    for key in keys:
        value = values.get(key, "")
        entry = {"set": bool(value), "secret": is_secret(key)}
        if entry["secret"]:
            entry["length"] = len(value)
        else:
            entry["value"] = value
        out[key] = entry
    return out


def _format(key, value):
    """One assignment line.

    Quoted only when the value has leading or trailing space that would
    otherwise be eaten by the reader in mailroom/config.py, which strips
    both. A value that needs quotes is rare; one that silently loses a
    trailing space is a login failure nobody can explain.
    """
    if value != value.strip():
        return f'{key}="{value}"'
    return f"{key}={value}"


def update(changes, path=None):
    """Set or remove keys, leaving the rest of the file exactly as it was.

    `changes` maps key -> value. A value of None removes the assignment.
    An empty string is a real value and is written: "set this to nothing"
    and "stop setting this" are different intentions and the caller has to
    say which one it means.

    Returns the list of keys that actually changed, so the caller can say
    what it did without repeating the values back.
    """
    path = _path(path)
    for key, value in changes.items():
        if not KEY_RE.match(key or ""):
            raise EnvError(f"not an environment variable name: {key!r}")
        if value is not None and BAD_VALUE_RE.search(value):
            raise EnvError(f"{key}: a value cannot contain a newline")

    existing = read(path)
    touched = [k for k, v in changes.items()
               if (v is None and k in existing)
               or (v is not None and existing.get(k) != v)]
    if not touched:
        return []

    lines = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().splitlines()

    seen = set()
    out = []
    for raw in lines:
        stripped = raw.strip()
        key = stripped.partition("=")[0].strip() if (
            stripped and not stripped.startswith("#") and "=" in stripped
        ) else None
        if key is None or key not in changes:
            out.append(raw)
            continue
        seen.add(key)
        value = changes[key]
        if value is None:
            continue          # removing the key removes its line
        out.append(_format(key, value))

    # Keys the file did not have yet, appended under a heading so a
    # hand-edited file does not slowly turn into an unlabelled list.
    added = [k for k in changes
             if k not in seen and changes[k] is not None]
    if added:
        if out and out[-1].strip():
            out.append("")
        out.append("# Written by the credentials tab in the Mailroom page.")
        for key in added:
            out.append(_format(key, changes[key]))

    _write(path, "\n".join(out).rstrip("\n") + "\n")
    return touched


def _write(path, text):
    """Atomic, 0600, in the same directory so the rename cannot cross a
    filesystem boundary and silently become a copy."""
    directory = os.path.dirname(path) or "."
    handle = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=directory, prefix=".env.", suffix=".tmp",
        delete=False)
    try:
        os.chmod(handle.name, 0o600)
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
    os.chmod(path, 0o600)
