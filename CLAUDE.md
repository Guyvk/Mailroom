# Mailroom

Archiver, digest and CRM for four mail accounts (2 Gmail API, 2 IMAP)
merged into one normalised dataset. The fetcher is read-only; two narrow
writes are permitted and are described below. See README.md for setup and
schema.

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
