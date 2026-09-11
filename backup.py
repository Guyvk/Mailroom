#!/usr/bin/env python3
"""Encrypted backups of the CRM store and the mail archive, for Dropbox.

    ./venv/bin/python backup.py --crm          # the contact store, ~400 KB
    ./venv/bin/python backup.py --archive      # the fetched mail, ~10 MB
    ./venv/bin/python backup.py --all
    ./venv/bin/python backup.py --list
    ./venv/bin/python backup.py --verify <file>
    ./venv/bin/python backup.py --restore <file> --into <dir>

Two sets, not one, because they change at completely different rates. The
CRM is small and changes whenever you type; the archive is large and
changes when the fetch runs. One combined file would mean re-uploading the
whole archive because you edited a note.

Encrypted before it is written, never after. Real mail in this dataset
contains live credentials — see the redaction TODO in CLAUDE.md — and a
backup is not the place to solve that: redaction is for the path where the
far end has to read the text, and a backup is the opposite case. Nothing
readable leaves the machine, so the archive stays complete and truthful
and there is nothing to scrub.

AES-256-GCM with a scrypt-derived key, using `cryptography`, which is
already a dependency. GCM because it authenticates: a corrupted or
tampered backup fails to open rather than restoring quietly wrong data.

What is NOT backed up, ever: .env, credentials.json and token_*.json. Those
are live credentials for four real mailboxes — token_write_* can send — and
copying them into a synced folder would put mailbox access in the cloud.
They are re-minted on a new machine with authorise_write.py, which is the
only correct way to move them. The file list is an allowlist for that
reason: a secret added to the project later is excluded by default rather
than swept in.

The live database is never copied directly. Dropbox syncing a SQLite file
mid-write, with a WAL beside it, is a known way to produce one that will
not open; `store.snapshot()` uses SQLite's own backup API instead.
"""

import argparse
import fnmatch
import getpass
import gzip
import io
import os
import subprocess
import sqlite3
import sys
import tarfile
from datetime import datetime

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mailroom import store                              # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")

# Our own container, not age and not anything else: .mrb so nobody who
# finds one reaches for the wrong tool. The magic is authenticated, so a
# file claiming to be this format but not being it fails to open.
MAGIC = b"MAILROOM1"
SALT_LEN = 16
NONCE_LEN = 12
# Deliberately slow. The passphrase is the only thing between this file and
# the mail, and the file sits in someone else's cloud.
SCRYPT_N = 2 ** 15
KEEP = 14

KEYCHAIN_SERVICE = "mailroom-backup"

# Everything that cannot be re-fetched or re-derived. contacts.json is
# generated from the database and is here anyway: it costs nothing and it
# means a restore is readable without opening SQLite.
CRM_FILES = ("contacts.json", "whatsapp.json", "whatsapp_links.json",
             "meetings.json", "threads.json", "accounts.yaml",
             "contacts.schema.json")

# The archive. Explicit patterns, and only inside data/.
ARCHIVE_GLOBS = ("*.json", "cache/*.json")

# Files attached to opportunities — proposals, decks — under
# data/attachments/<opp id>/. Their own kind (decided 2026-09-11) rather
# than part of the CRM backup: the CRM is 0.1 MB and changes on every
# note, a folder of PDFs is tens of MB and changes when a deck lands.
# One combined file would re-upload the decks because a note was typed.
# Written only when the folder's content has changed since the last
# time, and fewer copies are kept, since each one is whole.
ATTACH_DIR = os.path.join(DATA, "attachments")
ATTACH_STAMP = os.path.join(DATA, ".backup-files.stamp")
KEEP_FILES = 4

# Never, on any route. Checked against every path that goes into a tar, so
# a mistake in a glob above cannot smuggle one in.
NEVER = ("*.env", ".env", "credentials.json", "token*.json", "*.bak",
         "*.log", "*.lock", "*.html")


# Where the project's own files already live in Dropbox — the same folder
# import_whatsapp.py reads the chat exports from. Named rather than
# guessed: the Dropbox root here also holds KROOKS and Kholo folders, and
# whether any of those are shared with other people is not something that
# can be read off the filesystem. A complete copy of four mailboxes is not
# a thing to put somewhere a heuristic chose.
DROPBOX_DIR = os.path.join(
    os.path.expanduser("~"), "Library", "CloudStorage", "Dropbox",
    "Guy van Koolwijk", "GvK", "Freelance", "Regen Org & AI",
    "The Mailroom - app", "Backups")


