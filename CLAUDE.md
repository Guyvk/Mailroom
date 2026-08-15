# Mailroom

Read-only archiver for four mail accounts (2 Gmail API, 2 IMAP) merged into
one normalised dataset. See README.md for setup and schema.

## Hard invariants

- **Nothing in this repo may write to a mailbox.** No send, draft, label,
  delete, or mark-as-read, on any route. Gmail is scoped `gmail.readonly`;
  IMAP uses EXAMINE + `BODY.PEEK[]`. If a change would need a broader Gmail
  scope or an IMAP `STORE`, stop and ask first.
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
