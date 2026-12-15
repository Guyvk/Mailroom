#!/usr/bin/env python3
"""Fetch mail from every configured account and merge into one dataset.

Read-only by construction: the Gmail route holds a gmail.readonly token, and
the IMAP route opens every mailbox with EXAMINE and fetches with BODY.PEEK[].
Nothing here can create, modify, send or delete a message, or mark one as read.

Usage:
    python fetch_mail.py                  # all accounts
    python fetch_mail.py --only personal music_g
    python fetch_mail.py --no-auth        # fail instead of opening a browser
    python fetch_mail.py --check          # validate config, connect to nothing
"""

import argparse
import json
import os
import sys
import tempfile
import time
import traceback
from datetime import datetime, timezone

from mailroom import cache, config, gmail_route, imap_route, merge

ROUTES = {"gmail": gmail_route.fetch, "imap": imap_route.fetch}


def account_file(key):
    return os.path.join(config.DATA_DIR, f"{key}.json")


MERGED_FILE = os.path.join(config.DATA_DIR, "messages.json")

# What the merged file was made from, so a run that finds the same can stop
# before loading anything. CHECKED_FILE is when a run last looked.
STATE_FILE = os.path.join(config.DATA_DIR, "fetch_state.json")
CHECKED_FILE = os.path.join(config.DATA_DIR, "fetch_checked.json")
# However quiet the mailboxes are, the archive is written afresh this often,
# so its own date and its warnings never fall far behind.
FULL_EVERY_SECONDS = 6 * 60 * 60
NOTHING_NEW = "NOTHING NEW: the archive already matches every mailbox."


def merged_stamp():
    try:
        info = os.stat(MERGED_FILE)
    except OSError:
        return None
    return [info.st_mtime_ns, info.st_size]


def load_state():
    """The last run's state, or {} when it cannot be relied on."""
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            state = json.load(f)
        stamp = merged_stamp()
        age = time.time() - stamp[0] / 1e9 if stamp else None
        if (stamp and state["merged"] == stamp
                and 0 <= age < FULL_EVERY_SECONDS):
            return state
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {}


def outcome(results):
    """Which accounts worked. The archive says so, so a change rewrites it."""
    return [[r["key"], r["ok"], bool(r.get("pending_setup"))] for r in results]


def mark_checked():
    write_json_atomic(CHECKED_FILE, {
        "checked_at": datetime.now(timezone.utc).isoformat()})


def date_range(records):
    dates = sorted(r["date"][:10] for r in records if r.get("date"))
    return f"{dates[0]} → {dates[-1]}" if dates else "n/a"


def has_fetched_before(key):
    """Whether this account has ever completed a fetch.

    The one fact that separates "not set up yet" from "broken". An account
    with a good fetch behind it that can no longer authorise has lost
    something it had, and must stay loud; one with nothing behind it was
    never finished being added. Read from data/<key>.json, which is only
    written for a fetch that produced something.
    """
    try:
        with open(account_file(key)) as f:
            return bool(json.load(f).get("ok"))
    except (OSError, json.JSONDecodeError):
        return False


def run_account(acct, interactive, known=None):
    """Fetch one account. Never raises — failures are returned as a result.

    `unchanged` is True when the mailbox still matches `known`; its records
    are then not loaded, and reload_unchanged() gets them if they are needed.
    """
    result = {
        "key": acct["key"], "label": acct.get("label", acct["key"]),
        "address": acct["address"], "route": acct["route"],
        "ok": False, "records": [], "meta": {}, "error": None,
        "pending_setup": False, "unchanged": False,
    }
    print(f"\n[{acct['key']}] {acct.get('label')} <{acct['address']}> "
          f"via {acct['route']}")
    try:
        records, meta = ROUTES[acct["route"]](acct, interactive=interactive,
                                              known=known)
        result.update(ok=True, records=records or [], meta=meta,
                      unchanged=records is None)
    except Exception as e:
        result["error"] = f"{type(e).__name__}: {e}"
        result["pending_setup"] = (isinstance(e, config.NotAuthorised)
                                   and not has_fetched_before(acct["key"]))
        if result["pending_setup"]:
            # Not a stack trace: nothing went wrong. The mailbox is simply
            # waiting for the one thing only a person can do.
            print(f"  NOT SET UP YET: {e}", file=sys.stderr)
        else:
            result["traceback"] = traceback.format_exc()
            print(f"  FAILED: {result['error']}", file=sys.stderr)
    return result


