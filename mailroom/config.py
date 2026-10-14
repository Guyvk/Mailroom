"""Account roster and credential loading.

Credentials come from the environment only. accounts.yaml carries no secrets,
and any attempt to put one there is rejected loudly.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data")
CACHE_DIR = os.path.join(DATA_DIR, "cache")
ENV_FILE = os.path.join(ROOT, ".env")

SECRET_KEYS = {"password", "pass", "secret", "user", "username", "credentials"}


class ConfigError(Exception):
    pass


class NotAuthorised(ConfigError):
    """A mailbox that has never been signed into, or never given a password.

    Deliberately not the same thing as a failure. Adding an account to the
    roster and not following through — the browser window closed, the
    password not to hand — leaves a mailbox that has never worked rather
    than one that has stopped working, and a refresh that shouts FAILED
    four times a day for it is how you learn to ignore the one line that
    matters. `fetch_mail.py` reports it as unfinished setup, and only for
    an account with no good fetch behind it: one that used to work and now
    cannot authorise has *lost* something, and stays loud.

    A subclass of ConfigError so every caller that already handles a
    missing credential — `--check`, the Settings credentials test — keeps
    working unchanged.
    """


def dev_mode():
    """True while the app is being worked on, false when it is being used.

    Read at call time rather than captured at import, because serve.py runs
    build_app.py as a child: the page and the endpoint have to agree about
    this, and the environment is what carries the answer between them.

    Off unless asked for. `scripts/dev.sh` is what asks — everything that
    hangs off this flag is a convenience for someone editing the code, and
    a cost for someone using it.
    """
    return os.environ.get("MAILROOM_DEV", "").strip().lower() \
        not in ("", "0", "false", "no", "off")


def load_dotenv(path=ENV_FILE):
    """Minimal .env reader. Does not overwrite already-set env vars."""
    if not os.path.exists(path):
        return
    with open(path) as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            os.environ.setdefault(key, value)


def _find_roster():
    for name in ("accounts.yaml", "accounts.yml", "accounts.json"):
        path = os.path.join(ROOT, name)
        if os.path.exists(path):
            return path
    raise ConfigError("No accounts.yaml / accounts.json found at project root")


def load_roster():
    path = _find_roster()
    with open(path) as f:
        if path.endswith(".json"):
            import json
            raw = json.load(f)
        else:
            import yaml
            raw = yaml.safe_load(f)

    defaults = raw.get("defaults") or {}
    accounts = raw.get("accounts") or []
    if not accounts:
        raise ConfigError(f"{path} defines no accounts")

    seen = set()
    out = []
    for entry in accounts:
        for field in ("key", "address", "route"):
            if not entry.get(field):
                raise ConfigError(f"account entry missing '{field}': {entry}")
        key = entry["key"]
        if key in seen:
            raise ConfigError(f"duplicate account key: {key}")
        seen.add(key)
        if entry["route"] not in ("gmail", "imap"):
            raise ConfigError(f"{key}: route must be 'gmail' or 'imap'")
        leaked = SECRET_KEYS & {k.lower() for k in entry}
        if leaked:
            raise ConfigError(
                f"{key}: {sorted(leaked)} must not appear in the roster file. "
                "Credentials belong in .env only."
            )
        acct = dict(entry)
        acct["sent_limit"] = entry.get("sent_limit", defaults.get("sent_limit", 2000))
        acct["inbox_days"] = entry.get("inbox_days", defaults.get("inbox_days", 14))
        # How far back the DIGEST reads, which is not how far back the
        # archive keeps. They were one number until 2026-08-31, so keeping
        # more mail meant showing more mail, and the page would have gone
        # from 153 rows to thousands. Split so retention can grow without
        # the thing you read every morning growing with it.
        acct["digest_days"] = entry.get(
            "digest_days", defaults.get("digest_days", 14))
        out.append(acct)
    return out


def env_prefix(key):
    return "MAILROOM_IMAP_" + key.upper().replace("-", "_")


def imap_credentials(acct, env=None):
    """Resolve IMAP connection settings, env winning over the roster file.

    `env` defaults to os.environ. Test connection passes its own mapping —
    .env with what was just typed laid over it — so it can try details
    that have not been saved without putting them in the process
    environment, where the next send would pick them up.
    """
    env = os.environ if env is None else env
    prefix = env_prefix(acct["key"])
    host = env.get(f"{prefix}_HOST") or acct.get("host")
    port = env.get(f"{prefix}_PORT") or acct.get("port") or 993
    user = env.get(f"{prefix}_USER")
    password = env.get(f"{prefix}_PASSWORD")

    missing = []
    if not host:
        missing.append(f"{prefix}_HOST (or host: in accounts.yaml)")
    if not user:
        missing.append(f"{prefix}_USER")
    if not password:
        missing.append(f"{prefix}_PASSWORD")
    if missing:
        # NotAuthorised, not ConfigError: a mailbox with no password yet is
        # unfinished, not broken. fetch_mail decides which of the two this
        # is by whether the account has ever fetched.
        raise NotAuthorised(
            f"{acct['key']}: missing credentials — set " + ", ".join(missing)
        )
    return {"host": host, "port": int(port), "user": user, "password": password}


def token_path(key):
    return os.path.join(ROOT, f"token_{key}.json")


def migrate_legacy_token(accounts):
    """Move a pre-existing single token.json onto the account that owns it.

    The old script only ever authenticated the personal account, so that is
    where it lands — but only if that slot is still empty.
    """
    legacy = os.path.join(ROOT, "token.json")
    if not os.path.exists(legacy):
        return None
    target_key = next(
        (a["key"] for a in accounts if a["route"] == "gmail"), None
    )
    if not target_key:
        return None
    target = token_path(target_key)
    if os.path.exists(target):
        return None
    os.rename(legacy, target)
    os.chmod(target, 0o600)
    print(f"Migrated token.json -> {os.path.basename(target)} (no re-auth needed)",
          file=sys.stderr)
    return target
