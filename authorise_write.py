#!/usr/bin/env python3
"""Grant this machine permission to mark your Gmail messages read.

    ./venv/bin/python authorise_write.py --status
    ./venv/bin/python authorise_write.py
    ./venv/bin/python authorise_write.py --only personal
    ./venv/bin/python authorise_write.py --revoke

Separate from fetch_mail.py on purpose. Fetching authorises with
gmail.readonly and always will; a token minted for that scope cannot change
anything in your mailbox. Marking read needs gmail.modify, which is a real
widening, so it is granted here — once, knowingly — and stored in its own
file that nothing else reads.

IMAP accounts need nothing. They authenticate with the password already in
.env, and the mailbox is opened read-write only inside mark_read.py.

To take the permission away, run --revoke. It deletes the write tokens, and
this machine goes back to being unable to change a mailbox. Revoking at
Google's end (myaccount.google.com > Security > Third-party access) is the
belt-and-braces version and works too.
"""

import argparse
import os
import sys

from mailroom import config
from mailroom.mark_read import (MarkError, has_write_token, write_token_path,
                                _service)


def gmail_accounts(accounts, only=None):
    return [a for a in accounts
            if a.get("route") == "gmail" and (not only or a["key"] in only)]


def status(accounts):
    print("write access (marking messages read)\n")
    for account in accounts:
        if account.get("route") != "gmail":
            print(f"  {account['key']:10} imap — uses the password in .env, "
                  f"no grant needed")
            continue
        have = has_write_token(account["key"])
        print(f"  {account['key']:10} {'GRANTED' if have else 'not granted':12}"
              f" {account['address']}")
    print("\n  The fetcher is unaffected either way: it authorises with")
    print("  gmail.readonly and cannot mark anything read.")


def revoke(accounts):
    gone = []
    for account in accounts:
        path = write_token_path(account["key"])
        if os.path.exists(path):
            os.remove(path)
            gone.append(account["key"])
    print("revoked: " + (", ".join(gone) if gone else "nothing was granted"))
    print("\n  This machine can no longer mark messages read. Your archive,")
    print("  your contacts and every read-only route are untouched.")
    print("  To revoke at Google's end too: myaccount.google.com > Security")
    print("  > Your connections to third-party apps.")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", nargs="+", metavar="KEY",
                        help="limit to these account keys")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--revoke", action="store_true")
    args = parser.parse_args()

    config.load_dotenv()
    accounts = config.load_roster()
    if args.only:
        keys = {a["key"] for a in accounts}
        unknown = [k for k in args.only if k not in keys]
        if unknown:
            sys.exit(f"no such account: {', '.join(unknown)}")
        accounts = [a for a in accounts if a["key"] in args.only]

    if args.status:
        status(accounts)
        return
    if args.revoke:
        revoke(accounts)
        return

    targets = gmail_accounts(accounts, args.only)
    if not targets:
        print("no Gmail accounts to authorise (IMAP needs no grant)")
        return

    print("This grants permission to MARK MESSAGES READ in these mailboxes:\n")
    for account in targets:
        print(f"  {account['address']}")
    print("\nGoogle's narrowest scope that can clear UNREAD is gmail.modify,")
    print("which also permits trashing and labelling. This code does neither —")
    print("mark_read.py removes the UNREAD label and has no other write call.")
    print("\nA browser window will open for each account. Ctrl-C to stop.\n")

    for account in targets:
        if has_write_token(account["key"]):
            print(f"  {account['key']:10} already granted, skipping")
            continue
        try:
            _service(account, interactive=True)
        except MarkError as exc:
            sys.exit(str(exc))
        except KeyboardInterrupt:
            sys.exit("\nstopped. nothing was granted for this account.")
        print(f"  {account['key']:10} granted")

    print("\nDone. The Handled button in the digest will now mark mail read.")
    print("Take it away again with: ./venv/bin/python authorise_write.py "
          "--revoke")


if __name__ == "__main__":
    main()
