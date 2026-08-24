# Mailroom

Archiver, digest and CRM for four mail accounts (2 Gmail API, 2 IMAP)
merged into one normalised dataset. The fetcher is read-only; two narrow
writes are permitted and are described below. See README.md for setup and
schema.

`IDEAS.md` is where Guy parks ideas he has no time for yet. Read it at the
start of a session: anything under **Inbox** is unsorted and probably
wants asking about. It is a notebook, not a backlog — nothing in it is a
commitment, and nothing in it overrides what he asks for now.

It is gitignored on purpose, so it lives in the working copy and nowhere
else. A tracked notebook would have to arrive by merge, which is exactly
the friction it exists to avoid, and it would put half-formed thoughts in
a repo that may one day be someone else's. If it is missing, write a fresh
one rather than hunting for it in git.

## Hard invariants

- **Two writes to a mailbox are allowed, and no others: marking a message
  read, and sending a reply you wrote and pressed send on.** No draft,
  label, delete, trash, move or archive, on any route, ever.

  Sending was asked for deliberately (2026-08-19), after the same question
  had been raised and answered once before for marking read. It is confined
  to `mailroom/send_mail.py`. Recipients come from the archived original's
  Reply-To or From and from nowhere else — no caller, no heuristic and no
  model can choose who receives mail. The endpoint refuses anything without
  `confirm: true`, and the page shows the whole message, the account it
  leaves from and the recipient before it will send.

  There is no bulk send, no scheduled send, and no draft. Adding any of
  them is a separate decision, not a small edit.

  Marking read was asked for on 2026-08-18 so the digest can clear as you
  work, and is confined to `mailroom/mark_read.py`. It removes the Gmail
  `UNREAD` label and sets IMAP `\Seen`, and has no other write call.

  The fetcher is still read-only and stays that way: it authorises with
  `gmail.readonly` and IMAP `EXAMINE` + `BODY.PEEK[]`. Write access uses a
  **separate** token, `token_write_<key>.json`, minted with `gmail.modify`
  by `authorise_write.py` and read by nothing else. Two tokens, not one
  widened scope, so the archiver's guarantee survives intact. Deleting
  `token_write_*.json` removes every write capability at once, and
  `authorise_write.py --revoke` does exactly that.

  Sending needs `gmail.send`; IMAP accounts send over SMTP with the
  password already in `.env` (`MAILROOM_SMTP_<KEY>_HOST`/`_PORT`). A token
  minted before send existed carries only `gmail.modify`, so
  `has_write_token` checks the granted scopes rather than the file's
  existence — an under-scoped token otherwise fails with a 403 at the
  moment someone presses send on a real reply.

  `gmail.modify` is broader than marking read needs — it also permits
  trashing and labelling — because Google publishes no narrower scope that
  can clear `UNREAD`. The narrowness comes from our code, so it must stay
  there. Any change that would widen what the write path can do, or put a
  write outside `mark_read.py` / `send_mail.py`, stop and ask first.
- **No credentials in the repo.** IMAP host/user/password come from `.env`
  only. `mailroom/config.py` rejects the roster file if a credential-shaped
  key appears in it. `.env`, `credentials.json` and `token_*.json` are
  gitignored — verify with `git check-ignore -v` after touching `.gitignore`.

  The Credentials section of the Settings tab writes that file, through
  `mailroom/envfile.py` and `POST /settings/credentials`. This does not
  widen anything: a password typed there is the same password typed into
  the file by hand, `.env` is still the only place one is kept, and the
  file is still written 0600 and gitignored. Two rules make it safe and
  both must stay:

  **A secret is never sent back to the page.** `GET /settings/credentials`
  answers with whether a key is set and its length, never its value. A
  route that can read a password back is a route that can leak one. This is
  also why an empty password box means "leave it alone" rather than "clear
  it" — the page cannot repopulate what it was never told.

  **The keys are an allowlist derived from `accounts.yaml`.** Anything not
  on it is refused. Without that, this is a route for setting arbitrary
  environment variables read by everything else in the project. Do not
  replace the allowlist with a pattern match.

  `envfile.update()` edits in place and writes via a 0600 temporary file
  and a rename, so comments survive and a crash cannot truncate the file.
  Its `path` argument resolves at call time, not as a default argument — a
  default binds at import and made a test write into the real `.env`.

  **serve.py does not load `.env` at startup** — only the send and
  mark-read paths call `load_dotenv()`, for themselves. Anything else in
  that file needing a credential has to read it, which
  `_test_credentials` does explicitly, letting the file win over
  `os.environ`: the next fetch is a fresh process reading `.env` from
  disk, so the file is what "does it work" means. Assuming otherwise is
  what made Test connection report missing credentials for an account
  that had been fetching fine four times a day.

  `mailroom/roster.py` adds an account to `accounts.yaml` for the **+ Add
  a mailbox** button. It accepts no credential field and refuses the write
  if one appears, so the two files stay apart and `load_roster()`'s
  rejection rule keeps meaning something. The `key` becomes part of a
  filename and of a variable name, so its shape is checked before the
  write; the file is edited rather than regenerated so comments survive;
  and the result is re-parsed through `load_roster()` and rolled back if
  it will not load, because a roster that does not parse stops the
  fetcher, the digest and the endpoint together.

