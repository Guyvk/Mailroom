#!/usr/bin/env python3
"""Give the Supabase welcome function a Google token that can only SEND.

    ./venv/bin/python authorise_welcome.py            # the mailbox in Settings
    ./venv/bin/python authorise_welcome.py --only personal
    ./venv/bin/python authorise_welcome.py --status
    ./venv/bin/python authorise_welcome.py --revoke

The welcome mail goes out from Supabase the moment someone fills in the
phone form (supabase/functions/welcome), so it does not wait for this Mac.
That function needs to send as you, and this is the only credential of
yours that ever leaves the Mac — so it is minted for exactly that:

  * scope gmail.send, plus openid/email so it can be checked that you
    signed in as the right mailbox. It cannot read, mark, label, move or
    delete a single message. A third token, beside the archiver's
    read-only one and token_write_<key>.json — never a widened copy of
    either, which stay on this Mac and are read by nothing in the cloud;
  * handed straight to Supabase's function secrets with the Supabase CLI
    (`npx supabase secrets set`), from a 0600 temp file that is deleted
    at once — it is never printed, and never in the repo or a log;
  * kept here too, as token_welcome_<key>.json (gitignored, never backed
    up), only so --revoke can cancel it at Google.

The CLI must be logged in once: `npx supabase login`.

--revoke cancels the token at Google, deletes the local copy and removes
the secrets from Supabase. The function then hands every welcome back to
this Mac, which sends it on collection as it did before.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile

import requests

from mailroom import config, store, welcome

ROOT = os.path.dirname(os.path.abspath(__file__))
PROJECT = "ncannxpmlcanpoqpsfmk"
SCOPES = ["https://www.googleapis.com/auth/gmail.send", "openid",
          "https://www.googleapis.com/auth/userinfo.email"]
SECRETS = ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REFRESH_TOKEN",
           "GOOGLE_SENDER")


def token_path(key):
    return os.path.join(ROOT, f"token_welcome_{key}.json")


def supabase(*args):
    """The Supabase CLI through npx, for this project. Output is shown;
    nothing secret is ever on its command line."""
    cmd = ["npx", "-y", "supabase", *args, "--project-ref", PROJECT]
    return subprocess.run(cmd, cwd=ROOT).returncode


def pick_account(only):
    roster = config.load_roster()
    if not only:
        db = store.open_db()
        try:
            only = welcome.load(db)["account"]
        finally:
            db.close()
    account = next((a for a in roster if a["key"] == only), None)
    if not account:
        sys.exit(f"no mailbox called {only!r} in accounts.yaml")
    if account.get("route") != "gmail":
        sys.exit(f"{only} is not a Gmail account. The cloud function sends "
                 "through Gmail; an IMAP mailbox's welcome is sent by this "
                 "Mac on collection.")
    return account


def mint(account):
    from google_auth_oauthlib.flow import InstalledAppFlow
    flow = InstalledAppFlow.from_client_secrets_file(
        os.path.join(ROOT, "credentials.json"), SCOPES)
    print(f"A browser window opens. Sign in as {account['address']} and "
          "allow sending only.")
    creds = flow.run_local_server(port=0, login_hint=account["address"],
                                  prompt="consent")
    granted = set(creds.granted_scopes or creds.scopes or [])
    if "https://www.googleapis.com/auth/gmail.send" not in granted:
        sys.exit("Google did not grant sending. Nothing was stored.")
    wider = {s for s in granted if "gmail" in s} - {SCOPES[0]}
    if wider:
        sys.exit(f"This token came back with more than sending ({wider}). "
                 "Nothing was stored.")
    who = requests.get("https://openidconnect.googleapis.com/v1/userinfo",
                       headers={"Authorization": f"Bearer {creds.token}"},
                       timeout=20).json().get("email", "")
    if who.lower() != account["address"].lower():
        requests.post("https://oauth2.googleapis.com/revoke",
                      params={"token": creds.refresh_token}, timeout=20)
        sys.exit(f"You signed in as {who or 'someone else'}, not "
                 f"{account['address']}. That token has been cancelled; "
                 "run this again and pick the right account.")
    if not creds.refresh_token:
        sys.exit("Google gave no refresh token. Nothing was stored.")
    return creds


def store_local(account, creds):
    path = token_path(account["key"])
    fd = os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(creds.to_json())
    os.replace(path + ".tmp", path)


def push_secrets(account, creds):
    client = json.load(open(os.path.join(ROOT, "credentials.json")))["installed"]
    values = {"GOOGLE_CLIENT_ID": client["client_id"],
              "GOOGLE_CLIENT_SECRET": client["client_secret"],
              "GOOGLE_REFRESH_TOKEN": creds.refresh_token,
              "GOOGLE_SENDER": account["address"]}
    fd, path = tempfile.mkstemp(prefix="welcome-", suffix=".env")
    try:
        with os.fdopen(fd, "w") as handle:
            for k, v in values.items():
                handle.write(f"{k}={v}\n")
        os.chmod(path, 0o600)
        return supabase("secrets", "set", "--env-file", path)
    finally:
        os.unlink(path)


def revoke(account):
    path = token_path(account["key"])
    if os.path.exists(path):
        refresh = json.load(open(path)).get("refresh_token")
        if refresh:
            r = requests.post("https://oauth2.googleapis.com/revoke",
                              params={"token": refresh}, timeout=20)
            print("cancelled at Google" if r.ok
                  else f"Google answered {r.status_code}; the token may "
                       "already be gone")
        os.unlink(path)
        print(f"deleted {os.path.basename(path)}")
    else:
        print("no local copy of a welcome token")
    code = supabase("secrets", "unset", *SECRETS)
    print("removed from Supabase" if code == 0
          else "could not reach Supabase — remove GOOGLE_* under Edge "
               "Functions → Secrets in the dashboard")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--only", help="the account key (default: Settings')")
    parser.add_argument("--revoke", action="store_true")
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args()
    account = pick_account(args.only)

    if args.status:
        here = os.path.exists(token_path(account["key"]))
        print(f"{account['key']} ({account['address']}): "
              f"{'a send-only token is here' if here else 'no welcome token'}")
        return 0
    if args.revoke:
        revoke(account)
        return 0

    creds = mint(account)
    store_local(account, creds)
    if push_secrets(account, creds) != 0:
        print("\nThe token is minted and kept here, but Supabase did not take "
              "it. Log the CLI in with `npx supabase login` and run this "
              "again.")
        return 1
    print(f"\nDone. The welcome function can now send as {account['address']}"
          " — and only send.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