def dropbox_dir():
    """The backup directory, or None if Dropbox is not set up here."""
    if os.path.isdir(os.path.dirname(DROPBOX_DIR)):
        return DROPBOX_DIR
    return None


# --- the passphrase --------------------------------------------------------

def passphrase(confirm=False):
    """From the environment, the Keychain, or a prompt — in that order.

    The Keychain rather than .env on purpose. .env sits in the project
    directory next to the data it would be protecting, which is not
    protection; the Keychain is per-user, locked with the login password
    and not readable by a script that has merely got as far as reading the
    repo. Set it once with:

        security add-generic-password -a "$USER" -s mailroom-backup -w
    """
    value = os.environ.get("MAILROOM_BACKUP_PASSPHRASE")
    if value:
        return value

    try:
        result = subprocess.run(
            ["security", "find-generic-password", "-a", os.environ.get("USER", ""),
             "-s", KEYCHAIN_SERVICE, "-w"],
            capture_output=True, text=True, timeout=10)
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass

    if not sys.stdin.isatty():
        sys.exit(
            "no passphrase. Set one in the Keychain with\n"
            f"  security add-generic-password -a \"$USER\" "
            f"-s {KEYCHAIN_SERVICE} -w\n"
            "or pass MAILROOM_BACKUP_PASSPHRASE in the environment.")

    value = getpass.getpass("backup passphrase: ")
    if not value:
        sys.exit("empty passphrase — nothing written")
    if confirm and getpass.getpass("again: ") != value:
        sys.exit("they did not match — nothing written")
    return value


def derive(secret, salt):
    return Scrypt(salt=salt, length=32, n=SCRYPT_N, r=8, p=1).derive(
        secret.encode("utf-8"))


def encrypt(plaintext, secret):
    salt = os.urandom(SALT_LEN)
    nonce = os.urandom(NONCE_LEN)
    # The header is authenticated too, so a file claiming to be another
    # format fails to open rather than decrypting to nonsense.
    blob = AESGCM(derive(secret, salt)).encrypt(nonce, plaintext, MAGIC)
    return MAGIC + salt + nonce + blob


def decrypt(blob, secret):
    if not blob.startswith(MAGIC):
        raise ValueError("not a Mailroom backup (bad header)")
    body = blob[len(MAGIC):]
    salt, nonce = body[:SALT_LEN], body[SALT_LEN:SALT_LEN + NONCE_LEN]
    return AESGCM(derive(secret, salt)).decrypt(
        nonce, body[SALT_LEN + NONCE_LEN:], MAGIC)


# --- what goes in ----------------------------------------------------------

def excluded(name):
    base = os.path.basename(name)
    return any(fnmatch.fnmatch(base, pattern) for pattern in NEVER)


def add(tar, path, arcname):
    if excluded(path):
        raise AssertionError(f"refusing to back up {arcname}")
    info = tar.gettarinfo(path, arcname=arcname)
    info.mode = 0o600
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    with open(path, "rb") as handle:
        tar.addfile(info, handle)


def crm_tar():
    """The database, plus the hand-made files beside it."""
    buf = io.BytesIO()
    db = store.open_db(create=False)
    try:
        snap = os.path.join(DATA, ".snapshot.db")
        store.snapshot(db, snap)
    finally:
        db.close()
    try:
        with tarfile.open(fileobj=buf, mode="w") as tar:
            add(tar, snap, "mailroom.db")
            for name in CRM_FILES:
                path = os.path.join(ROOT, name)
                if os.path.exists(path):
                    add(tar, path, name)
    finally:
        os.unlink(snap)
    return buf.getvalue()


