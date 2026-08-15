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
import traceback
from datetime import datetime, timezone

from mailroom import cache, config, gmail_route, imap_route, merge

ROUTES = {"gmail": gmail_route.fetch, "imap": imap_route.fetch}


def account_file(key):
    return os.path.join(config.DATA_DIR, f"{key}.json")


MERGED_FILE = os.path.join(config.DATA_DIR, "messages.json")


def date_range(records):
    dates = sorted(r["date"][:10] for r in records if r.get("date"))
    return f"{dates[0]} → {dates[-1]}" if dates else "n/a"


def run_account(acct, interactive):
    """Fetch one account. Never raises — failures are returned as a result."""
    result = {
        "key": acct["key"], "label": acct.get("label", acct["key"]),
        "address": acct["address"], "route": acct["route"],
        "ok": False, "records": [], "meta": {}, "error": None,
    }
    print(f"\n[{acct['key']}] {acct.get('label')} <{acct['address']}> "
          f"via {acct['route']}")
    try:
        records, meta = ROUTES[acct["route"]](acct, interactive=interactive)
        result.update(ok=True, records=records, meta=meta)
    except Exception as e:
        result["error"] = f"{type(e).__name__}: {e}"
        result["traceback"] = traceback.format_exc()
        print(f"  FAILED: {result['error']}", file=sys.stderr)
    return result


def write_account_file(result):
    path = account_file(result["key"])
    payload = {
        "account_key": result["key"],
        "address": result["address"],
        "route": result["route"],
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "ok": result["ok"],
        "error": result["error"],
        "meta": {k: v for k, v in result["meta"].items() if k != "query"},
        "count": len(result["records"]),
        "messages": result["records"],
    }
    with open(path, "w") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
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


def print_summary(results, merged):
    print("\n" + "=" * 72)
    print("PER-ACCOUNT SUMMARY")
    print("=" * 72)

    for r in results:
        header = f"{r['key']:<10} {r['address']:<32} {r['route']}"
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
    failed = [r for r in results if not r["ok"]]
    total_raw = sum(len(r["records"]) for r in ok)

    print("\n" + "=" * 72)
    print("MERGED DATASET")
    print("=" * 72)
    print(f"  accounts     {len(ok)} ok, {len(failed)} failed")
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
        print("  Counts above exclude these accounts — do not read the merged\n"
              "  dataset as complete until they are resolved.")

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

    results = [run_account(a, interactive=not args.no_auth) for a in accounts]

    for r in results:
        if r["ok"] or r["records"]:
            write_account_file(r)

    # The merged dataset always covers the whole roster. Accounts skipped by
    # --only are reloaded from their last good fetch rather than dropped.
    fetched_keys = {a["key"] for a in accounts}
    carried = []
    for acct in all_accounts:
        if acct["key"] in fetched_keys:
            continue
        previous = load_previous(acct)
        if previous:
            carried.append(previous)
            print(f"  carrying {acct['key']} forward from "
                  f"{previous['from_previous_run'][:19]} "
                  f"({len(previous['records'])} messages)")
        else:
            print(f"  no previous data for {acct['key']} — it will be absent "
                  "from the merged dataset")

    combined = results + carried
    all_records = [m for r in combined if r["ok"] for m in r["records"]]
    merged = merge.dedupe(all_records)

    with open(MERGED_FILE, "w") as f:
        json.dump({
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "accounts": [
                {"key": r["key"], "address": r["address"], "route": r["route"],
                 "ok": r["ok"], "error": r["error"],
                 "warnings": r["meta"].get("warnings", []),
                 "count": len(r["records"]),
                 "from_previous_run": r.get("from_previous_run")}
                for r in combined
            ],
            # Complete means every roster account is represented, whether it
            # was fetched now or carried forward from a good earlier run.
            "complete": (all(r["ok"] for r in combined)
                         and len(combined) == len(all_accounts)),
            "count": len(merged),
            "messages": merged,
        }, f, indent=2, ensure_ascii=False)

    print_summary(results, merged)
    sys.exit(0 if all(r["ok"] for r in results) else 1)


if __name__ == "__main__":
    main()