## The contact store

`data/mailroom.db` (SQLite) is the CRM store. **`contacts.json` is generated
from it** by `store.export_json()` and is what `build_app.py`,
`crm_lookup.py` and `export_review_csv.py` read. Do not write it directly —
anything written there is silently discarded by the next export. Four
scripts write the store, all through `mailroom/store.py`:
`apply_edits.py`, `merge_whatsapp.py`, `merge_meetings.py` and
`populate_contacts.py` (which refuses to run against a store holding
confirmed or annotated contacts unless `--force`).

The page writes through on every change. `POST /crm/save` puts it in the
`pending` table before answering; `GET /crm/pending` gives it back on load,
so the browser that shows the work need not be the one that typed it.
localStorage is a cache now, not the store. When the server is unreachable
the page says so in a sticky banner and keeps going — it must never fall
back to localStorage silently, which is the failure this replaced.

`pending` holds proposals, exactly as localStorage did. `apply_edits.py` is
still what folds them into contacts, with its diff and its typed
confirmation, and it clears `pending` only after the store has taken them.

**Apply** in the Settings tab runs that same script through
`POST /crm/apply-edits`; the route cannot write a contact itself. The gate
did not move with the button: `--json` returns the diff as data for the
page to render, and a removal still needs the literal word `delete` —
`confirm: true` is refused when anything is being removed. Keep it that
way. A page that turned an irreversible removal into one ordinary click
would be the one real loss in having the button at all.

Deleting a proposed contact in the CRM tab writes a *tombstone*; it does
not withdraw the proposal. Both rows survive, so a pending set can hold a
contact that is both added and deleted — apply_edits handles it (adds,
then removes) but writes every rejected contact into contacts.json on the
way past. Collapsing those pairs before applying is the tidier path.

`history` is append-only and nothing deletes from it. Every writer records
what it is about to do, and a removed contact's whole record goes there
before it goes, so a bad merge is recoverable from the database itself.

Tests use `MAILROOM_DB` and `MAILROOM_CONTACTS` to point at scratch files.
Any test touching the store must set both, or it writes into real contacts.

## Bucket corrections

`mailroom/classify.py` is rules, so mail lands in the wrong bucket
sometimes. A correction is the reader saying so in the page, and it is
stored in the `bucket_corrections` table and replayed **above every rule**
by `classify.set_corrections()`, which `build_app.py` installs before a
single message is sorted.

- **It is not a model, and should not become one.** A stored fact can be
  read, explained in one line ("you moved this here on the 22nd") and
  undone, and it cannot quietly re-learn something that was just
  corrected. That is worth more here than anything inferred from a handful
  of examples.
- **It is not in `pending`.** Everything in that table is a proposal
  against contacts.json that `apply_edits.py` folds in and clears. A
  correction is neither about a contact nor ever applied to one, and it
  has to outlive every apply — hence its own table. `clear_pending()` must
  never learn about it.
- Scope is `message`, `sender` or `domain`, narrowest first, so a sender
  moved wholesale can still have one message pulled back out.
- The page applies corrections locally through `bucketOf()` so a message
  moves immediately; the build is what makes it permanent. Both use the
  same precedence, and applying a baked-in correction twice is a no-op.

## Backups

`backup.py` writes two encrypted files — the CRM (~0.1 MB) and the mail
archive (~14 MB) — into the Dropbox folder. Separate because they change at
completely different rates and one combined file would re-upload the whole
archive because you edited a note.

- **Never sync the live database.** Dropbox copying a SQLite file mid-write,
  with a WAL beside it, produces one that will not open. `store.snapshot()`
  uses SQLite's own backup API. It refuses a connection that has an open
  transaction, because the backup call deadlocks in that case rather than
  failing.