def archive_tar():
    """The fetched mail. Re-fetchable in principle, gone if the server is."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for pattern in ARCHIVE_GLOBS:
            base = os.path.join(DATA, pattern)
            import glob as globmod
            for path in sorted(globmod.glob(base)):
                name = os.path.relpath(path, DATA)
                if excluded(path) or name.startswith("."):
                    continue
                add(tar, path, name)
    return buf.getvalue()


def files_fingerprint():
    """What is in the attachments folder, as one string: path, size and
    mtime of every file. Same string, nothing to back up."""
    rows = []
    for folder, _dirs, names in os.walk(ATTACH_DIR):
        for name in sorted(names):
            path = os.path.join(folder, name)
            if excluded(path) or name.startswith("."):
                continue
            stat = os.stat(path)
            rows.append(f"{os.path.relpath(path, ATTACH_DIR)}\t{stat.st_size}"
                        f"\t{int(stat.st_mtime)}")
    return "\n".join(sorted(rows))


def files_changed():
    """True if the attachments differ from the last files backup written."""
    if not os.path.isdir(ATTACH_DIR):
        return False
    now = files_fingerprint()
    if not now:
        return False
    try:
        with open(ATTACH_STAMP, encoding="utf-8") as handle:
            return handle.read() != now
    except OSError:
        return True


def files_tar():
    """Every attachment, under its opportunity's folder, as it lies."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for folder, _dirs, names in os.walk(ATTACH_DIR):
            for name in sorted(names):
                path = os.path.join(folder, name)
                if excluded(path) or name.startswith("."):
                    continue
                add(tar, path, os.path.relpath(path, ATTACH_DIR))
    return buf.getvalue()


# --- writing ---------------------------------------------------------------

BUILDERS = {"crm": crm_tar, "archive": archive_tar, "files": files_tar}


