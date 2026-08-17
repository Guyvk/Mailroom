#!/usr/bin/env python3
"""Fetch new mail and rebuild the page. Meant for a scheduler.

    ./venv/bin/python refresh.py
    ./venv/bin/python refresh.py --chats     # also re-import WhatsApp

Runs fetch_mail.py then build_app.py, logging both to data/refresh.log.
Designed to be run unattended by launchd, so it is careful about the ways
an unattended run differs from one you are watching:

- `--no-auth` is always passed to fetch_mail.py. A background job must
  never open a browser for OAuth: nobody would see it, and the job would
  hang holding the lock until it was killed. If a token has expired the
  run fails loudly in the log instead, and you re-auth by hand once.

- A lock file stops two runs overlapping. A fetch can take minutes; a
  four-hourly schedule plus a slow network is enough to have two going at
  once, both writing data/.

- A failed fetch does not stop the rebuild. Accounts fetch independently
  and data/messages.json carries `complete: false` when any of them
  failed, so a partial result is still worth showing — with the page
  saying so — rather than leaving yesterday's page in place with no hint
  that anything went wrong.

- The log is trimmed, so an hourly job cannot fill the disk over a year.

Exit code is 0 only if every step succeeded, so the scheduler's own
records show failures.
"""

import argparse
import os
import subprocess
import sys
import time
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
PYTHON = os.path.join(ROOT, "venv", "bin", "python")
LOG_FILE = os.path.join(ROOT, "data", "refresh.log")
LOCK_FILE = os.path.join(ROOT, "data", "refresh.lock")

LOG_MAX_BYTES = 512 * 1024
LOCK_STALE_SECONDS = 3 * 60 * 60      # a fetch that long has hung


def log(message):
    stamp = datetime.now().astimezone().isoformat(timespec="seconds")
    line = f"{stamp}  {message}"
    print(line, flush=True)
    try:
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def trim_log():
    try:
        if os.path.getsize(LOG_FILE) <= LOG_MAX_BYTES:
            return
        with open(LOG_FILE, encoding="utf-8") as handle:
            lines = handle.readlines()
        with open(LOG_FILE, "w", encoding="utf-8") as handle:
            handle.writelines(lines[-2000:])
    except OSError:
        pass


def take_lock():
    """False if another run holds it. A stale lock is broken, not obeyed."""
    try:
        if os.path.exists(LOCK_FILE):
            age = time.time() - os.path.getmtime(LOCK_FILE)
            if age < LOCK_STALE_SECONDS:
                return False
            log(f"breaking a stale lock ({round(age / 60)} min old)")
            os.remove(LOCK_FILE)
        os.makedirs(os.path.dirname(LOCK_FILE), exist_ok=True)
        with open(LOCK_FILE, "w", encoding="utf-8") as handle:
            handle.write(str(os.getpid()))
        return True
    except OSError as exc:
        log(f"cannot take the lock: {exc}")
        return False


def release_lock():
    try:
        os.remove(LOCK_FILE)
    except OSError:
        pass


def run(label, args, timeout):
    log(f"{label}: starting")
    started = time.time()
    try:
        result = subprocess.run([PYTHON] + args, cwd=ROOT, timeout=timeout,
                                capture_output=True, text=True)
    except subprocess.TimeoutExpired:
        log(f"{label}: TIMED OUT after {timeout}s")
        return False, ""
    except OSError as exc:
        log(f"{label}: could not start: {exc}")
        return False, ""

    took = round(time.time() - started)
    tail = [ln for ln in (result.stdout or "").strip().split("\n") if ln.strip()]
    for line in tail[-12:]:
        log(f"  {line}")
    if result.returncode != 0:
        for line in (result.stderr or "").strip().split("\n")[-8:]:
            if line.strip():
                log(f"  ! {line}")
        log(f"{label}: FAILED ({took}s, exit {result.returncode})")
        return False, result.stdout or ""
    log(f"{label}: ok ({took}s)")
    return True, result.stdout or ""


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--chats", action="store_true",
                        help="also re-import WhatsApp exports")
    parser.add_argument("--skip-mail", action="store_true")
    args = parser.parse_args()

    if not take_lock():
        log("another refresh is running — skipping this one")
        return 0

    ok = True
    try:
        log("=== refresh ===")
        if not args.skip_mail:
            # Never --auth here: see the module docstring.
            fetched, _ = run("fetch mail", ["fetch_mail.py", "--no-auth"], 1800)
            ok = fetched and ok
            if not fetched:
                log("continuing to rebuild anyway; the page will show the "
                    "fetch date and whether it was complete")

        if args.chats:
            imported, _ = run("import chats", ["import_whatsapp.py"], 300)
            if imported:
                merged, _ = run("merge chats", ["merge_whatsapp.py"], 300)
                ok = merged and ok
            else:
                ok = False

        built, _ = run("build page", ["build_app.py"], 600)
        ok = built and ok
        log(f"=== done, {'ok' if ok else 'WITH FAILURES'} ===")
    finally:
        release_lock()
        trim_log()

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