- **Encrypted before it is written**, AES-256-GCM with a scrypt-derived key.
  This is what makes a backup exempt from the redaction TODO below: nothing
  readable leaves the machine, so the archive stays complete and truthful.
  GCM authenticates, so a damaged or altered backup refuses to restore
  rather than restoring quietly wrong data.
- **`.env`, `credentials.json` and `token_*.json` are never backed up.**
  `token_write_*` can send mail. The file list is an allowlist and `NEVER`
  is checked again on the way into the tar and on the way out, so a secret
  added to the project later is excluded by default. Credentials are
  re-minted on a new machine with `authorise_write.py`; that is the only
  correct way to move them.
- The passphrase lives in the macOS Keychain (`mailroom-backup`), not in
  `.env` — a key stored next to what it protects is not protecting it.
  Without one, `refresh.py` logs a skip rather than failing four times a day.

## TODO: redact secrets before any message text reaches an API

**Not built yet. Required before message bodies are sent to the Anthropic API
or any other external service.**

Real mail in this dataset contains live credentials. Confirmed case: the
"Samenvatting situatie hosting Antagonist" thread with Kees Hendriks quotes
an Antagonist hosting control-panel login and password in a reply chain.
There will be others — password resets, one-time codes, API keys pasted
between collaborators, IBANs.

Requirements when this is built:

- Redact secret-shaped strings in `body_text`, `body_raw`, `body_html`,
  `snippet` and `subject` — every field that could be transmitted, not just
  the primary body.
- Cover at minimum: passwords following a label (`password:`, `wachtwoord:`,
  `pwd`), control-panel credential blocks (`<host> <user> <password>` on one
  line), API keys and tokens (long high-entropy strings, `sk-`/`ghp_`/`AKIA`
  prefixes), one-time codes, IBANs, and anything adjacent to a login URL.
- Redaction must happen on the **outbound path**, not in the stored archive —
  the local dataset stays complete and truthful; only what leaves the machine
  is scrubbed. Do not silently mutate `data/`.
- Replace with a typed marker (`[REDACTED:password]`) so downstream reasoning
  can tell a redaction happened and what kind.
- Note that `body_text` already strips quoted chains, which removes the Kees
  password by side effect. **Do not rely on that** — it is a formatting
  heuristic, not a security control, and `body_raw` retains everything.
- Test with fixtures, never with real mail pasted into a test file.

## Working practice

**Running the app.** `scripts/dev.sh` is the only supported way to start
the server while working on it. Never start `serve.py` directly, and never
leave one running in a background shell at the end of a session: an
orphaned process holds port 8765 and keeps serving the code it started
with, while the next one fails to bind and the wrong thing gets debugged.
If Guy reports that changes are not showing up, check for that first
(`lsof -i :8765`) before looking at anything else.

Normally the endpoint runs under launchd (`com.guyvankoolwijk.mailroom.serve`,
`KeepAlive`), which holds the same port. `dev.sh` stops that job for as
long as it runs and starts it again on the way out; if it is ever killed
with `-9`, put it back with
`launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.guyvankoolwijk.mailroom.serve.plist`.

`dev.sh` also sets `MAILROOM_DEV=1`, which is what makes the page reload
itself: `config.dev_mode()` gates the `/__dev/version` route and the
one-second poller that `build_app.py` writes into the page. Both are
absent from a page built without it — a page someone is *using* polls
nothing. Editing `serve.py` or anything in `mailroom/` restarts the
server; editing `build_app.py` reloads the browser, because the page is
generated and that file is its source.

The `no-store` headers are **not** gated on the flag and must not become
so. The page is rebuilt for the request that asks for it, so a browser
allowed to reuse a cached copy would silently undo that — which is the
bug this all exists to stop, in the one place it would be hardest to
see. The JSON routes have carried `no-store` since long before any of
this, and answers about live mail should not be cached either.

## Gotchas

- `cryptography` is pinned `<43`: no wheel for this x86_64 macOS, and building
  it needs Rust + OpenSSL headers. Python 3.11 (`./venv`), not the system 3.9.
- Progress output is line-buffered explicitly in `fetch_mail.py:main()`;
  without it a long fetch looks hung when stdout is not a tty.
- `guy@spacekadett.de` had permanent delivery failures in Aug 2026. It is
  marked `expect_recent_mail: true` so an empty or stale inbox warns loudly
  instead of reporting a clean zero. Do not "fix" that warning by removing it.
- Accounts fetch independently; one failure must never lose the others.
  `data/messages.json` carries `complete: false` when any account failed.
