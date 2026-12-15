#!/usr/bin/env python3
"""Fetch new mail and rebuild the page. Meant for a scheduler.

    ./venv/bin/python refresh.py
    ./venv/bin/python refresh.py --chats     # also re-import WhatsApp

Runs fetch_mail.py, then build_app.py, then backup.py, logging all three
to data/refresh.log.
Designed to be run unattended by launchd, so it is careful about the ways
an unattended run differs from one you are watching:

- `--no-auth` is always passed to fetch_mail.py. A background job must
  never open a browser for OAuth: nobody would see it, and the job would
  hang holding the lock until it was killed. If a token has expired the
  run fails loudly in the log instead, and you re-auth by hand once.

- A lock file stops two runs overlapping. A fetch can take minutes; a
  fifteen-minute schedule plus a slow network, or Fetch new mail pressed
  mid-run, is enough to have two going at once, both writing data/.

- A failed fetch does not stop the rebuild. Accounts fetch independently
  and data/messages.json carries `complete: false` when any of them
  failed, so a partial result is still worth showing — with the page
  saying so — rather than leaving yesterday's page in place with no hint
  that anything went wrong.

- The log is trimmed, so an hourly job cannot fill the disk over a year.

- The backup has its own pace, at most one every BACKUP_EVERY_SECONDS,
  however often the mail is fetched. backup.py keeps the last 14 of each
  kind, so one per fetch would leave three and a half hours of history
  where there used to be days.

- The backup runs last, on a finished state. The 122 MB archive is only
  re-sealed when a fetch actually brought something in; a run that just
  rebuilt the page backs up the CRM alone, which is small.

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

BACKUP_STAMP = os.path.join(ROOT, "data", ".refresh-backup.stamp")
BACKUP_EVERY_SECONDS = 4 * 60 * 60
ARCHIVE = os.path.join(ROOT, "data", "messages.json")
# Carries the archive's mtime at the last backup that included it.
ARCHIVE_STAMP = os.path.join(ROOT, "data", ".archive-backup.stamp")
NOTHING_NEW = "NOTHING NEW"           # fetch_mail.NOTHING_NEW starts so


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


def backup_due():
    """True when the last attempt is BACKUP_EVERY_SECONDS old, or unknown.

    A stamp from the future (the clock was moved) counts as due: an extra
    backup is cheap and a silent stop is not.
    """
    try:
        age = time.time() - os.path.getmtime(BACKUP_STAMP)
    except OSError:
        return True
    # A minute's slack, or a run starting seconds early waits for the next.
    return age < 0 or age >= BACKUP_EVERY_SECONDS - 60


def stamp_backup():
    """Stamps the attempt, not the success: a backup that times out after
    fifteen minutes must not be retried on every fetch."""
    try:
        with open(BACKUP_STAMP, "w", encoding="utf-8"):
            pass
        os.utime(BACKUP_STAMP)
    except OSError as exc:
        log(f"backup: cannot write the stamp: {exc}")


def archive_mtime():
    try:
        return str(os.stat(ARCHIVE).st_mtime_ns)
    except OSError:
        return ""


def archive_backed_up():
    try:
        with open(ARCHIVE_STAMP, encoding="utf-8") as handle:
            return handle.read() == archive_mtime()
    except OSError:
        return False


def backup_passphrase_available():
    """True if a backup could run unattended, without prompting.

    Checked here rather than letting backup.py exit non-zero, so "not set
    up" and "set up and broken" stay distinguishable in the log.
    """
    if os.environ.get("MAILROOM_BACKUP_PASSPHRASE"):
        return True
    try:
        return subprocess.run(
            ["security", "find-generic-password", "-a",
             os.environ.get("USER", ""), "-s", "mailroom-backup", "-w"],
            capture_output=True, text=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def ask_contacts_sync():
    import json
    import urllib.request
    try:
        request = urllib.request.Request(
            "http://127.0.0.1:8765/contacts/sync",
            data=json.dumps({"run": True}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(request, timeout=20) as answer:
            reply = json.loads(answer.read() or b"{}")
    except Exception as exc:          # noqa: BLE001 — a skip, not a failure
        log(f"contacts sync: skipped, the endpoint did not answer ({exc})")
        return
    if not reply.get("enabled"):
        log("contacts sync: not switched on (Settings → iPhone contacts)")
    else:
        log("contacts sync: " + ("started" if reply.get("started")
                                 else "already running"))


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--chats", action="store_true",
                        help="also re-import WhatsApp exports")
    parser.add_argument("--skip-mail", action="store_true")
    parser.add_argument("--no-backup", action="store_true",
                        help="rebuild without writing a backup")
    args = parser.parse_args()

    if not take_lock():
        log("another refresh is running — skipping this one")
        return 0

    ok = True
    fetched, quiet = False, False
    try:
        log("=== refresh ===")
        if not args.skip_mail:
            # Never --auth here: see the module docstring.
            fetched, said = run("fetch mail",
                                ["fetch_mail.py", "--no-auth"], 1800)
            ok = fetched and ok
            quiet = NOTHING_NEW in said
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

        # People who filled in the phone form. Before the build and the
        # backup, so both see them. It exits 0 when not set up, so only a
        # real failure counts against the run — and a failure deletes
        # nothing, so the entries are simply collected next time.
        pulled, _ = run("intake form", ["pull_intake.py"], 120)
        ok = pulled and ok

        # A build parses the whole archive. With nothing new the page is
        # already right, and serve.py rebuilds it on opening if anything
        # else it is made from has changed since.
        if quiet and os.path.exists(os.path.join(ROOT, "mailroom.html")):
            log("build page: nothing new, left as it is")
        else:
            built, _ = run("build page", ["build_app.py"], 600)
            ok = built and ok

        # Mailroom's contacts into Contacts.app, and so onto the phone.
        # Asked of the running endpoint rather than done here: this job is
        # a Background process, to which macOS will not show the Contacts
        # permission prompt, so a pass from here could only hang. The
        # endpoint is Interactive and is where the permission was given.
        # Not switched on, or no endpoint, is a logged skip.
        ask_contacts_sync()

        # After the rebuild, so a backup is of a finished state rather than
        # a half-fetched one. Skipped, not failed, when no passphrase is
        # set: a machine that has not been given one has not opted into
        # backups, and a scheduler mailing a failure on every run for
        # that would train you to ignore it.
        if not args.no_backup and not backup_due():
            log("backup: not due yet")
        elif not args.no_backup:
            if backup_passphrase_available():
                stamp_backup()
                # The archive only after a good fetch, and only when it has
                # changed since the last backup that had it.
                whole = fetched and not archive_backed_up()
                before = archive_mtime()
                kinds = ["--all"] if whole else ["--crm", "--files"]
                saved, _ = run("backup", ["backup.py"] + kinds, 900)
                if saved and whole:
                    with open(ARCHIVE_STAMP, "w", encoding="utf-8") as handle:
                        handle.write(before)
                ok = saved and ok
            else:
                log("backup: skipped, no passphrase in the Keychain "
                    "(security add-generic-password -a \"$USER\" "
                    "-s mailroom-backup -w)")

        log(f"=== done, {'ok' if ok else 'WITH FAILURES'} ===")
    finally:
        release_lock()
        trim_log()

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