def write_json_atomic(path, payload):
    """Write JSON through a temp file and a rename.

    `data/personal.json` was corrupted on 2026-09-03 by a write that died
    part-way: 37 MB of a 106 MB file, truncated mid-string, unparseable and
    unrecoverable. The next fetch then failed on that account, so it was
    dropped from the merged archive and the digest silently lost 3,500
    messages — its largest mailbox.

    `os.replace` is atomic within a filesystem, so a reader sees either the
    old file or the new one and never a half-written one. Every other
    writer in this project already does this (`store.py`, `backup.py`,
    `mark_read.py`, `roster.py`, `envfile.py`); these two — the biggest
    files here, and the ones a fetch cannot be repeated cheaply to rebuild
    — were the ones that did not.
    """
    directory = os.path.dirname(path) or "."
    handle = tempfile.NamedTemporaryFile(
        "w", dir=directory, prefix=".tmp-", suffix=".json",
        delete=False, encoding="utf-8")
    try:
        with handle:
            # ASCII on purpose: one emoji in a file makes Python hold the
            # whole text at four bytes a character while parsing it, which
            # was over 600 MB for the archive, in every process reading it.
            json.dump(payload, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(handle.name, path)
    except BaseException:
        # BaseException, not Exception: a KeyboardInterrupt or a
        # SystemExit mid-write is exactly the case this exists for, and
        # it must not leave the temp file behind either.
        try:
            os.unlink(handle.name)
        except OSError:
            pass
        raise


def write_account_file(result):
    path = account_file(result["key"])
    payload = {
        "account_key": result["key"],
        "address": result["address"],
        "route": result["route"],
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "ok": result["ok"],
        "error": result["error"],
        "meta": {k: v for k, v in result["meta"].items()
                 if k not in ("query", "fingerprint")},
        "count": len(result["records"]),
        "messages": result["records"],
    }
    write_json_atomic(path, payload)
    return path


def load_previous(acct):
    """Reload an account's last good fetch from data/<key>.json.

    Without this, `--only` would merge just the accounts it ran and silently
    drop every other account from data/messages.json.
    """
    path = account_file(acct["key"])
    if not os.path.exists(path):
        return None
    try:
        with open(path) as f:
            payload = json.load(f)
    except (json.JSONDecodeError, OSError):
        return None
    if not payload.get("ok"):
        return None
    return {
        "key": acct["key"], "label": acct.get("label", acct["key"]),
        "address": acct["address"], "route": acct["route"],
        "ok": True, "records": payload.get("messages", []),
        "meta": payload.get("meta", {}), "error": None,
        "from_previous_run": payload.get("fetched_at"),
    }


def reload_unchanged(acct, result, interactive):
    """Fill in an unchanged account because another one did change."""
    if not result["unchanged"]:
        return result
    previous = load_previous(acct)
    if previous is None:            # its file is gone: fetch it properly
        return run_account(acct, interactive)
    result.update(records=previous["records"],
                  meta=dict(previous["meta"],
                            fingerprint=result["meta"]["fingerprint"]))
    return result


def merge_accounts(all_accounts, results, progress=print):
    """One entry per roster account, in roster order.

    Extracted from main() so it can be tested. It was inline, which is
    why the 2026-09-04 data loss could sit in it unnoticed, and why a
    first attempt at the fix silently listed a failed account twice.
    """
    # Exactly one entry per roster account, in roster order. An account
    # contributes its fresh fetch when that worked, and its last good
    # fetch when it did not — whether it was skipped by --only or was
    # fetched and failed.
    #
    # That second case is what cost 3,500 messages on 2026-09-04.
    # `personal` failed with a broken pipe, so it contributed nothing and
    # was simply absent from the merged file: the digest lost its largest
    # mailbox, silently, until the next good fetch. "One failure must
    # never lose the others" has to cover the failed one's own mail too —
    # a fortnight-old copy of it beats none, and `complete: false` with
    # the health banner already say the data is not fresh.
    #
    # `ok` keeps its meaning: did THIS run fetch it. So a carried failure
    # is `ok: False` with records attached, which is why the merge below
    # takes records wherever they exist rather than only from `ok` rows.
    fetched = {r["key"]: r for r in results}
    combined = []
    for acct in all_accounts:
        fresh = fetched.get(acct["key"])
        if fresh and fresh["ok"]:
            combined.append(fresh)
            continue

        previous = load_previous(acct)
        if previous:
            entry = dict(previous)
            if fresh:                       # fetched, failed, has history
                entry.update(ok=False, error=fresh["error"],
                             pending_setup=fresh.get("pending_setup", False))
                progress(f"  {acct['key']} did not fetch — keeping "
                      f"{len(entry['records'])} messages from "
                      f"{entry['from_previous_run'][:19]}")
            else:                           # skipped by --only
                progress(f"  carrying {acct['key']} forward from "
                      f"{entry['from_previous_run'][:19]} "
                      f"({len(entry['records'])} messages)")
            combined.append(entry)
            continue

        if fresh:                           # fetched, failed, no history
            combined.append(fresh)
            continue

        # In the roster, no data of its own, not fetched this run: a
        # mailbox waiting to be set up. Saying so keeps `complete` honest
        # under --only — without it the account is simply missing, which
        # reads as an incomplete archive with nothing to explain it.
        combined.append({
            "key": acct["key"], "label": acct.get("label", acct["key"]),
            "address": acct["address"], "route": acct["route"],
            "ok": False, "records": [], "meta": {}, "pending_setup": True,
            "error": f"{acct['key']}: has not fetched yet",
        })
        progress(f"  no previous data for {acct['key']} — it is not set up "
              "yet and holds no mail")

    return combined


def print_summary(results, merged, carried=()):
    print("\n" + "=" * 72)
    print("PER-ACCOUNT SUMMARY")
    print("=" * 72)

    for r in results:
        header = f"{r['key']:<10} {r['address']:<32} {r['route']}"
        if r.get("pending_setup"):
            print(f"\n{header}\n  STATUS   not set up yet — {r['error']}")
            continue
        if not r["ok"]:
            print(f"\n{header}\n  STATUS   FAILED — {r['error']}")
            continue
        inbox = [m for m in r["records"] if m["direction"] == "inbox"]
        sent = [m for m in r["records"] if m["direction"] == "sent"]
        meta = r["meta"]
        print(f"\n{header}")
        print(f"  STATUS   ok")
        print(f"  sent     {len(sent):>5}  {date_range(sent)}")
        print(f"  inbox    {len(inbox):>5}  {date_range(inbox)}  "
              f"({sum(1 for m in inbox if m['unread'])} unread)")
        if meta.get("sent_folder"):
            print(f"  folder   {meta['sent_folder']}")
        for w in meta.get("warnings", []):
            print(f"  !! WARN  {w}")
        if meta.get("failures"):
            print(f"  !! {len(meta['failures'])} message(s) failed to fetch")

    ok = [r for r in results if r["ok"]]
    pending = [r for r in results if r.get("pending_setup")]
    failed = [r for r in results if not r["ok"] and not r.get("pending_setup")]
    # Carried accounts count towards the raw total: they are in `merged`,
    # so leaving them out reported more messages deduped than were read —
    # "unique 5024 (-5024 duplicates collapsed)" under --only.
    total_raw = sum(len(r["records"]) for r in list(ok) + list(carried))

    print("\n" + "=" * 72)
    print("MERGED DATASET")
    print("=" * 72)
    print(f"  accounts     {len(ok)} ok, {len(failed)} failed"
          + (f", {len(carried)} carried forward" if carried else "")
          + (f", {len(pending)} not set up yet" if pending else ""))
    print(f"  raw records  {total_raw}")
    print(f"  unique       {len(merged)} "
          f"({total_raw - len(merged)} duplicates collapsed)")
    print(f"  self-mail    {sum(1 for m in merged if m.get('is_self_mail'))} "
          "(sent from one of your accounts to another)")
    print(f"  date range   {date_range(merged)}")
    print(f"  written to   {MERGED_FILE}")

    warned = [(r["key"], w) for r in ok for w in r["meta"].get("warnings", [])]
    if warned or failed:
        print("\n" + "!" * 72)
        print("NEEDS ATTENTION")
        print("!" * 72)
        for key, w in warned:
            print(f"  [{key}] {w}")
        for r in failed:
            print(f"  [{r['key']}] did not fetch: {r['error']}")
        if failed:
            print("  Counts above exclude these accounts — do not read the "
                  "merged\n  dataset as complete until they are resolved.")

    # Separate from NEEDS ATTENTION on purpose. Nothing here is wrong, and
    # nothing is missing that was ever available — these mailboxes have
    # never been signed into. It is a to-do, and it says what to type.
    if pending:
        print("\n" + "-" * 72)
        print("WAITING TO BE SET UP")
        print("-" * 72)
        for r in pending:
            print(f"  [{r['key']}] {r['address']} — no mail fetched from it")
        print("  ./venv/bin/python fetch_mail.py --only "
              + " ".join(r["key"] for r in pending))

    print("\nNo message was created, modified, sent, deleted or marked read.")


def main():
    # Python block-buffers stdout when it is not a tty, which hides all
    # progress until the run ends. Long fetches need to be observable.
    try:
        sys.stdout.reconfigure(line_buffering=True)
        sys.stderr.reconfigure(line_buffering=True)
    except AttributeError:      # pragma: no cover - Python < 3.7
        pass

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", nargs="+", metavar="KEY",
                        help="fetch only these account keys")
    parser.add_argument("--no-auth", action="store_true",
                        help="never open a browser; fail if a token is missing")
    parser.add_argument("--check", action="store_true",
                        help="validate config and exit without connecting")
    parser.add_argument("--clear-cache", action="store_true",
                        help="discard cached messages and refetch everything")
    args = parser.parse_args()

    config.load_dotenv()
    try:
        accounts = config.load_roster()
    except config.ConfigError as e:
        sys.exit(f"config error: {e}")

    config.migrate_legacy_token(accounts)
    os.makedirs(config.DATA_DIR, exist_ok=True)

    all_accounts = accounts
    if args.only:
        unknown = set(args.only) - {a["key"] for a in accounts}
        if unknown:
            sys.exit(f"unknown account key(s): {', '.join(sorted(unknown))}")
        accounts = [a for a in accounts if a["key"] in args.only]

    if args.clear_cache:
        for a in accounts:
            for direction in ("inbox", "sent"):
                path = os.path.join(config.CACHE_DIR,
                                    f"{a['key']}_{direction}.json")
                if os.path.exists(path):
                    os.unlink(path)
        print("cache cleared")

    if args.check:
        print(f"roster ok — {len(accounts)} account(s)")
        for a in accounts:
            line = f"  {a['key']:<10} {a['address']:<32} {a['route']}"
            if a["route"] == "imap":
                try:
                    creds = config.imap_credentials(a)
                    line += f"  host={creds['host']}:{creds['port']} " \
                            f"user={creds['user']} password=***"
                except config.ConfigError as e:
                    line += f"  MISSING — {e}"
            else:
                token = config.token_path(a["key"])
                line += ("  token present" if os.path.exists(token)
                         else "  no token yet (will prompt on first run)")
            print(line)
        return

    interactive = not args.no_auth
    state = {} if (args.only or args.clear_cache) else load_state()
    known = state.get("accounts", {})
    results = [run_account(a, interactive, known.get(a["key"]))
               for a in accounts]
    exit_code = (0 if all(r["ok"] or r["pending_setup"] for r in results)
                 else 1)

    if (state and state.get("outcome") == outcome(results)
            and all(r["unchanged"] or not r["ok"] for r in results)):
        mark_checked()
        for r in results:
            if not r["ok"] and not r["pending_setup"]:
                print(f"  [{r['key']}] did not fetch: {r['error']}")
        print(NOTHING_NEW)
        sys.exit(exit_code)

    results = [reload_unchanged(a, r, interactive)
               for a, r in zip(accounts, results)]
    for r in results:
        if (r["ok"] or r["records"]) and not r["unchanged"]:
            write_account_file(r)

    # The merged dataset always covers the whole roster. Accounts skipped by
    # --only are reloaded from their last good fetch rather than dropped.
    combined = merge_accounts(all_accounts, results)

    all_records = [m for r in combined for m in r["records"]]
    merged = merge.dedupe(all_records)

    write_json_atomic(MERGED_FILE, {
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "accounts": [
            {"key": r["key"], "address": r["address"], "route": r["route"],
             "ok": r["ok"], "error": r["error"],
             "pending_setup": bool(r.get("pending_setup")),
             "warnings": r["meta"].get("warnings", []),
             "count": len(r["records"]),
             "from_previous_run": r.get("from_previous_run")}
            for r in combined
        ],
        # Complete means every roster account is represented, whether it
        # was fetched now or carried forward from a good earlier run.
        #
        # A mailbox that has never been authorised does not count
        # against it. Complete is a claim about the mail that could have
        # been fetched, and an account nobody has signed into has none —
        # nothing is missing from this dataset that was ever available
        # to it. It is still named on the page, as unfinished setup
        # rather than as a broken fetch, so it cannot be forgotten.
        "complete": (all(r["ok"] or r.get("pending_setup")
                         for r in combined)
                     and len(combined) == len(all_accounts)),
        "count": len(merged),
        "messages": merged,
    })
    # After the archive, never before: a run that dies in between must not
    # leave a state claiming mail that was never merged. An account with a
    # message it could not fetch keeps no fingerprint, so it is tried again;
    # one that failed keeps its old one, because its old mail was merged.
    if not args.only:
        fingerprints = {}
        for r in results:
            if not r["ok"]:
                if known.get(r["key"]):
                    fingerprints[r["key"]] = known[r["key"]]
            elif not r["meta"].get("failures"):
                fingerprints[r["key"]] = r["meta"].get("fingerprint")
        write_json_atomic(STATE_FILE, {
            "merged": merged_stamp(), "outcome": outcome(results),
            "accounts": fingerprints})
    mark_checked()

    # Everything in the merged file that did not come from this run's own
    # successful fetches — skipped accounts and failed ones alike. They
    # count towards the raw total because they are in `merged`.
    fresh_ok = {r["key"] for r in results if r["ok"]}
    print_summary(results, merged,
                  [c for c in combined
                   if c["key"] not in fresh_ok and c["records"]])
    # Unfinished setup is not a failing run: the scheduler would report
    # FAILED four times a day for a mailbox that is merely waiting on a
    # browser window, and an alert that is always on is not an alert.
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
