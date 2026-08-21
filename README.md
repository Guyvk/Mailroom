# Mailroom

Archiver, digest and CRM for four mail accounts across two protocols, merged
into one normalised dataset. The archive is read-only; two narrow writes —
marking read and sending a reply — are listed below.

## Read-only guarantees (the fetcher)

| Route | Guarantee |
|---|---|
| Gmail | The fetch token's scope is `gmail.readonly`. It cannot send, draft, label or delete — enforced by Google, not by this code. Only `messages.list`, `messages.get` and `getProfile` are called. |
| IMAP | Every mailbox is opened with `SELECT ... (readonly=True)` (EXAMINE), and every fetch uses `BODY.PEEK[]`. Neither marks messages `\Seen`. |

Fetching never changes anything. `unread` is captured as data.

## The two writes

Marking read and sending a reply are the only exceptions, both added on
request so the digest is somewhere to work rather than a second inbox to
read. They live in `mailroom/mark_read.py` and `mailroom/send_mail.py`:

| What | Where | Credential |
|---|---|---|
| Remove the Gmail `UNREAD` label | `mark_read.py` | `token_write_<key>.json`, `gmail.modify` |
| Set IMAP `\Seen` — the only read-write `SELECT` in the codebase | `mark_read.py` | the password in `.env` |
| Send a reply via `messages.send` | `send_mail.py` | `token_write_<key>.json`, `gmail.send` |
| Send a reply over SMTP | `send_mail.py` | `.env` password + `MAILROOM_SMTP_<KEY>_HOST` |

No code path anywhere drafts, deletes, trashes, moves, archives or labels.
Sending has no bulk path and no scheduling: one reply, to one message, that
you wrote and confirmed. Recipients come from the original message's
`Reply-To` or `From` and from nowhere else, so nothing that generates text
can also choose who receives it. Write access is granted once, knowingly:

```bash
./venv/bin/python authorise_write.py --status
./venv/bin/python authorise_write.py            # opens a consent screen
./venv/bin/python authorise_write.py --revoke   # hands it back
```

Until you grant it, Handled marks messages handled locally and Send refuses,
both saying so rather than failing quietly. `gmail.modify` is broader than this
needs — Google has no narrower scope that can clear `UNREAD` — so the limit
is enforced by `mark_read.py` having no other write call.

## Setup

```bash
python3.11 -m venv venv
./venv/bin/pip install -r requirements.txt
cp .env.example .env       # then fill it in
./venv/bin/python fetch_mail.py --check
```

`.env`, `credentials.json` and `token_*.json` are gitignored.

## Running

```bash
./venv/bin/python fetch_mail.py                    # all four accounts
./venv/bin/python fetch_mail.py --only music_g     # one account
./venv/bin/python fetch_mail.py --no-auth          # never open a browser
./venv/bin/python fetch_mail.py --clear-cache      # full refetch
./venv/bin/python test_offline.py                  # no network, no credentials
```

Exit code is 0 only if every account succeeded.

## Adding a fifth account

Add an entry to `accounts.yaml`. For IMAP, add the matching
`MAILROOM_IMAP_<KEY>_*` variables to `.env`. No code changes.

## Output

```
data/
  personal.json      per-account raw records
  music_g.json
  business.json
  music_i.json
  messages.json      merged + deduplicated
  cache/             per account+direction, makes re-runs incremental
  mailroom.db        the CRM store — contacts, pending edits, history
contacts.json        generated from mailroom.db; what the page reads
```

Each message:

```jsonc
{
  "account_key": "personal",
  "message_id": "caf=abc@mail.gmail.com",  // deduplication key
  "thread_id": "...",
  "direction": "inbox",                    // or "sent"
  "from": [{"name": "Kees", "email": "kees@example.nl"}],
  "to": [...], "cc": [...],
  "subject": "Re: hosting",
  "date": "2026-08-13T07:15:00+00:00",     // ISO 8601 UTC
  "unread": true,
  "body_text": "...",                      // quotes + signature stripped
  "body_raw": "...",                       // untouched
  "body_html": "...",
  "seen_in": [...],                        // every account it was found in
  "is_self_mail": false                    // sent from one of your addresses to another
}
```

Deduplication is on `Message-ID`. The copy with the richest body wins; every
sighting is kept in `seen_in`. A message is `unread` only if unread everywhere.

## The contact store

