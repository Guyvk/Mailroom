# Ideas

Park things here when you have the thought but not the time. One line is
enough. Write it anywhere in the file, in any shape — a sentence, a
fragment, a complaint, a link. Nothing here is a commitment and nothing
here is a spec.

Claude reads this file at the start of a Mailroom session, so anything in
**Inbox** gets picked up, asked about, or sorted into the lists below
without you having to re-explain it. If an idea has a "why" or a "the
annoying part is…", write that down too — it is usually the half that is
hard to reconstruct later.

Dates are absolute (2026-08-24, not "yesterday") so a note still means
something in three months.

---

## Inbox — not sorted yet

_Dump here. Claude will triage into the lists below and ask about
anything ambiguous rather than guessing._

-

---

## Next up

The things actually queued, roughly in order.

- **Split how the CRM tab saves.** An edit to a contact that already
  exists should write straight through to the store. Additions, deletions
  and merges keep the Apply gate, where the backup and the typed `delete`
  earn their keep. Agreed 2026-08-22 after "if I save something, why
  isn't it confirmed?" — the `pending` table currently treats a job title
  you typed the same as a scraper's guess, and no customer will accept
  "your edit is saved but not real until you run an apply step".
- **CLAUDE.md's redaction section is out of date.** It still reads "TODO
  … not built yet", but `mailroom/redact.py` exists, `build_app.py`
  redacts on the render path, and `summarise_chat.py` — the only script
  that sends message text off the machine — redacts before it calls the
  API. Rewrite it as the invariant it now is, and say what it does *not*
  cover, before someone builds it twice or trusts a guard they think is
  missing. (Noticed 2026-08-24.)
- **`tests/fixtures_redaction.py` is not in the test sweep.** It runs
  directly and nothing else calls it, so the redaction rules are only
  checked when someone remembers. Make it a `test_*.py` like the others.

## Someday / maybe

Real, not urgent, and cheaper to do before the code grows into them.

- **A profile directory.** `ROOT` is hardcoded throughout and tokens,
  config and data all live at the repo root. Introducing the concept now,
  even with exactly one profile, is much cheaper than after the app has
  users. (From the product direction, 2026-08-22.)
- **`data/messages.json` belongs in SQLite.** It is the whole archive as
  one JSON file, read into memory by both `build_app.py` and `serve.py`.
  The store already exists for contacts.
- **A client plus an API, instead of regenerating `mailroom.html`.** The
  bigger rewrite. Not now — the current architecture is still serving
  well. The tell that it is coming: more and more actions have to run
  `build_app.py` to avoid showing a stale page.
- **Make the overfitted parts configurable** before anyone else uses
  this: the bucket definitions, `MUSIC_DOMAINS` / `PRODUCT_DOMAINS`, the
  Dutch/English reply scaffolds, `threads.json`.
- **Google verification (CASA Tier 2).** Independent of the code, and the
  longest lead item by far: privacy policy, homepage, demo video, annual
  third-party security assessment. Cannot be compressed by working
  harder, so it wants starting before it is blocking.

## Small enough to do in a sitting

- `guy@pr.co` (`guy_prco`) has no write token, so **Handled** and
  **Reply** do nothing for it. One click: *Allow send & mark read* on its
  row in Settings. Still true on 2026-08-24 — only `music_g` and
  `personal` have one.
- Jeroen Bos (`jeroen-fbe325`) carries 22 unconfirmed candidate
  addresses, almost certainly a domain-wide guess for pr.co. Harmless,
  but clearing them stops other pr.co colleagues turning up under his
  name.
- Only `guy_prco` has ever been scraped for contacts. `scrape_contacts.py
  --only personal --include-sent --dry-run` shows what the other
  mailboxes hold without writing anything.

## Done

Kept because the reasoning is worth more than the diff.

- **2026-08-24 — the page rebuilds itself on reload.** `serve.py` serves
  the app at `GET /` and rebuilds it when `build_app.py`, the `mailroom`
  package, `contacts.json` or the archive is newer than the last build.
  Replaced the offered-but-never-installed `post-merge` git hook: the
  reload you were going to do anyway is a better trigger than a git
  event, and it also catches a change made without a merge.
- **2026-08-24 — Confirmed is a button.** It had been an invisible
  checkbox since 2026-08-21: a CSS rule meant to stop it stretching
  removed the border and background, which are the only two things a
  drawn checkbox is made of.
