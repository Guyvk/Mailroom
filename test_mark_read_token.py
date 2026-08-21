#!/usr/bin/env python3
"""Checks for the write-token handling in mailroom/mark_read.py.

No network, no credentials, no mailbox. Every token here is a fixture the
test writes; the real ones are never read.

These exist because two mark-read failures were reported as the wrong
problem: a dropped connection to Google came back as "the saved permission
is no longer valid", and a token being rewritten by a concurrent request
came back as "no write token, or it predates sending". Both sent someone
off to re-authorise a grant that was perfectly good.

    ./venv/bin/python test_mark_read_token.py
"""

import json
import os
import shutil
import sys
import tempfile
import threading

from google.auth.exceptions import RefreshError

from mailroom import mark_read

failures = []


def check(name, got, want):
    if got != want:
        failures.append(f"{name}\n    got:  {got!r}\n    want: {want!r}")


folder = tempfile.mkdtemp(prefix="mailroom-token-test-")
mark_read.ROOT = folder


def write(key, scopes):
    path = mark_read.write_token_path(key)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump({"scopes": scopes, "token": "x"}, handle)
    return path


# --- why a token cannot be used, in one word -----------------------------

check("a token that is not there is missing",
      mark_read.token_state("absent"), "missing")

write("full", list(mark_read.WRITE_SCOPES))
check("a fully scoped token is ok", mark_read.token_state("full"), "ok")
check("and has_write_token agrees", mark_read.has_write_token("full"), True)

write("old", ["https://www.googleapis.com/auth/gmail.modify"])
check("a token minted before send is under-scoped",
      mark_read.token_state("old"), "under-scoped")

# The case that was reported as "no write token": a file caught mid-write.
partial = mark_read.write_token_path("partial")
with open(partial, "w", encoding="utf-8") as handle:
    handle.write('{"scopes": ["https://www.googlea')
check("a half-written token is unreadable, not missing",
      mark_read.token_state("partial"), "unreadable")
check("and unreadable is still not usable",
      mark_read.has_write_token("partial"), False)


# --- the file is replaced whole, never truncated in place ----------------

class FakeCreds:
    def __init__(self, payload):
        self.payload = payload

    def to_json(self):
        return self.payload


target = os.path.join(folder, "token_write_atomic.json")
mark_read.write_token(target, FakeCreds(json.dumps({"scopes": ["a"]})))
check("the token is written", os.path.exists(target), True)
check("with owner-only permissions",
      oct(os.stat(target).st_mode & 0o777), "0o600")
check("and nothing is left beside it",
      [n for n in os.listdir(folder) if n.endswith(".part")], [])

# A reader never sees a partial file: every observation during a rewrite is
# one complete version or the other, because the swap is a rename.
seen = []
stop = threading.Event()


def reader():
    while not stop.is_set():
        try:
            with open(target, encoding="utf-8") as handle:
                seen.append(json.load(handle)["scopes"][0])
        except (OSError, ValueError, KeyError, IndexError) as exc:
            seen.append(f"PARTIAL:{type(exc).__name__}")


watcher = threading.Thread(target=reader, daemon=True)
watcher.start()
for _ in range(60):
    mark_read.write_token(target,
                          FakeCreds(json.dumps({"scopes": ["b" * 400]})))
    mark_read.write_token(target, FakeCreds(json.dumps({"scopes": ["a"]})))
stop.set()
watcher.join(timeout=5)
check("no reader ever saw a half-written token",
      sorted({s for s in seen if str(s).startswith("PARTIAL")}), [])


# A failed write leaves the previous token in place and no debris.
class Exploding:
    def to_json(self):
        raise RuntimeError("boom")


before = open(target, encoding="utf-8").read()
try:
    mark_read.write_token(target, Exploding())
except RuntimeError:
    pass
check("a failed write leaves the old token untouched",
      open(target, encoding="utf-8").read(), before)
check("and leaves no partial file behind",
      [n for n in os.listdir(folder) if n.endswith(".part")], [])


# --- a dropped connection is retried; a rejected grant is not ------------

class Creds:
    def __init__(self, errors):
        self.errors = list(errors)
        self.attempts = 0

    def refresh(self, request):
        self.attempts += 1
        if self.errors:
            raise self.errors.pop(0)


creds = Creds([ConnectionError("aborted")])
mark_read.refresh(creds)
check("a dropped connection is retried and succeeds", creds.attempts, 2)

creds = Creds([RefreshError("invalid_grant")])
try:
    mark_read.refresh(creds)
    outcome = "no error"
except RefreshError:
    outcome = "RefreshError"
check("a rejected grant is raised, not retried", outcome, "RefreshError")
check("and it was only tried once", creds.attempts, 1)

creds = Creds([ConnectionError("a"), ConnectionError("b")])
try:
    mark_read.refresh(creds)
    outcome = "no error"
except ConnectionError:
    outcome = "ConnectionError"
check("a connection that never comes back still raises",
      outcome, "ConnectionError")
check("after the full number of attempts", creds.attempts, 2)

shutil.rmtree(folder, ignore_errors=True)

if failures:
    print(f"{len(failures)} check(s) failed:\n")
    for failure in failures:
        print(f"  {failure}\n")
    sys.exit(1)
print("all write-token checks passed")