`data/mailroom.db` is the CRM. `contacts.json` is generated from it and is
what the page reads — do not edit it by hand, the next export overwrites it.

The CRM tab writes through on every change: an edit goes to `serve.py`,
which puts it in the database before answering, and comes back from there
the next time any browser loads the page. Nothing waits in localStorage for
someone to press "Export edits". If the server is not running the page says
so in a banner and holds the work locally until it is.

Edits are still proposals. `apply_edits.py` is what makes them real:

```bash
./venv/bin/python apply_edits.py --dry-run    # what the page is holding
./venv/bin/python apply_edits.py              # apply it
```

Nothing is lost on the way. Every writer records what it did in the
append-only `history` table, and a deleted contact's whole record goes there
first, so a mistake is recoverable from the database and not only from the
`.bak` beside it.

It is an ordinary SQLite file — open it in DB Browser for SQLite, Datasette,
TablePlus, `sqlite3`, or pandas:

```bash
sqlite3 data/mailroom.db "SELECT display_name, company FROM v_contacts LIMIT 5"
```

## Chat exports

WhatsApp exports live in the Dropbox folder `import_whatsapp.py` scans.
`whatsapp.json` indexes them — counts, dates, cadence, and the path back to
the .zip — and `merge_whatsapp.py` attaches those facts to a contact. The
messages themselves are never copied out: the .zip stays the only durable
copy, so there is one place to delete.

Two ways in. From **Settings**, "Import chats from the folder" indexes
everything in it and shows where each one went. Or open a contact in the
**CRM** and drop the .zip straight onto the panel:

- The export is filed in the same folder and goes through the same import,
  merge and build. The drop replaces copying it there by hand and then
  finding it again in a review list, not the pipeline underneath.
- Dropping on a contact is the assignment, and it outranks the matcher —
  you looked at the chat, it is only guessing from a filename.
- Nothing is written unless the archive really is a chat export with
  messages in it, and an export already filed is recognised rather than
  copied twice.
- A contact holds one chat block. Dropping a second one asks first: both
  stay on disk, the longer conversation wins, and the other is listed for
  you to point at someone else.

What it read — messages, span, who the chat is with, whether the dates were
unambiguous — is shown when it lands, so a drop on the wrong contact is
visible at once rather than at the next merge.

## Backups

Two encrypted files in Dropbox: the CRM, which is small and changes as you
type, and the mail archive, which is large and changes when the fetch runs.

```bash
security add-generic-password -a "$USER" -s mailroom-backup -w   # once
./venv/bin/python backup.py --all
./venv/bin/python backup.py --list
./venv/bin/python backup.py --verify <file>
./venv/bin/python backup.py --restore <file> --into /tmp/check
```

AES-256-GCM with a scrypt-derived key, encrypted before anything is written,
so nothing readable reaches Dropbox. The passphrase is in the Keychain, not
in `.env` — a key kept next to what it protects is not protecting it. Lose
it and the backups are gone, so put it in your password manager too.

`refresh.py` writes one after each fetch, and skips with a note in the log if
no passphrase is set. The archive is only re-sealed when a fetch actually
brought something in.

Credentials are never in a backup — not `.env`, not `credentials.json`, not
`token_*.json`. They are re-minted on a new machine with `authorise_write.py`.

`--verify` decrypts, unpacks and opens the database, checking `integrity_check`
and that no credential-shaped file crept in. Run it now and again: a backup
nobody has restored is not yet a backup.

## Notes

- Sent folders are found via the RFC 6154 `\Sent` flag, then by name
  (`Sent`, `Sent Items`, `Verzonden`, `INBOX.Sent`, …). If none matches, the
  account **fails loudly** and lists the folders it did see, rather than
  returning an empty sent set. Override with `sent_folder:` in `accounts.yaml`.
- `guy@spacekadett.de` is marked `expect_recent_mail: true`. If IMAP connects
  but the inbox is empty or the newest message is 3+ days old, the run warns
  loudly instead of reporting a clean zero.
- `cryptography` is pinned below 43 — newer versions have no wheel for this
  x86_64 macOS and building from source needs Rust and OpenSSL headers.
- `fetch_gmail.py` and the top-level `inbox_messages.json` / `sent_messages.json`
  are from the single-account version. Superseded by `fetch_mail.py` and
  `data/`; safe to delete once you have a good multi-account run.