def write_backup(kind, dest, secret):
    build = BUILDERS[kind]
    raw = build()
    packed = gzip.compress(raw, 6)
    sealed = encrypt(packed, secret)

    os.makedirs(dest, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = os.path.join(dest, f"mailroom-{kind}-{stamp}.mrb")
    tmp = path + ".part"
    with open(tmp, "wb") as handle:
        handle.write(sealed)
    os.chmod(tmp, 0o600)
    # Renamed only once it is fully written, so Dropbox never uploads and
    # syncs away a half-written backup as though it were a real one.
    os.replace(tmp, path)

    print(f"  {os.path.basename(path)}   "
          f"{len(raw) / 1048576:.1f}M -> {len(sealed) / 1048576:.1f}M encrypted")
    if kind == "files":
        # Written after the backup is safely renamed into place, so a
        # crash between the two leaves "changed", not "done".
        with open(ATTACH_STAMP, "w", encoding="utf-8") as handle:
            handle.write(files_fingerprint())
    return path


def prune(kind, dest, keep=KEEP):
    pattern = f"mailroom-{kind}-*.mrb"
    found = sorted(f for f in os.listdir(dest)
                   if fnmatch.fnmatch(f, pattern))
    for name in found[:-keep] if len(found) > keep else []:
        os.unlink(os.path.join(dest, name))
        print(f"  pruned {name}")


# --- reading back ----------------------------------------------------------

def verify(path, secret):
    """Decrypt, unpack and open it. A backup nobody has restored is not one."""
    with open(path, "rb") as handle:
        blob = handle.read()
    try:
        raw = gzip.decompress(decrypt(blob, secret))
    except InvalidTag:
        sys.exit("failed to authenticate — wrong passphrase, or the file is "
                 "damaged. It has NOT been restored.")
    except (ValueError, OSError) as exc:
        sys.exit(f"cannot read {os.path.basename(path)}: {exc}")

    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        names = tar.getnames()
        print(f"  {len(names)} file(s), {len(raw) / 1048576:.1f}M unpacked")
        for name in names:
            print(f"    {name}")
        leaked = [n for n in names if excluded(n)]
        if leaked:
            sys.exit(f"\nthis backup contains files that should never be in "
                     f"one: {', '.join(leaked)}")
        if "mailroom.db" in names:
            data = tar.extractfile("mailroom.db").read()
            tmp = os.path.join(DATA, ".verify.db")
            with open(tmp, "wb") as handle:
                handle.write(data)
            try:
                db = sqlite3.connect(tmp)
                count = db.execute(
                    "SELECT count(*) FROM contacts").fetchone()[0]
                integrity = db.execute(
                    "PRAGMA integrity_check").fetchone()[0]
                db.close()
                print(f"\n  the database opens: {count} contacts, "
                      f"integrity_check {integrity}")
                if integrity != "ok":
                    sys.exit("integrity check failed")
            finally:
                os.unlink(tmp)
    return True


def restore(path, into, secret):
    with open(path, "rb") as handle:
        blob = handle.read()
    try:
        raw = gzip.decompress(decrypt(blob, secret))
    except InvalidTag:
        sys.exit("failed to authenticate — wrong passphrase, or the file is "
                 "damaged. Nothing was written.")
    os.makedirs(into, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        for member in tar.getmembers():
            # Never outside the target, whatever the tar claims its paths
            # are. This one is a classic.
            target = os.path.realpath(os.path.join(into, member.name))
            if not target.startswith(os.path.realpath(into) + os.sep):
                sys.exit(f"refusing to restore {member.name} — it points "
                         f"outside {into}")
            if excluded(member.name):
                sys.exit(f"refusing to restore {member.name}")
        tar.extractall(into)
    print(f"restored into {into}")
    print("nothing in the live project was touched — move files across "
          "yourself once you have looked at them.")


def list_backups(dest):
    if not os.path.isdir(dest):
        sys.exit(f"no backup directory at {dest}")
    rows = sorted(f for f in os.listdir(dest) if f.endswith(".mrb"))
    if not rows:
        print(f"no backups in {dest}")
        return
    print(f"{dest}\n")
    for name in rows:
        stat = os.stat(os.path.join(dest, name))
        print(f"  {name:44} {stat.st_size / 1048576:7.1f}M  "
              f"{datetime.fromtimestamp(stat.st_mtime):%Y-%m-%d %H:%M}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--crm", action="store_true", help="back up the CRM store")
    ap.add_argument("--archive", action="store_true",
                    help="back up the fetched mail")
    ap.add_argument("--files", action="store_true",
                    help="back up the files attached to opportunities")
    ap.add_argument("--all", action="store_true",
                    help="all three (files only when they have changed)")
    ap.add_argument("--list", action="store_true", help="what is there")
    ap.add_argument("--verify", metavar="FILE",
                    help="decrypt and open one, writing nothing")
    ap.add_argument("--restore", metavar="FILE")
    ap.add_argument("--into", metavar="DIR", help="where --restore unpacks")
    ap.add_argument("--dest", metavar="DIR", default=None,
                    help="where backups go (default: the Dropbox folder)")
    ap.add_argument("--keep", type=int, default=KEEP,
                    help=f"how many of each kind to keep (default {KEEP})")
    args = ap.parse_args()

    dest = args.dest or dropbox_dir()
    if dest is None and not (args.verify or args.restore):
        sys.exit("no Dropbox folder found — pass --dest")

    if args.list:
        list_backups(dest)
        return
    if args.verify:
        print(f"verifying {os.path.basename(args.verify)}")
        verify(args.verify, passphrase())
        print("\nverified.")
        return
    if args.restore:
        if not args.into:
            sys.exit("--restore needs --into <dir>")
        restore(args.restore, args.into, passphrase())
        return

    kinds = []
    if args.all:
        kinds = ["crm", "archive", "files"]
    else:
        if args.crm:
            kinds.append("crm")
        if args.archive:
            kinds.append("archive")
        if args.files:
            kinds.append("files")
    # The files kind is asked for on every run and written only when the
    # folder has changed: a deck is tens of MB and a note is not a reason
    # to upload it again.
    asked = bool(kinds)
    if "files" in kinds and not files_changed():
        kinds.remove("files")
        if os.path.isdir(ATTACH_DIR) and files_fingerprint():
            print("  attachments unchanged since the last files backup — skipped")
    if not asked:
        ap.error("one of --crm, --archive, --files, --all, --list, --verify, "
                 "--restore")
    if not kinds:
        return

    secret = passphrase(confirm=True)
    print(f"writing to {dest}")
    for kind in kinds:
        write_backup(kind, dest, secret)
        prune(kind, dest, KEEP_FILES if kind == "files" else args.keep)


if __name__ == "__main__":
    main()
