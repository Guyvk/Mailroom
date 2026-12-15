# Mailroom

Archiver, digest and CRM for four mail accounts (2 Gmail API, 2 IMAP)
merged into one normalised dataset. The fetcher is read-only; two narrow
writes are permitted, below. See README.md for setup and schema.

`IDEAS.md` is where Guy parks ideas he has no time for yet — read it at the
start of a session; anything under **Inbox** is unsorted and probably wants
asking about. It is a notebook, not a backlog: nothing in it is a commitment,
and nothing in it overrides what he asks for now. It is gitignored on
purpose — a tracked notebook would have to arrive by merge, the exact
friction it exists to avoid. If it is missing, write a fresh one rather than
hunting for it in git.

## Hard invariants

### Mailbox writes: three are allowed, and no others

(Sending covers replies, since 2026-09-25 the intake welcome mail —
see **The welcome mail** below — and since 2026-10-19 **Write** on an
opportunity. An opened message also shows its To and
Cc above the body, `recipientsLine()`, read-only.)

**Marking a message read, sending a reply you wrote and pressed send on,
and filing a copy of that reply into your own Sent folder.** No draft,
label, delete, trash, move or archive, on any route, ever. Any change that
would widen what the write path can do, or put a write outside
`mark_read.py` / `send_mail.py` — **stop and ask first.**

It was two writes until 2026-09-05. The third was added because the second
was quietly incomplete: see **Filing the sent copy** below.

- **Sending** (asked for deliberately, 2026-08-19) is confined to
  `mailroom/send_mail.py`. Recipients come from the archived original's
  Reply-To or From and nowhere else — no caller, no heuristic and no model
  can choose who receives mail. The endpoint refuses anything without
  `confirm: true`, and the page shows the whole message, the account it
  leaves from and the recipient before it will send. No bulk send, no
  scheduled send, no draft: adding any is a separate decision, not a small
  edit.
- **The welcome mail** (asked for 2026-09-25) is the one exception to
  "recipients come from the archived original", and the one send without
  a press. Someone who fills in the phone form gets Guy's thanks, his
  words and his links back, sent by `mailroom/welcome.py` through
  `send_mail.build_welcome()` + `dispatch()` when `intake.pull()` collects
  the entry — **after** the entry is stored and the Supabase rows deleted,
  so a mail that cannot go cannot undo a collection. The rules that make a
  send to an address a stranger typed into a public page acceptable, and
  that must all stay:
  - **Off until switched on** (Settings → Welcome mail; the template is in
    `meta` as `welcome_mail`).
  - **One recipient, the address typed**, nothing else: `build_welcome`
    refuses anything that is not one bare address, sets no Cc or Bcc, and
    takes no recipient from the page. **Send me a test** goes only to the
    sending mailbox's own address.
  - **Once per address, ever; at most `DAILY_CAP` (20) a day.** The link is
    public; the cap is the most of Guy's mailbox it can ever be worth.
    `welcomes` in the store is the rule's memory and the record (sent,
    failed, skipped, and why — never the words); each also goes into the
    outbox journal so Settings → Sent lists it.
  - **The name is sanitised** (`safe_name`: no brackets, angle brackets or
    markdown) before it goes into a body rendered with `[words](url)`
    links — otherwise a name could write a link into Guy's mail.
  - Links go through `render_plain`/`render_html` like a reply's, and
    Settings only saves `https://` or `mailto:` addresses.
  - `welcome.compose()` and `welcomeText()` in `build_app.py` are the two
    copies of the fill-in; keep them in step. `test_welcome.py`.
  - **Sent from Supabase, the Mac as fallback** (asked for 2026-09-25,
    "does it go out if my Mac is not running?"). The `intake_welcome_hook`
    trigger (`supabase/welcome.sql`) calls `supabase/functions/welcome`
    with the new row's id and nothing else. Whoever **claims** the row —
    `welcome_status` null → `sending` (function) or `mac`
    (`intake.claim_row`), one conditional update each — sends; the other
    does nothing, so an entry is welcomed at most once. The function
    releases the claim (back to null) when it is not set up or the
    template names a mailbox its token is not for, and the Mac sends on
    collection as before. A row still `sending` is left in Supabase for
    one more pull (up to ten minutes) so its outcome is recorded here.
  - **The cloud's token can only send.** `authorise_welcome.py` mints it
    with `gmail.send` (+ openid/email, to check it is the right mailbox),
    puts it in the function's secrets through `npx supabase secrets set`
    from a deleted 0600 file, and keeps `token_welcome_<key>.json` here
    only for `--revoke`. Never hand the function `token_write_*` or
    widen this one: the Mac's tokens stay on the Mac.
  - **The links are dragged into order** in Settings (⠿, 2026-09-28),
    Where we met among them: its place is `met_index`, and a drop saves
    at once like any link change.
  - **Where we met** (asked for 2026-09-28) is the first of the links: an
    Google Maps pin of where the form was filled in (`google_pin`, from
    the Apple pin's two numbers; Google since 2026-09-28, so it opens on
    any phone), `[Where we met](…)`,
    only when the entry has a position (`met_link` in the template, on
    unless switched off in Settings). The Mac pushes the template with
    `{where_we_met}` on its own line; the function reads the row's
    `latitude, longitude` and puts the pin in, or drops the line. The
    address is `intake.maps_link`'s, and only a `maps.apple.com/?ll=`
    address is ever linked. **Deploy the function before pushing a
    template that carries a new marker**, or the old function sends it
    literally. Send me a test carries a sample pin (Dam Square).
  - **The subject takes `{first_name}` too** (2026-09-28: Guy's answer
    to "[Test]" on test mails was no — start with the first name
    instead). It is "{first_name}, good to meet you"; the first word of
    the typed name, cleaned by `safe_name`, filled by `compose()` and by
    the function's `fill()`. Deploy the function before pushing a subject
    with a placeholder, as with Where we met.
  - **The sender has a name** (2026-09-28): `MAILROOM_FROM_NAME` in
    `.env` ("Guy van Koolwijk"), pushed into `welcome_template.from_name`
    with the template. It was unset until then, so every welcome *and
    every reply* went out as a bare address — one likely reason the
    first six welcomes were reported in spam.
  - The Mac renders the template (plain + HTML, `welcome.rendered`) and
    pushes it on every save (`push_template`, state in `meta` as
    `welcome_cloud`); the function only fills in the cleaned name, with
    the same `safe_name` rule, HTML-escaped in the HTML part. The cloud's
    once-per-address and daily cap count `welcome_log`, SHA-256 of the
    address only; the Mac pushes its own sends there too (`push_log`).
  - Every Supabase table added for this has RLS on, no policy and every
    privilege revoked from anon/authenticated; the new `intake` columns
    are not in the form's grant. Probed 2026-09-25: 401 on all of it.
- **Write, on an opportunity** (asked for 2026-10-19). The second
  exception to "recipients come from the archived original", and Guy
  chose it knowingly ("overrule the rule if needed"). The opp panel has
  a full-width **Write to <name>** under the opp's details, above the
  file drop, in the card and in the form alike (`writeSection`); it
  folds open an account select, a subject and a body (`writeBlock` /
  `writeSend` in `build_app.py`). It was on the reminder notifications
  first, then a small button at the foot of the card, where it could not
  be found. The panel redraws on every save, so what is typed is kept in
  `WRITE_DRAFT`, in memory only. It goes through `POST /mail/write`
  (`_write_new`),
  then `queue_new` → `deliver_new` → `send_mail.build_message` +
  `dispatch()`, so the delay, Undo send, Send now, the journal and
  `noteAttempt` all work as they do for a reply. The rules that keep it
  narrow:
  - **The recipient is the contact's primary email as the store holds
    it** (`serve.contact_address`), and nothing else. The page sends a
    contact id, never an address to use; the `to` it sends is only the
    address its confirmation showed, and a mismatch is a 409 with
    nothing sent. No Cc, no Bcc, no box for typing an address. An
    addition still waiting on Apply is not in the store and cannot be
    written to.
  - **The account is always picked by hand** (Guy's choice): the select
    starts empty and Send refuses without one. It must be in the
    roster and pass `preflight`.
  - confirm:true, a subject and a body are required. One message, one
    person; nothing bulk, nothing scheduled.
  - `test_write_new.py`.
- **`send_mail.dispatch()` is the one delivery path** — Gmail, or SMTP
  then filing into Sent — shared by `serve.deliver()` and the welcome, so
  the filing rules below live in one place.
- **Filing the sent copy** (asked for 2026-09-05) is the third write, and
  the narrowest. SMTP is submission and nothing else: it hands a message
  to a server for delivery and never files a copy. So a reply sent from an
  IMAP account was delivered to its recipient and left **no trace anywhere
  the sender could see** — not in Mail.app, not in the mailbox, nowhere a
  future Gmail connection would find it. Confirmed against two real sends
  from `business`: both present in the recipient's mailbox at the exact
  second the journal recorded, both absent from that account's own Sent
  folder. Gmail has no such gap — `users().messages().send` files the copy
  itself, verified on five sends across two accounts — so this is only
  ever reached for the IMAP accounts.

  `send_mail.file_to_sent()` appends **one** message: the exact bytes the
  SMTP server just accepted, into the Sent folder, flagged `\Seen`.
  Nothing is read back, nothing is deleted, moved, flagged or labelled,
  and no other message is touched.

  - **It runs only after delivery has succeeded, so it cannot cause a
    send.**
  - **A filing failure is not a send failure.** `FilingError` deliberately
    does *not* inherit from `SendError`: a caller that conflated them
    would report that a mail did not go when it did, which is the worse of
    the two lies. `deliver()` catches it — and catches bare `Exception`
    after it, for the same reason — and journals `filed: false` with the
    reason. The send still stands.
  - **The folder is chosen on evidence, not on a preferred spelling.**
    Neither IMAP server here advertises SPECIAL-USE, so the `\Sent` flag
    cannot be asked for and the name has to be recognised. Both accounts
    carry *two* plausible folders, and only one is live: on `business`,
    "Sent" was last written to in October 2022 while "Sent Messages" has
    mail from this month. Filing into the stale one would satisfy the code
    and still leave nothing where anybody looks. So the candidate holding
    the most recently dated message wins, count breaking a tie.
    `MAILROOM_IMAP_<KEY>_SENT` pins it explicitly and beats the search.
  - **`SENT_NAMES` is a closed list, not `/sent/i`.** A loose pattern also
    matches "Sent by newsletter", and filing a reply into a folder nobody
    reads is the same bug wearing a different hat.
  - **The mailbox name is quoted.** `imaplib.append` does not quote it, and
    every folder this files into has a space in it — unquoted, the server
    reads `Messages` as the flag list and the APPEND fails.
  - IMAP has no second token: the same password reads and writes, which is
    inherent to the protocol and is why the narrowness has to live in this
    module. The Gmail two-token split is untouched.
- **A reply with a link goes twice: text, and HTML** (asked for
  2026-08-31; `PREFS.htmlLinks`, on by default, off in Settings). The
  reply box holds one thing — `[words](url)` — and nobody receives that
  syntax. `send_mail.render_plain()` turns it into `words <url>` and
  `render_html()` into an anchor, **both from the same string at send
  time**. That is the whole rule: one source, two renderings, generated
  together. Author the HTML separately and the two drift, invisibly —
  you cannot see which version any given recipient was shown.

  - **A bracket must never reach a recipient.** The pattern once insisted
    on an address with no spaces, so `[link work](https://link link)` did
    not match and went out as literal `[...](...)` in a real reply on
    2026-08-31. It now matches anything link-shaped and decides
    afterwards: a usable address links, one we will not link is shown as
    plain text beside the words, and an empty one leaves just the words.
    Spaces are percent-encoded rather than allowed to break the match.
  - **Escape first, substitute second**, never the other way round. A
    reply is often written by a model from a message a stranger sent, so
    a body quoting `<div>` must not be able to write markup into it.
  - **Only `http`, `https` and `mailto` may become an `href`.** Anything
    else is left as typed in both parts. `javascript:` and `data:` in an
    anchor are the reason this list is an allowlist.
  - **No link means no second part.** A multipart message for text with
    no links in it is two copies of the same thing and a worse deal for
    every plain-text reader.
  - The plain part is not a fallback, it is the truthful copy: the
    address stays visible beside the words that promised it. "Click here"
    with no *here* is what a phishing mail looks like.
  - The send dialog previews `render_plain`, so what you approve is what
    is sent rather than what you typed. `renderPlain()` in `build_app.py`
    is the only copy of that logic on the page side — keep it in step.

- **Cc: you can untick people, you can never add one** (asked for
  2026-08-31, so a reply stops quietly dropping everyone else on the
  thread; **widened to the To line on 2026-09-25**, Reply All, after a
  reply to Nelson could not keep Rieko, who was on To with Guy on Cc).

  The tick boxes above the reply box list the people who were already
  on the message you are answering — its To and its Cc, minus you and
  minus the sender (`build_app.reply_others`); they go out as Cc. They start ticked, the way Reply
  All works everywhere else, because dropping the thread's other readers
  is the mistake worth preventing and it is an invisible one — the sender
  sees it and you do not. Untick anyone who should not get the reply.
  There is no box to type an address into, anywhere.

  Default-on is safe only because the confirmation dialog names every
  recipient before it sends. If that ever stops being true, this has to go
  back to default-off.

  Why it is built that way: the page could be wrong, and a model writing
  a draft could be very wrong. If either could put a new address on a
  reply, then a bad suggestion — or a line of text in a received email
  that talks the model into it — could send your words to a stranger. So
  the list of people a reply can reach is fixed by the original message
  before you touch anything, and every choice after that can only make it
  shorter. `send_mail.reply_cc()` re-checks each address against the
  original's own `To` and `Cc` headers and refuses the whole send if one does not
  match, rather than dropping it quietly — sending to fewer people than
  the confirmation just showed you is its own nasty surprise.

  If you are changing this: do not swap the check for a pattern or a
  domain allowlist, do not let the page vouch for an address, and do not
  extend it past the original's own `To` and `Cc` headers. The confirmation dialog must keep naming every
  recipient, cc included.
- **`data/outbox.json` is the record that mail left**, written by
  `serve.py:journal()`: who a reply went to, its subject, which account,
  and when — and *never a word of what it said*. That is what lets
  **Settings → Sent** (`GET /mail/sent`, added 2026-08-31) list the last
  seven days without being a second copy of your mail sitting outside the
  archive. Four things hold:
  - **Nothing prunes the journal.** Seven days is a window the read route
    applies, not a retention policy. It is the only evidence a message was
    sent, and it caps at 500 rows on its own.
  - **A send that FAILED is on the list** (2026-09-05). `journal()` had
    always written `status: "failed"`, and `sent_last_week()` had always
    filtered it back out — so the single durable record of a failure never
    reached a reader, and a reply that did not go said so nowhere at all.
    Cancelled stays hidden, because you pulled that one back on purpose;
    failed does not. A send that went but could not be filed is shown too,
    in different words and a different colour: *Not sent* and *Not in
    Sent* are not the same news, and saying the second in the words of the
    first would be its own lie.
  - **`filed` is `undefined` on every row written before filing existed.**
    That means "not known", which is not "not filed" — the page tests
    `=== false`, so an old good send is never accused of a fault that had
    not been invented yet.
  - **The × on a line hides it; `POST /mail/sent/hide` deletes nothing.**
    It sets `hidden` on the rows for that send, which is also what makes
    Undo restore the row that was always there rather than invent one that
    looks like it. A route that could erase a send from the record is a
    route that could hide one.
- **Send now** (`POST /mail/send-now`, 2026-08-31) shortens the undo
  window for a reply already queued. It cannot start a send: the words,
  the recipients and the account were all settled when `/mail/send`
  accepted it, and this only stops the waiting. The queued closure is kept
  beside its timer and pops `_PENDING` under the lock before doing
  anything, so the timer and the button racing cannot send twice — and a
  reply already pulled back cannot be resurrected by it.
- **A press that never reaches the server is recorded on the page**
  (2026-09-05). A reply to `naomi@pr.co` was written, approved and sent on
  4 September and nothing happened: no `queued` row in the journal, no
  `/mail/send` in the server log, nothing in the mailbox — and the words
  went with the tab. `queue_send()` journals `queued` unconditionally
  before `_send_reply` answers 200, so **no queued row means the endpoint
  never accepted it**; that is what makes the journal trustworthy evidence
  either way. But the server cannot record what never reached it, so for
  this one failure the record has to start on the page.

  `noteAttempt()` writes the attempt to `mailroom.sendattempts.v1` **before**
  the fetch and `clearAttempt()` removes it the moment the server confirms
  the reply is queued. Anything still there on the next load is a press
  whose outcome nobody knows, and `checkStrandedSends()` says so with the
  words handed back.

  - **It says "may not have been sent", never "was not sent".** The one
    case it cannot tell apart is a reply confirmed a moment before the tab
    died, so it points at Settings → Sent rather than claiming something
    it cannot check.
  - **It holds the draft text, which nothing else here stores anywhere.**
    Deliberate and bounded: your own unsent words, in your own browser,
    deleted the moment the send is confirmed. A recovery buffer measured
    in seconds, not a second copy of your mail. Do not let it grow into
    one — no server copy, no persistence past confirmation.
  - **The "Not sent" toast is sticky.** It timed out like any other, so
    the one report that a reply had not gone was itself gone in seconds
    and the reader was left believing the opposite. Same lesson as the
    mark-read toast before `/mail/unmarked`.
- **Marking read** (asked for 2026-08-18, so the digest clears as you work)
  is confined to `mailroom/mark_read.py`: it removes the Gmail `UNREAD`
  label, sets IMAP `\Seen`, and has no other write call.
- **A mark that fails is retried** (2026-08-31). Handled is pressed once,
  so a write that failed — no token yet, the endpoint down — left the
  message handled on the page and unread in the mailbox for ever; the only
  report was a toast gone in thirty seconds. `GET /mail/unmarked` names
  them and the page passes them back to `/mail/mark-read`, so the one
  route that writes stays the one route that writes. **The rule that keeps
  it quiet is the timestamp**: only a message handled *before* the fetch
  that produced the current archive counts. `unread` is only as fresh as
  that fetch, so a press since is expected to still read unread — that is
  a stale snapshot, not a failed write, and re-sending it would mean a
  mailbox write on every page load.
- **`marked: 0` is not success.** `/mail/mark-read` answers `ok: true` when
  it cannot find the message to mark, so the page must check `marked` and
  `skipped` rather than the status code. The one case where Handled does
  not reach the mailbox was also the one case that looked fine.
- **The fetcher stays read-only:** `gmail.readonly`, IMAP `EXAMINE` +
  `BODY.PEEK[]`. Writes use a **separate** token, `token_write_<key>.json`,
  minted with `gmail.modify` by `authorise_write.py` and read by nothing
  else — two tokens, not one widened scope, so the archiver's guarantee
  survives intact. Deleting `token_write_*.json` removes every write
  capability at once, and `authorise_write.py --revoke` does exactly that.
- `gmail.modify` is broader than marking read needs (it also permits trashing
  and labelling) because Google publishes no narrower scope that can clear
  `UNREAD`. **The narrowness comes from our code, so it must stay there.**
- Sending needs `gmail.send`; IMAP accounts send over SMTP with the password
  already in `.env` (`MAILROOM_SMTP_<KEY>_HOST`/`_PORT`). `has_write_token`
  checks *granted scopes*, not the file's existence — a token minted before
  send existed carries only `gmail.modify`, and would otherwise 403 at the
  moment someone presses send on a real reply.

### No credentials in the repo

IMAP host/user/password come from `.env` only. `mailroom/config.py` rejects
the roster file if a credential-shaped key appears in it. `.env`,
`credentials.json` and `token_*.json` are gitignored — verify with
`git check-ignore -v` after touching `.gitignore`.

The Settings tab's Credentials section writes `.env` via `mailroom/envfile.py`
and `POST /settings/credentials`. It widens nothing — the same password typed
by hand, the same single location, still 0600 and gitignored. Two rules make
that true and both must stay:

- **A secret is never sent back to the page.** `GET /settings/credentials`
  answers with whether a key is set and its length, never its value: a route
  that can read a password back is a route that can leak one. Hence an empty
  password box means "leave it alone", not "clear it" — the page cannot
  repopulate what it was never told.
- **The keys are an allowlist derived from `accounts.yaml`**; anything else
  is refused. Without it, this is a route for setting arbitrary environment
  variables read by everything else in the project. Do not replace the
  allowlist with a pattern match.

Also load-bearing:

- `envfile.update()` edits in place through a 0600 temp file and a rename, so
  comments survive and a crash cannot truncate. Its `path` resolves at call
  time, not as a default argument — a default binds at import and made a test
  write into the real `.env`.
- **`serve.py` does not load `.env` at startup**; only the send and mark-read
  paths call `load_dotenv()`, for themselves. Anything else needing a
  credential reads it explicitly, as `_test_credentials` does, letting the
  file win over `os.environ` — the next fetch is a fresh process reading
  `.env` from disk, so the file is what "does it work" means. Assuming
  otherwise made Test connection report missing credentials for an account
  that had been fetching fine four times a day.
- **Test connection tries what is typed, saved or not** (asked for
  2026-10-14, after a new password had to be saved before it could be
  tried). The page sends the boxes as Save would; `_test_credentials`
  checks them against *this account's* keys, lays them over `.env` in a
  mapping for that one login (`config.imap_credentials(acct, env)`) and
  answers `unsaved`. They go into neither `.env` nor `os.environ` — the
  send path reads the latter, so an untested password must never be there.
- `mailroom/roster.py` adds an account to `accounts.yaml` for **+ Add a
  mailbox**. It accepts no credential field and refuses the write if one
  appears, keeping the two files apart. `key` becomes part of a filename and
  a variable name, so its shape is checked first; the file is edited rather
  than regenerated so comments survive; and the result is re-parsed through
  `load_roster()` and rolled back if it will not load, because a roster that
  does not parse stops the fetcher, the digest and the endpoint together.

## The contact store

`data/mailroom.db` (SQLite) is the CRM store. **`contacts.json` is generated
from it** by `store.export_json()` and is what `build_app.py`,
`crm_lookup.py` and `export_review_csv.py` read — do not write it directly,
the next export silently discards anything put there. Four scripts write the
store, all through `mailroom/store.py`: `apply_edits.py`, `merge_whatsapp.py`,
`merge_meetings.py` and `populate_contacts.py` (which refuses to run against a
store holding confirmed or annotated contacts unless `--force`). Besides
those, the page's edits (`store.apply_edit`) and, since 2026-09-29, a change
made on the phone to a synced card (`contacts_sync.py`, actor `contacts` —
see **iPhone contacts**).

- **A candidate the contact already holds is not offered.** Accepting one
  set the primary address to what it already was, so `edit()` saw no
  change and **Use this address** looked broken — six contacts were
  showing one, three of them showing nothing else. `openCandidates()`
  filters against the addresses on the contact *including the unsaved
  draft*, so accepting one also removes it with the same press. Filter
  there, not in `load_contacts()`: the count in Settings, the **Has
  candidates** filter and the panel then all agree with what is on screen.
- **Rejecting a candidate is an ordinary edit** (asked for 2026-09-01).
  **Not them** on a candidate card shortens the contact's candidate list
  through `patchContact`, so it goes into the store with the next apply
  like every other edit — the page's field is `candidates`, the store's
  is `unconfirmed_candidates`, and `apply_edits.FIELD_MAP` is what joins
  them. Both allowlists have to name it or the apply refuses the export
  with the work already done; `test_addresses.py` checks they agree.
- **`patchContact` compares structurally, not by reference.** A list put
  back exactly as it was — undoing a rejected candidate — is not a
  change, and leaving it in `EDITS` reports the contact as edited and
  applies an identical value. `sameField()` is that rule, shared with
  `edit()` so the two agree about what "changed" means.
- **The page writes through on every change.** `POST /crm/save` takes it
  before answering; `GET /crm/pending` gives back what still waits on
  load, so the browser that shows the work need not be the one that typed
  it. localStorage is a cache, not the store: when the server is
  unreachable the page says so in a sticky banner and keeps going — it
  must never fall back to localStorage silently, which is the failure
  this replaced.
- **The CRM save split** (decided 2026-09-11, after "if I save
  something, why isn't it confirmed?"): an **edit to a contact that
  exists is applied the moment the flush lands** — `store.apply_edit`,
  logged field by field to `history`, `contacts.json` re-exported — and
  the server hands the record back. The page takes it as its base copy
  and empties the overlay for that contact, so *edited locally* only ever
  means *in flight*. **Additions, deletions and merges still go to
  `pending`** and wait for Apply: those are where the backup and the
  typed `delete` earn their keep. `EDITABLE` and `FIELD_MAP` live in the
  store and `apply_edits.py` imports them — one allowlist, checked by
  `test_addresses.py`.
  - **A contact with a write in flight keeps every overlay key.** The
    page's base is stale between a request and its answer, so a change
    typed in that window that happens to equal the *old* base would be
    judged "same as stored" and dropped — a date set and cleared within
    a second kept the date. `INFLIGHT` / `inFlight()` is the guard, in
    both `edit()` and `patchContact()`; `takeStored()` normalises once
    the confirmed record is in. `test_save_split.py` covers the store
    and the route; the race was found in the browser.
  - **Edits parked in `pending` from before the split flush through on
    load.** `hydrate()` leaves `edit` out of the `SYNCED` baseline, so the
    diff sends them, the server applies each and drops it from pending.
    That is also how the 36 that were waiting on 2026-09-11 landed.
  - `contacts.json` is a build input, so the page rebuilds on the load
    after an edit session — the same as after an Apply.
- **Delete contact is the last thing on every contact card** (asked for
  2026-09-23): card wide, red words, a 3px red outline. Its dialog wants
  the word `DELETE` typed — the button and Enter both wait for it — and
  then it is the bulk bar's deletion: into `DELETED`, synced to
  `pending`, gone from the store at Apply, where the typed `delete` still
  guards it. The toast carries Undo; a deleted contact's card offers
  **Restore contact** instead. `contactDeleteBlock()` is appended at each
  of `drawContact()`'s three exits, so no kind of card is missed.
- `pending` holds proposals — additions, deletions, merges. `apply_edits.py`
  folds them into contacts, with its diff and typed confirmation, and
  clears `pending` only after the store has taken them. It still accepts
  `edits` from an export file, through the same allowlist.
- **Apply** in Settings runs that same script through `POST /crm/apply-edits`;
  the route cannot write a contact itself. The gate did not move with the
  button: `--json` returns the diff as data for the page to render, and a
  removal still needs the literal word `delete` — `confirm: true` is refused
  when anything is being removed. **Keep it that way**; a page that turned an
  irreversible removal into one ordinary click would be the one real loss in
  having the button at all.
- Deleting a proposed contact writes a *tombstone* rather than withdrawing
  the proposal, so a pending set can hold a contact both added and deleted.
  `apply_edits` handles it (adds, then removes) but writes every rejected
  contact into contacts.json on the way past; collapsing those pairs before
  applying is tidier.
- `history` is append-only and nothing deletes from it. Every writer records
  what it is about to do, and a removed contact's whole record goes there
  first, so a bad merge is recoverable from the database itself.
- Tests use `MAILROOM_DB` and `MAILROOM_CONTACTS` for scratch files. **Any
  test touching the store must set both**, or it writes into real contacts.

## The intake form (people adding themselves from a phone)

`intake/index.html` is a one-page form a person fills in on Guy's iPhone,
on any network (asked for 2026-09-23). It cannot reach this machine —
`serve.py` binds 127.0.0.1 and keeps doing so — so it inserts one row into
a **Supabase** table, `intake` (project `ncannxpmlcanpoqpsfmk`), and
`pull_intake.py` (run by `refresh.py`, before the build) moves the rows into
`pending` and deletes them there. Supabase is Mailroom's first cloud
service; it holds form entries for hours, and from Mailroom only the
welcome template, hashes of welcomed addresses and a send-only Google
token (see **The welcome mail**).

- **An entry is a proposal, never a contact.** It lands as kind `added`,
  shaped like `blankContact()` with `_added`, and waits on Apply like one
  typed by hand. A stranger's typing must not become a confirmed contact.
- **The publishable key is public and can only insert.**
  `supabase/intake.sql` is the whole policy: RLS on, one insert policy, and
  every table privilege revoked from `anon` before INSERT is granted back on
  the six typed columns. No select policy, so the form cannot read a row —
  not even its own. Do not add one; "is this email already in your list?"
  is a CRM lookup open to anyone holding the link.
- **The secret key is in `.env` only** (`MAILROOM_SUPABASE_SECRET_KEY`). It
  bypasses RLS. Never in the page, the repo or a log line.
- **Store first, delete second.** A failure between leaves a row in both
  places, never in neither; the contact id comes from the Supabase row id,
  so the next pull skips it (`waiting on Apply` / `in the CRM`) rather than
  proposing it twice — an id already in the store would jam Apply.
- **Nothing flows out** beyond the welcome mail's template, address
  hashes and claims (above). Otherwise the only thing this machine sends
  Supabase is the
  ids it is clearing. It is not an outbound path in the redaction sense.
- The field list lives in three places — `LIMITS` in `mailroom/intake.py`,
  `FIELDS` and the `maxlength`s in the form, the grant in the SQL — and
  `test_intake.py` checks they agree. A flood guard in the table caps 30
  entries per ten minutes and 500 uncollected.
- The page is safe for any open `pending` sync: `syncChanges` only clears
  keys in its own `SYNCED` baseline, so a row written behind it is picked
  up on the next load, never cleared.
- Not set up (no secret key) is a logged skip, exit 0 — the backup rule.
- **The page collects too** (2026-09-23, after an entry at 16:51 was
  going to wait for the 20:00 refresh): `POST /crm/intake` runs the same
  pull, and `pullIntake()` calls it on load and on `visibilitychange`, at
  most once a minute. New arrivals get a toast with **Open**; a failure is
  quiet, because the entries are safe in Supabase until the next try. The
  route takes no input and holds `_INTAKE_LOCK` so two tabs do not pull
  the same rows.
- **A possible duplicate is a hint, worked out once, at collection.**
  `intake.possible_duplicates` — same email (alternates too), same phone
  (last nine digits), same full name (two words or more) — against the CRM
  and the additions still waiting, stored on the entry as `_duplicates`,
  which Apply strips. The panel shows **Might already be in your CRM** with
  **Merge into them** (the bulk bar's `doMerge`, keeping the existing
  record) and **Not the same person**, both with Undo; the row carries a
  *duplicate?* tag. Nothing merges on its own.
- **A phone number arrives dialable** (2026-09-23): the form has a
  country picker (Netherlands first) and stores `+` and digits —
  Netherlands + `0625084017` is `+31625084017`, with no editing after. The
  national 0 comes off except for Italy (`KEEPS_ZERO`); `+` or `00` typed
  in front wins over the picker; the form shows *Saved as …* while typing.
  `intake.clean_phone()` tidies the same way server-side, and leaves a
  number with no country as typed rather than guessing one.
- **The person can pick when to catch up** — chips for a week, a month,
  three months, or a date. It becomes the contact's `follow_up`, so it is
  an ordinary reminder in Mailroom. Today to three years ahead: the form,
  `intake.clean_date()` and the table's trigger all hold that range (in the
  trigger, not a CHECK, because a check on `current_date` would refuse old
  rows on a restore).
- **Where it was filled in** (asked for 2026-09-25): the form asks the
  iPhone for a position when it opens (Guy is still holding it, so he
  answers the prompt, not the guest) and again when the page comes back
  into view; a fix older than 30 minutes is not sent. It never waits —
  no position just means none on the entry. `latitude`, `longitude`,
  `accuracy_m` are all three or none (`num_nonnulls` in the check: a
  plain range test on a NULL passes, and a half position got in on the
  first probe). A line under Add says it is noted, and only once it is.
  `to_contact()` turns it into *…through the intake form on <date>, at
  <place> (to within 18 m).* in the notes and an Apple Maps pin in
  `links`. The place name comes from `mailroom/placename.swift` — macOS's
  own geocoder, compiled on first use into `data/bin/placename` — so the
  point goes to Apple, as opening the Maps link would, and nowhere else;
  any failure falls back to the coordinates. Tests stub `place_name`.
- **Voice was tried and taken out** (2026-09-28, the same day). Three
  attempts: the phone's speech recogniser (iOS gives a home-screen web
  app none), the keyboard's microphone (did not work there either), then
  recording on the phone and transcribing on the Mac with whisper.cpp.
  The last worked in Safari but not reliably from the home screen, and
  names and addresses were not heard well enough — one misheard address
  (`space@gmail.com` for spacekadettinspace@) was sent the welcome.
  Guy: "the chances that the names and addresses are recorded perfectly
  every time is just too low." The form's columns, grant, Mac code and
  tests are gone (migration `intake_voice_removed`). If it is ever tried
  again, the lessons stand: **a spoken address must never be mailed
  without a person confirming it**; never give whisper a `--prompt` (on
  near-silence it wrote the example back as speech); iOS mutes a
  home-screen app's microphone after a change of address or a second
  getUserMedia.
- **A loose catch-up date lands on the nearest Monday** (asked for
  2026-09-28): the form's Next week / In a month / In 3 months buttons
  go to the closest Monday (`monday()`), never today or earlier; a date
  picked in the calendar is kept.
- **A web address in the notes moves to Links** (asked for 2026-09-28):
  on Save on the page (`notesToLinks`, new contacts too) and on
  collection from the form's note (`NOTE_URL` in intake.py) — out of the
  notes, onto the end of the links, once. An address still in older
  notes is drawn as a link (`linkifyNotes`).
- **`source.at`** is when the entry was made (2026-09-28); entries from
  before carry the date only in their note, and the page's `phoneAt()`
  reads either. It drives the CRM filter **From your phone · 30 days**,
  newest first, with the date as a tag. **Merged entries stay in it**
  (2026-09-28: it is the list of who to follow up after an event): a
  merge keeps the entry's *…through the intake form on <date>* note, so
  `phoneAt()` reads that note on any contact, latest date winning.
- **Where they are based is a field, `location`** (asked for
  2026-10-02): free text on the contact ("City, country"), under the
  title and company in the card, in `EDITABLE`/`EDITABLE_FIELDS`, filled
  by a merge when the kept record has none, offered from a chat
  profile's `location`. It is not *where we met* — that stays the form's
  pin. The form asks *Where you're based*, column `location`. Not one of
  the six fields synced to Contacts.app.
- **A project can be set up on the form** (asked for 2026-10-02: "when
  I am talking with someone and we talk about doing a project"). A
  switch at the bottom, *We talked about a project*, opens the opp
  dialog's fields — title, organisation, discipline, next step, when,
  notes — as `project_*` columns. **The switch only folds them; whatever is
  typed is sent either way** (2026-10-03: James King's project was
  lost because the switch was off when Add was pressed, which silently
  dropped it). Something typed with no title is refused on the phone,
  and the switch opens again to show why. On collection `intake.to_opportunity` makes it an
  opportunity at **Open**, with the entry's contact id, **before** the
  row is deleted, and only once (keyed on contact and title, so a pull
  that dies half-way does not make two). The discipline select on the
  form is a **copy** of Settings → Disciplines (`DISCIPLINES` in the
  form) — a change there wants copying; collection maps either
  spelling onto the list. **A merge at Apply moves opportunities** from
  the absorbed records onto the one kept (`store.move_opportunities`),
  since an entry is often folded into a contact already there. The
  arrival toast says *Project on the board*, and the page reloads the
  board. Migration `intake_location_and_project`; probed with the
  public key: the new columns insert, an overlong one or a project
  date past three years is refused, read is still 401.
- **Where we met on the contact card is a button** that opens Google
  Maps at the pin (`metPoint()`); the Apple Maps address stays in
  `links` as the stored form of the point.
- **A possible duplicate asks in the middle of the screen**
  (`checkDuplicates`, 2026-09-28): after the pending set loads and after
  a pull brings new entries, one dialog per entry — **Merge into them**,
  **Not the same person**, **Open both**, **Later** (until the next
  load). Same `mergeIntoDup` / `notDup` as the panel's block, with Undo.
  An entry already merged into someone or deleted is not asked about —
  `dupsOf` checks the entry itself, not only its match.
- The form wears the app's tokens (copied, not linked — it is a separate
  site), so a change of palette in `build_app.py` wants copying there.
- The contact id is the **whole** Supabase row id. A 12-character prefix
  was used first; two rows sharing it would have skipped the second person
  as "already waiting".
- **Published from a separate public repo, `Guyvk/mailroom-intake`**, on
  GitHub Pages at https://guyvk.github.io/mailroom-intake/ — this repo is
  private, and Supabase will not serve HTML. `intake/index.html` here is the
  source; after changing it, copy it there and push. It is the one `.html`
  file `.gitignore` lets through, because it holds no mail.
  **Bump `VERSION` in the form on every publish.** A home-screen app
  keeps the last copy it loaded, so the form fetches itself past the
  cache on opening and reloads into a newer `VERSION` (never over typing
  or a recording) — 2026-09-28, after the red button went on opening the
  keyboard an hour after that code was gone. `connect-src 'self'` is
  there for that one fetch.
- The Supabase MCP server is in `.mcp.json`, limited to `database`, `docs`
  and `debugging` — not `account`, which can create and delete projects.
  The SQL went in as migration `intake` on 2026-09-23 and was probed
  end to end: the publishable key gets 401 on read, return, update,
  delete and a forged id; 400 on a missing contact route or an overlong
  field.

## iPhone contacts (the Contacts.app sync)

Mailroom's contacts in Contacts.app, and through iCloud on the iPhone
(asked for 2026-09-29: "so that I don't have to manually copy/paste info
to my phone/mac"). **Settings → iPhone contacts**: a preview, then
**Start syncing**; after that a pass runs 20 s after any saved edit,
Apply or decision (`schedule_contacts_sync`), and with every refresh.

Guy's rules, and they must stay:

- **Mailroom is the source.** All of its contacts go over, confirmed or
  not. A card that is not linked to a Mailroom contact is never written
  and never comes back into the store — the phone's other ~1,300 people
  stay out of the CRM.
- **No doubles.** A contact whose email or phone (last nine digits) is
  on exactly one free card is linked to it. A name alone, several
  possible cards, or a card already linked to someone else waits in
  **Who is this?** (`review`) — *This is them* / *Someone else* — and
  gets no card until answered. Undo on each.
- **A first link joins both sides**: lists are merged, a field empty on
  one side is filled from the other, and where both have a value
  **Mailroom wins**.
- **After that, a change on the phone comes back.** `contact_cards.base`
  is what both sides last agreed; a field changed only on the card is
  pulled into the store through `store.apply_edit`, actor `contacts`,
  logged to `history` like a page edit; changed only here is pushed; both
  is Mailroom's. Lists merge by value: added on either side is kept,
  removed on either side is removed.
- **Six fields only**: name, company, job title, emails, phones, links.
  Notes, discipline, stage, follow-ups and the rest never leave the Mac.
- **Nothing deletes a card.** `mailroom/contacts_app.py` is the only
  module that touches Contacts, built like `calendar_app.py`: it reads,
  creates, and edits a card it is handed the id of (contacts_sync only
  hands it linked ids). It can take a value off a card — an email, phone
  or link — and nothing more; `test_contacts_sync.py` greps its scripts
  for any delete of a person or group. A contact deleted in Mailroom
  leaves its card as it was (`gone`); a card deleted on the phone is not
  made again (`removed`) until **Put it back**.
- **Values cross into AppleScript as argv**, never script text; several
  values of one field travel in one argument, split on control characters
  that `_clean` strips from every value first.
- **A read that looks wrong writes nothing** (`Untrusted`: more than ten
  linked cards, and a fifth of them, missing at once). **A create that
  timed out is never made twice**: its row becomes `match`, so the next
  pass finds the card it may have made by address, number or name.
- **A card that moved account is found again** (`_find_moved`, 2026-09-29,
  when "On My Mac" went into iCloud and every card got a new id): the one
  card holding exactly the fields last agreed, or failing that the same
  name and an address or number in common — only a single unclaimed
  match. Doubles make it refuse, which is right: merge them in Contacts
  (Card → Look for Duplicates) and the next pass finds the survivor.
  This Mac's Contacts had been "On My Mac", not iCloud, since March 2025;
  the first sync's cards never reached the phone until iCloud Contacts
  was switched on. A full backup from before that is in
  `~/Documents/Contacts backup 2026-09-29/` (.abbu and .vcf).
- **A backup before every pass that writes**: the six fields of every
  card, JSON, `data/contacts_backup/cards-*.json`, 0600, the last 14.
  Not a vCard export — `vcard of every person` times out on this book.
- **refresh.py asks the endpoint** (`POST /contacts/sync {run:true}`)
  rather than syncing itself: the refresh job is a `Background` process,
  to which macOS will not show the Contacts permission prompt. The serve
  job is `Interactive`, and is where the permission is given.
- `contact_cards` is its own table: not `pending` (`clear_pending()` must
  never learn about it — tested), not a contact field.
- Names split with a surname's particles kept on the surname
  (`split_name`: Guy / van Koolwijk, as his own card has it). **A company
  card only when there is no person's name, or the name is the
  organisation's own** (`is_company`) — not for every contact filed as an
  organisation. A company card with no first or last name holds *no*
  name (`from_card` gives None, "no opinion"), never "": on the first
  real pass, 2026-09-29, the empty name read as a name taken off on the
  phone and wiped four names in the store (António Chanoca, Federica
  Turrini, Chad or Carolien, MEANiX / Cosmin — restored from `history`,
  actor `contacts-fix`, and their cards turned into person cards).
- It is not one of the three mailbox writes, and not an outbound path in
  the redaction sense: no message text goes, only those six fields — but
  it does put them in iCloud, which is what was asked for.

## Bucket corrections

`mailroom/classify.py` is rules, so mail lands in the wrong bucket sometimes.
A correction is the reader saying so in the page; it is stored in
`bucket_corrections` and replayed **above every rule** by
`classify.set_corrections()`, which `build_app.py` installs before a single
message is sorted.

- **It is not a model, and should not become one.** A stored fact can be
  read, explained in one line ("you moved this here on the 22nd") and undone,
  and cannot quietly re-learn what was just corrected — worth more here than
  anything inferred from a handful of examples.
- **It is not in `pending`.** That table is proposals against contacts.json
  which `apply_edits.py` folds in and clears; a correction is neither about a
  contact nor ever applied to one, and must outlive every apply — hence its
  own table. `clear_pending()` must never learn about it.
- Scope is `message`, `sender` or `domain`, narrowest first, so a sender
  moved wholesale can still have one message pulled back out.
- The page applies corrections locally through `bucketOf()` so a message
  moves immediately; the build makes it permanent. Both use the same
  precedence, and applying a baked-in correction twice is a no-op.

## Events, and the calendar button

`mailroom/calendar_event.py` reads a date, a time and a place out of an
event mail and offers an `.ics` (asked for 2026-08-31). The button shows
only for the `events` bucket — `CALENDAR_BUCKETS`, mirrored in
`build_app.py` — because everywhere else it would be a button on mail with
no date.

- **It proposes; it does not decide.** Nothing writes to a calendar. The
  route answers with fields, the page shows them in a dialog for
  correcting, and the corrected version is what the `.ics` is built from.
  The parsing is rules and rules misread dates — one you can see and fix
  beats one you never looked at.
- **Claude fills it in — this is the THIRD outbound path** (asked for
  deliberately, 2026-08-31; the others are `summarise_chat.py` and
  `draft_reply.py`). It keeps the shape that makes those safe and must go
  on keeping it: one message at a time, only from a button someone
  pressed, and **redacted inside `build_prompt`** so no caller can skip
  it. `MODEL = "claude-sonnet-5"`, no extended thinking — this is
  extraction, not reasoning.
- **The rules stay, and stay first.** They answer instantly, so the dialog
  opens on them and the model fills in over the top while you are already
  reading; a field you have typed in is never overwritten (`data-touched`).
  They are also the fallback when the key is missing, the network is down
  or the reply will not parse, so the button always does something.
  `source` says which of the two answered.
- **What the model returns is validated, not trusted.** A date that is not
  a date, or an hour of 99, would otherwise travel into Calendar.
  `_valid_date` / `_valid_time` are the gate, and a `[REDACTED:` marker
  echoed back is defanged the way `draft_reply` does it.
- **The notes are redacted, and this is the easy thing to get wrong.** A
  calendar entry is not local: Calendar syncs to iCloud, and to Google for
  anyone with that account attached. So the body going into `DESCRIPTION`
  goes through `redact.redact_record` exactly like the two outbound
  routes. If you ever put more of the message in, it goes through there
  too.
- The `UID` is the message id, so pressing twice updates one entry rather
  than leaving two. An end before its start means past midnight. No time
  found gives a whole-day entry rather than a guessed hour.
- **"This is not an invitation" is a stored fact, not a guess.** The
  button is offered on a whole bucket, and a bucket is a rule, so it lands
  on mail that merely mentions a date. The checkbox in the dialog writes
  to `calendar_skips` — scope `message`/`sender`/`domain`, narrowest
  first, exactly like `bucket_corrections` — and the reason is the same
  one: a fact can be read, said back in a line ("you said so on the 31st,
  while looking at this") and undone, and cannot quietly re-learn what was
  just corrected. Listed under **Settings → Not invitations**, undone in
  one press.

  **Its own table, and it must stay its own table.** It is not a bucket
  correction: saying "this is not an invitation" is not saying "this
  belongs in another pile" — the mail often *is* an event announcement, it
  just has nothing to put in a calendar. And it is not `pending`, which
  `apply_edits.py` clears. `clear_pending()` must never learn about it;
  there is a test for exactly that.
- Numeric dates are read **day first** (12/09 is September): this archive
  is Dutch, Portuguese and British mail. An American sender will be read
  wrong, which is one more reason the date is shown before it is kept.

### Writing to Calendar.app

`mailroom/calendar_app.py` is **the only module that writes a calendar**,
kept separate for the same reason `mark_read.py` and `send_mail.py` are.
It can create one event and nothing else: no delete, no move, no edit of
anything already there, and no read of your events beyond the list of
calendar names.

- **Values cross into AppleScript as `argv`, never as script text.** The
  description carries a whole email body, which a stranger wrote. Building
  a script by string interpolation would be a command injection with extra
  steps — there is a test that puts `" & (do shell script ...)` in a
  description and checks nothing runs.
- **A timeout after the write is its own error.** Calendar can take longer
  than the timeout and still create the event; saying "not added" leads
  straight to a duplicate on the next press. `TimedOut` exists so
  `add_event` can say "it may have made it anyway — look before adding
  again". Seen for real on 2026-08-31, which is how the two duplicates
  that day happened.
- **`data/calendar.json` records what was added**, so the button reads
  **In calendar** and a second press asks first. Calendar has no idea two
  entries are the same event and nothing here can find or replace the
  first, so the warning is the only protection there is.
- The launchd job needs `ProcessType` **not** `Background`, or macOS will
  not show the Automation permission prompt and every call blocks until it
  times out. It is `Interactive` now for that reason.

## Remind me

`Remind me` on a message takes it out of the digest until the morning of
a day you pick, and then puts it back (asked for 2026-09-01). Stored in
`reminders` in `data/mailroom.db`, one row per message, written through
`store.save_reminder` / `drop_reminder` and reached from the page by
`POST /mail/remind` and `GET /mail/reminders`.

- **It comes back where it was, and that is the whole design.** Nothing
  reorders anything: the digest is sorted by each message's own date
  inside its bucket, so "coming back" is simply the page no longer
  hiding it. A message that reappeared at the top, out of the order you
  know it by, would be worse than not hiding it at all.
- **Not a mailbox write.** No flag, no label, no move — a reminder is a
  date and a message id. The two writes in this project are still
  `mark_read.py` and `send_mail.py`.
- **Its own table.** Not `pending`, which `apply_edits.py` clears; not a
  bucket correction, because "later" says nothing about which pile mail
  belongs in. `clear_pending()` must never learn about it — there is a
  test for exactly that, as there is for `calendar_skips`.
- **`REMINDER_HOUR = 7`, and `due` carries no timezone.** The morning
  meant is the morning where the reader is: a date on its own is read as
  UTC by every browser, and seven is before the day's first fetch at
  eight, so a message is back before the morning's mail lands beside it.
  `REMIND_HOUR` in `build_app.py` mirrors it and the two must agree.
- **A search still finds what is put off**, carrying an `until 10 Sep`
  tag. Hiding something the reader cannot then find is how mail gets
  lost. Everywhere else it is not drawn, and every count on the digest is
  taken after that filter, so nothing on the page counts deferred mail.
- **Baked into the page and refreshed on load.** `build_app.load_reminders()`
  puts them in `DATA` so the first paint is already right; the fetch on
  load wins, because the store is the copy shared between machines. A
  missing or unreadable store is not a build error.
- A reminder that has landed stays in the table until it is cleared,
  which is what the **back** tag on the row is read from and what the
  **Already back in the digest** list in Settings clears.
- **Two gestures on a row in Settings, and the same two on the
  notification** (Settings 2026-09-01, the toast 2026-09-11): the name
  opens the contact card docked on the right, **Open mail** opens the
  last mail you sent them, and it is disabled — not hidden — when there
  is none. The toast's name opened the mail at first, on the theory that
  it had no room for both; it did, and a name that opens Mail in one
  place and the card in another is a name that means two things.
- **A subject is one line and then an ellipsis**, with the whole of it on
  hover. Wrapping made every row in the list a different height.
- **Settings → Reminders holds both kinds** (asked for 2026-09-01):
  the dates put on people first, the mail put off second. They are stored
  in completely different places — a follow-up is a local edit against a
  contact, a put-off message is a row in `reminders` — but they answer one
  question, *what have I told myself to come back to?*, and splitting that
  across two screens is how one of them gets forgotten. Two lists, one
  section, and each row says which it is by what it offers: **Open** and
  **Done** on a person, **Bring it back now** on a message.
- **The notification can open the last mail you sent them** (asked for
  2026-09-01): a date on a person is nearly always "pick this back up",
  and what you pick up is the conversation. `attach_last_sent()` puts the
  message id on each contact at build time out of the *sent* half of the
  archive — six months of it, not the fortnight the digest shows — and
  **Open mail** hands it to `openInMail`, the same one-line hop the
  digest rows use. Cc counts as having written to someone. With nothing
  ever sent to that address the button is disabled and its title says
  why: a button that cannot do its one job should say so, not vanish.

  **The id it stores is `message_id_raw`, never `message_id`.** The
  lowercased one opens nothing and Mail says `MCMailErrorDomain error
  1030`, which reads as "the message is gone" when it is sitting in the
  mailbox. `raw_message_id()` in `normalize.py` says exactly this and it
  was still got wrong here first — every one of the 61 links failed,
  because pr.co writes its ids in uppercase hex. Anything else that hands
  an id to a mail client goes through the raw one too.
- **Filtering the CRM to reminders shows the dates.** `remindersShowing()`
  adds a sortable Reminder column for those two filters only, and the
  table widens rather than squeezing the rest; everywhere else it would
  be an empty column on two hundred rows.
- **A date on a contact is set in the panel's standard view, not in the
  form** (asked for 2026-09-01). It writes straight through with
  `patchContact` — the call **Done** on a reminder already used — because
  that mode has no Save button and a date sitting in an invisible draft is
  a reminder you think you set and never get. It is the one field that
  works this way; everything else in the panel is still Edit and Save.
  `reminderNew()` no longer has to open the form to reach it.

## The pipeline

**Pipeline** is a fourth tab (asked for 2026-09-11): a board of five
columns — Reminders, then Open, Talking, Waiting on them, Closed — where a
card from the second column on is an *opportunity*: who it is with, what
it is, the next step, when, and notes. Stored in `opportunities` in
`data/mailroom.db`, written only through `store.save_opportunity`,
reached by `POST /pipeline/save` and `GET /pipeline`, and baked into the
page by `build_app.load_opportunities()` the way reminders are.

- **The Reminders column is not stored anywhere new.** It is the dates on
  contacts and the mail put off with *Remind me*, drawn as the stage
  before there is anything to write down. A card there is dashed because
  it is not a record yet; **Make it an opportunity** is what makes it
  one. A put-off mail whose sender is not a contact says so when pressed
  rather than hiding the button.
- **Promoting moves the date.** The draft opens in the panel with the
  contact's follow-up date and last mail already on it, and when it is
  added the contact's own `follow_up` is cleared through `patchContact`
  — the same date listed twice, once bare and once with context, is the
  muddle the tab replaces. The title is the one thing only the reader
  can write, so the draft will not add without one.
- **Its own table, and it must stay its own table.** Not a contact field:
  a contact can carry several, and the sheet's old `stage` text — one
  word per person — was exactly the thing that could not say what the
  work was. Not `pending`: a stage moved on the board is real the moment
  it is moved, not after an apply. `clear_pending()` must never learn
  about it; `test_pipeline.py` checks that, as the reminders test does.
- **The store validates, the page does not.** An unknown stage, a closed
  row with no outcome, a date that is not one, no title, no contact — all
  refused with a 400 the page shows as *Not saved*, then redraws from what
  the store holds. `OPPORTUNITY_FIELDS` is the allowlist of what a body
  may set; anything else is dropped before it can become a column.
- **Putting one away is Closed with an outcome** — *Won*, *Lost*, *Not
  now* — and the row stays readable; reopening clears the outcome and
  `closed_at` together. Every write is logged to `history`.
- **The button on a card archives; it does not delete** (asked for
  2026-09-28: "when deleting a project, it should go into an archive and
  still be in the contact card as an old project"). **Archive
  opportunity** — the wide red-outlined button at the bottom of the opp
  card, `--error-rgb` for the outline — calls `store.archive_opportunity`,
  which stamps `archived_at` and touches nothing else: the row, its notes,
  its files and its history all stay. No dialog, because nothing is lost;
  the toast is sticky with Undo, and `unarchive_opportunity` (**Back on
  the board**) puts it at the bottom of the column it was in.
  - **The store sends every row; the page splits them.**
    `load_opportunities` includes archived rows with `archived_at` set,
    and `takeOpps()` puts them in `ARCHIVED`, so `OPPS` — the board, its
    counts, the due toasts, Opp ✓ on the digest — never sees one. Every
    place that takes the store's answer goes through `takeOpps`, not
    `OPPS=`. `order_opportunities` leaves archived rows out of a column's
    ranking.
  - An archived opp opens as itself, read-only (`oppArchivedView`):
    what it was, where it got to, notes, files, Open mail, **Back on the
    board**. To edit one, bring it back first.
  - The one archived row from before this is *Portfolio follow-up*
    (Matthew Sodomsy), deleted on 2026-09-13 and restored into the
    archive from its history row on 2026-09-28. The five other deletes
    in history were test rows and stay deleted.
- **Hard delete survives only as Undo on a just-made opp.**
  `POST /pipeline/delete` (still `confirm: true`) and
  `store.delete_opportunity` — whole row and attachment rows to
  `history` first, files set aside under
  `data/attachments/.deleted/<opp id>/` — are reached from the page only
  by Undo on the *On the board* toast: a row that existed for seconds has
  nothing worth archiving. `restore_opportunity` and
  `POST /pipeline/restore` still read a delete back out of history; the
  page no longer calls them. **Nothing prunes `.deleted`.**
- **`PIPELINE_STAGES` and `OUTCOMES` are closed lists in `store.py`,
  mirrored in `build_app.py`** with the words the board uses. Not the
  sheet's old words (JOB OPPS, LEADS, PROBABLY NOT): Guy said those had a
  different context and are not to be carried over. `test_pipeline.py`
  checks the two lists agree, in order.
- **The board moves; the panel edits.** ◀ ▶ on a card, or dragging it
  to a column, is one write of one field, and into Closed it asks for
  the outcome on the card first, because "closed" without knowing how
  is the one thing that column cannot say. Dragging carries an id and a
  kind, nothing else, and the drop does exactly what the button would —
  a reminder dragged into a column opens the dialog with that stage
  seeded. Clicking a card opens the opp docked on the right (below);
  in its form every field writes through on change, so there is no
  Save button, only Done. Choosing *Closed* in the panel's
  select holds the row as `_closing` until an outcome is picked; the
  two go to the store together.
- **One dialog makes one, from wherever it starts** (`oppDialog`, asked
  for 2026-09-11): **+ New opportunity** in the header with nothing
  filled in, **Track** on a digest message with the sender and subject,
  **Make it an opportunity** on a reminder with the contact and the
  date. The contact is picked by name from a datalist over the CRM and
  the store gets an id, never a typed name — an opportunity cannot be
  with someone who is not a contact, and a sender not in the CRM is
  pointed at **+ CRM** first. **Or added in the dialog** (asked for
  2026-09-13): *Add a new contact* under the picker swaps the *With*
  field for name, email and company, and `addOppFromDialog` makes the
  contact through `makeContact()` — the same call the CRM tab's form
  uses, so it is a hand-added contact in `ADDED`, waiting on Apply like
  any other — and then saves the opp against its id. Name or address,
  one is enough, the same rule as the form. The contact is made first
  because the store wants an id, so a refused opp leaves a contact you
  can see; the toast says so either way and **Undo withdraws it** along
  with the opp, unless another opp has taken them since.
  `readOppDialog()` carries everything typed across the switch between
  the two faces and across a refusal. `modalPick` closes the dialog
  before the handler runs, so the values are read first and a refusal
  reopens it with them still in. The panel lists a contact's opportunities and
  edits them; it does not have its own draft form any more.
- **A card leads with what it is**, the contact under it, smaller, with
  the due tag on that line, and the organisation under that. A reminder
  card has no title and leads with the name. The contact line's class is
  `pwith`, not `sub` — `.sub` is the page subtitle and carries a 24px
  margin, which is how the first version got a gap in every card.
- **The organisation is the contact's company unless the opp says
  otherwise** (`organisation`, asked for 2026-09-11). Set on the opp it
  stays with the opp, so a person who moves company keeps the work filed
  where it happened; empty means "whatever the contact says now".
  `oppOrg()` is the one place that rule lives.
- **Cards order within a column, and the order is the reader's**
  (`rank`, asked for 2026-09-11). Dropping onto a card puts the dragged
  one above it; dropping onto the column puts it last. It is one write
  of the whole column — `POST /pipeline/order` with the ids as they now
  read, `store.order_opportunities` — rather than a rank per card, so a
  drop cannot leave two cards claiming one place. A row that changes
  column on the way changes stage with the same rules as a save, and
  Closed cannot be entered through it because the drop did not ask for
  an outcome. `rank` is deliberately not in `OPPORTUNITY_FIELDS`: the
  page never sets it on one row. A new row, or one that changed column
  by button, goes to the bottom. `add_missing_columns` adds
  `organisation` and `rank` to a store from before them.
- **A card opens as itself** (asked for 2026-09-11, "the contact card
  shows up, not the opp"): `panelMode='opp'` is a third drawer mode
  beside view and edit. `drawOppPanel()` is the opp's own editor and
  nothing else: **the contact is a field under the title** — *With*,
  the name in an input like the fields around it, **Contact** beside
  it — and **Archive opportunity** (was Delete) is the last thing in the card (asked
  for 2026-09-13; the contact's details had been a block *under*
  Delete, and "first what the opp is, then the contact" is the order).
  No company, email or phone on the opp: **Contact** is the way to
  those. It was a name link with Change, then a field with Change and
  Contact, then this, all on the same day: "when I start typing
  someone's name it should change" — so the field is the picker and
  there is no button for it.
  The name link on a card still opens the contact. `OPP_FOCUS` names
  the opp; `closeContact` clears it.
- **An opp opens to read, with Edit, like a contact** (asked for
  2026-10-13: it opened straight into the form with no Edit button, so
  it read as a different kind of panel and Guy took it for not
  editable). `oppView()` is the card — With (a link to the contact),
  Where it is, Next step, When, Notes, Files, the file drop, Open mail,
  Archive — with **Edit** in the header (`#dEdit`, routed by
  `enterEdit()` to `enterOppEdit()`). `oppEditor()` is the form, as
  above; the footer's button reads **Done** (`#dSave`, routed by
  `saveContact()` to `leaveOppEdit()`) because the fields have saved
  already. `OPP_EDIT` is the flag; opening an opp, going back to the
  contact and closing the panel all reset it to the card.
- **A card whose contact the tab has not loaded yet still opens**
  (2026-10-13, Nana's 7BP): a form project lands on the board through
  `loadPipeline()` while its contact comes through `hydrate()`, and the
  board could draw first. `openOpp` fetches the pending set once and
  retries rather than doing nothing; `hydrate()` redraws the board.
- **Clicking away saves and closes the panel**, contact or opp, docked
  or not (asked for 2026-10-13; the scrim only covered the CRM tab, so
  a docked panel stayed open whatever you clicked). A capture-phase
  `pointerdown` notes what was open; after the click's own handlers
  have run, the panel closes through `guardedClose()` only if the same
  contact and opp are still showing — so a click that opens another
  card or name switches the panel instead. Not away: the drawer,
  dialogs, toasts, the scrim (it closes on its own), and a selection
  that started inside the panel. The focused field is blurred first so
  an opp field's `change` saves it.
- **From the contact card**: **+ New** in the panel's Pipeline section
  opens the dialog with them filled in. Below it, **one line per
  opportunity** (`oppLine`: title, stage or outcome, the next date or
  step, **Open**), and pressing a line opens the opp as itself (asked for
  2026-09-28). Then **Archived · N**, the same lines, quieter. The card
  no longer carries a full editor per opp: the opp panel is the editor
  and the card is the way in. (An **On the board** button that
  filtered the board to theirs was there for an hour on 2026-09-11 and
  taken out as redundant once a card opened as itself.)
- **No arrows on a card** (asked for 2026-09-11): dragging is the way a
  card moves. `moveOpp` stays for the outcome prompt a drop into Closed
  needs, and **Reopen** stays on a closed card.
- **A discipline is a 2px line along the top of the card and nothing
  else.** `discipline` on the opp, the contact's when empty — the same
  rule as the organisation, in `oppDisc()`. The colour is data:
  `DISC_COLORS` fixes the five the CRM already knows and `discColor()`
  hashes any other name onto a palette, so a discipline typed today has
  the same colour tomorrow without anyone assigning it. It is set as an
  inline style, the way bucket colours are, not as a stylesheet rule
  per name. The header's discipline select filters every column, the
  reminders by their contact's discipline; a put-off mail whose sender
  is not a contact of that discipline drops out.
- **The discipline list is in the store, under Settings → Disciplines**
  (asked for 2026-09-11): name and colour, in `meta` as `disciplines`,
  through `GET`/`POST /settings/disciplines` and
  `store.save_disciplines`, which lowercases and refuses anything that
  is not a slug and a `#rrggbb`. Unset means the page's built-in five;
  the first save writes them out explicitly. Taking one off the list
  does not touch the opps or contacts carrying the word — they keep it,
  with a hashed colour. **A rename follows through** (asked for
  2026-09-11): `store.rename_discipline` changes the list entry and
  every opp carrying the name in one transaction, and the page writes
  an ordinary local edit on each contact carrying it — a contact's
  discipline is a CRM field that goes through `pending` and Apply, so
  nothing renames a contact behind that gate. The toast says how many
  of each. **The discipline on an opp is a select**, not a typed field,
  with the empty choice reading *Contact's — regen* so what empty means
  is on the control. **Names keep their case and may carry dots** —
  "PR.co" was the first one asked for, and a lowercase-slug rule refused
  it. `discKey()` on the page and `lower()` in the store are where the
  matching happens; `discLabel()` turns a key back into the list's
  spelling. **The list is fetched on load**, because the page is only
  rebuilt when a source file changes and a rename in the store is not
  one — the first rename showed up in the route and not on the page.
  **The contact card and the CRM filter read the same list** (2026-09-23:
  both still used the page's built-in five after the list was edited, so
  new contacts were getting `pr_co` a fortnight after it became PR.co).
  `contactDiscOptions()` is the card's select — the list in its order,
  plus the contact's own value marked *(not in Settings)* when it is off
  the list, so opening a card never quietly changes it. The filter lists
  the Settings names, then anything still carried, by key. `DISCIPLINES`
  is now only the default for a store that has never saved a list; a list
  that changes goes through `disciplinesChanged()`, which redraws all of it.
- **The contact on an opp can be changed by typing in the *With*
  field**: it is a picker over the same labels as the dialog, filled on
  focus so a contact added a moment ago is in it, and a pick that names
  a contact moves the opp through `changeOppContact`. Anything else —
  a half-typed name, a stranger, nothing — goes back to who it was on
  blur, **quietly**: a field you clicked into and left is not a mistake
  worth a toast. `data-moving` stops a datalist pick, which fires
  `input` and `change` both, saving twice. All because the first real
  opp went onto the wrong person (asked for 2026-09-11). The picker
  matches what is typed against the name **as saved**: a contact
  saved as "Fipa" is not found by typing "Fil", which is how that
  happened. `contactPickLabels()` builds the list fresh each time, so a
  contact added a moment ago is in it.
- **The digest button reads + Opp**, and *Opp ✓* once it is there
  (2026-09-11, after *Track* and *+ Pipeline* both read wrong). Guy's
  word, and the same shape as + CRM beside it.
- **Files on an opp** (asked for 2026-09-11, "add a proposal to the
  card"). `attachments` is its own table and the bytes live under
  `data/attachments/<opp id>/` under a name the store chooses — the id
  plus the extension — so a name the reader gave cannot be a path and
  two `proposal.pdf`s cannot collide. Written through a temp file and
  `os.replace` before the row exists. `POST /pipeline/attach` takes the
  file as base64 in JSON like a chat export does; `GET /pipeline/file`
  serves it back.
  - **The kind is a closed list, `ATTACH_KINDS`, and it is the store's
    call, not the browser's.** The file is served from the endpoint's
    own origin, so an `.html` attachment would be a page running as the
    endpoint; it is refused, not renamed. The served `Content-Type`
    comes from that list and `nosniff` holds the browser to it. No CSP
    `sandbox` on the response: it also blocks plugin content, which is
    what the PDF viewer is.
  - **Removing a file was the one removal in the pipeline** until the
    delete above (2026-09-12). A wrong PDF must be removable; the row and
    the bytes go, the history keeps what it was. It asks first.
  - **Their own backup kind, `files`** (decided 2026-09-11), not part
    of the CRM one: the CRM is 0.1 MB and changes on every note, a folder
    of decks is tens of MB and changes when a deck lands. `--all` and
    `--files` write it only when the folder's fingerprint (path, size,
    mtime of every file) differs from the stamp left by the last one, so
    a note typed is never a deck re-uploaded; `KEEP_FILES = 4` copies,
    since each is whole. `refresh.py` asks for it on every run.
  - 25 MB, `MAX_ATTACH_BYTES`, mirrored as `MAX_ATTACH_MB` on the page
    so a big file is refused before it is read.
  - **Dropped anywhere on the panel, like a chat export** (asked for
    2026-09-11). The drawer's one drop handler routes on the mode: with
    an opp open (`oppDropTarget()`) every dropped file goes onto it;
    otherwise it is the chat export, as before. Several files drop at
    once; a chat export is still one.
- **The panel's header has the way back** (asked for 2026-09-28): with
  an opp open, `‹ <contact name>` (`#dBack`) sits before the title and
  returns to that contact's card; the × still closes the panel.
- **Settings → Archived projects** lists `ARCHIVED`, newest first, with
  **Open** and **Back on the board** (`archivedListHtml`).
- **Opened from the board, the panel is about the work**: *From the
  import* and the chat drop are left out, because that view is reached
  from a card, not from the CRM. Everywhere else the panel is unchanged.
- **A due opportunity is a toast that says the next step**, which a bare
  date on a person never had. **Done** on it clears the date and only the
  date; the step stays on the card until changed there. A closed row
  never nags.
- **`message_id` is the raw id**, kept exactly as given: it is what
  **Open mail** hands to Mail, and lowercasing it is what breaks the link
  (see Remind me). With none, the card falls back to the contact's
  `last_sent`; with neither the button is disabled, not hidden.
- **The columns have a fixed width and the board scrolls sideways —
  the board, not the page.** `header` is `position: sticky`, which holds
  only vertically, so a page wider than the window carried the header
  off to the left with it; `.board` is the scroll container instead and
  the header stays put (asked for 2026-09-11). `body.boardwide` goes on
  for this view alone and gives `main` a left margin that clears the
  toast column; docked, `.board` gains the panel's width as right
  padding, so the covered columns scroll out from under it rather than
  the board squeezing itself to fit beside it ("so I can peek under
  it").
- **The search box in the header filters every column**, reminders
  included, on name, title, next step, notes, company and address.

## A toast after something you did carries Undo

Guy's rule, stated 2026-09-12 after the first delete needed one: **when
a press produces a toast, the toast has an Undo button.** `notify()`
takes `action:{label:'Undo', fn}`, and that is the shape — the same
press that reports the change offers the way back, on the toast, not in
a Settings list somewhere else.

- **Undo means the store goes back to what it was**, through the same
  route or an inverse one that exists for the purpose: Deleted →
  `/pipeline/restore`, Put off → drop the reminder, Moved → the previous
  bucket, Candidate removed → the list as it was. The page never fakes it
  locally.
- **A toast for a change that cannot be reversed simply has no
  button.** Not the words "cannot be taken back" — Guy asked for those
  to be left out (2026-09-12); the absence of the button is the message.
  There are only a few: a mail sent (`Sent`, after the undo window), a
  mailbox marked read (marking *unread* is not one of the three
  permitted writes), an event put into Calendar.app (`calendar_app.py`
  can only create). Do not add an Undo that widens a write module to
  make it possible.
- **A toast that carries Undo is sticky, or its timeout is the undo
  window and it says so** (the send countdown). One that vanishes in
  five seconds with the only way back on it is the mark-read toast bug
  again.
- Error toasts (`kind:'bad'`) report that nothing changed and need no
  Undo; the Undo belongs on the success.

Audited and retrofitted 2026-09-12. Still without one, each a decision
rather than an edit: *Applied* (undo is a backup restore), *Mailbox
added* (`roster.py` has no remove), *Renamed* discipline (the contact
half goes through pending).

## Settings is a list and folded sections

`renderSettings()` renders `settingsSections()` — `{id, title, badge,
body}` — into a sticky list on the left and folded cards on the right
(asked for 2026-09-01). Adding a section means adding one entry to that
array and nothing else.

- **A heading folds its own section; a line in the list opens that one
  and folds the rest.** Two gestures on purpose: the first is for
  reading two things at once, the second is "take me there", and it
  keeps the overview an overview rather than the long column it
  replaced. Which are open lives in `PREFS.settingsOpen`, and nothing is
  open the first time.
- Folding toggles classes rather than re-rendering: a rebuild here
  re-fetches the Sent list and the credentials, which is a lot of work to
  hide four lines.
- **Practical at the top, technical at the bottom** (asked for
  2026-09-01): Reminders, Handled and Display first; Credentials, Source
  data and the capability notes last. The array order is the order on
  screen, in both columns.
- **The list on the left is names only, in bold.** It carried each
  section's badge at first, which said every number twice and turned a
  way in into a table. The numbers live on the cards.
- **`sec` / `sechead` / `secbody`, not `chead` / `cbody`.** Those two are
  already the CRM list header and the credentials sub-blocks, and the
  first version of this quietly inherited `text-transform: uppercase`
  from one of them. The gotcha below about generic class names is the
  same lesson one layer along: check the name is free before styling it.
  Renaming *away* from a shared name has the same trap in reverse: a
  blanket `class="chead"` → `class="sechead"` also renamed the CRM's own
  column header, which lost its grid and its sticky and came back as a
  row of boxed buttons. Rename the occurrences you meant, and look at
  the other tab.
- The badge on a line is the one number that says whether the section
  wants looking at. Sent and Credentials fill theirs in after their
  fetch, through `setSettingBadge`.

## The schedule

Mail is fetched every 15 minutes, at :00, :15, :30 and :45, by launchd
(asked for 2026-12-15; four times a day before that).
`install_agent.install_refresh()` installs that job without restarting the
endpoint. **Backups do not follow the fetch**: `refresh.backup_due()` allows
one every four hours, because `backup.py` keeps 14 copies and one per fetch
would leave three and a half hours of history. `test_refresh.py`.

**A quiet run is a cheap run** (2026-12-15). A full one takes over 1.5 GB
and rewrites every cache, the archive and the page, and three in four find
no mail. Each route lists ids and unread flags first; when
`cache.fingerprint()` matches `data/fetch_state.json` for every account, the
run stops there, stamps `data/fetch_checked.json` and skips the build. The
state is written after `messages.json` and carries its mtime and size, so an
archive that changed behind it means a full run, as does one over six hours
old. **Anything new that a record depends on and the server can change
belongs in the fingerprint**, or it will not be noticed. Data files are
written as ASCII JSON: one emoji otherwise costs four bytes a character for
the whole file, in every process that reads it. `test_quiet_fetch.py`.

**A tab that comes back catches up** (`cameBack()`, asked for 2026-12-15).
On load, on `visibilitychange` and on window focus it asks `GET
/mail/fetched`; newer mail reloads the page in place, and mail more than
five minutes old is fetched first. `holdReload()` is what keeps that safe: a
draft, an open message or panel, a filter, an Undo on screen, or any click
since coming back turns the reload into a *New mail is in* notification.
**Anything new that lives only in the page belongs in `holdReload()`.** A
page left alone still polls nothing.

## Backups

`backup.py` writes three encrypted files into the Dropbox folder — the CRM
(~0.1 MB), the mail archive (~14 MB) and, when it has changed, the files
attached to opportunities. Separate because they change at completely
different rates, and one combined file would re-upload the whole archive
because you edited a note.

- **Never sync the live database.** Dropbox copying a SQLite file mid-write,
  with a WAL beside it, produces one that will not open. `store.snapshot()`
  uses SQLite's own backup API, and refuses a connection with an open
  transaction because the backup call deadlocks rather than failing.
- **Encrypted before it is written**, AES-256-GCM with a scrypt-derived key.
  This is what exempts a backup from the redaction TODO below: nothing
  readable leaves the machine, so the archive stays complete and truthful.
  GCM authenticates, so a damaged or altered backup refuses to restore rather
  than restoring quietly wrong data.
- **`.env`, `credentials.json` and `token_*.json` are never backed up** —
  `token_write_*` can send mail. The file list is an allowlist and `NEVER` is
  re-checked on the way into the tar and on the way out, so a secret added
  later is excluded by default. Credentials are re-minted on a new machine
  with `authorise_write.py`; that is the only correct way to move them.
- The passphrase lives in the macOS Keychain (`mailroom-backup`), not `.env` —
  a key stored next to what it protects is not protecting it. Without one,
  `refresh.py` logs a skip rather than failing.

## Redaction, and the two paths off this machine

**Built, and load-bearing.** `mailroom/redact.py` is the pass that was once a
TODO here. Real mail in this archive contains live credentials — confirmed:
the "Samenvatting situatie hosting Antagonist" thread quotes a hosting
control-panel login and password in a reply chain — so nothing containing
message text may leave without going through it.

**Exactly two things send message content off this machine.** Both are
pressed deliberately, on one thing at a time, and both redact first:

- `summarise_chat.py` — one WhatsApp transcript, for a CRM profile. Reached
  from the page by **Summarise chat**, or `GET /crm/summarise`.
- `draft_reply.py` — one archived message, for a reply draft. Reached by
  **Draft a reply** on a message, or `POST /mail/draft-reply`.

Adding a third is a decision, not an edit. What makes these two safe is that
each is per-item and redacted inside the function that builds the prompt —
so there is no path to the API that skips it. Keep that shape: **redaction
belongs in `build_prompt`, not in the caller.** A caller that can forget is
a caller that will.

**Draft a reply no longer confirms before each call** (asked for
2026-08-29). The button press is the deliberate act; a dialog on every
draft was friction on the ordinary way of starting a reply. What must not
go with it is the disclosure *after*: the note under the box says what was
removed before sending and what the model left for you to fill in, and
Settings still names both outbound routes. The chat summary keeps its
dialog, because that one sends a whole conversation rather than one
message, and it is pressed rarely enough that asking costs nothing.

The four openings — Acknowledge, Yes will do, Need more, Not now — are
drafts too now, each with a stance from `draft_reply.INTENTS`. **The intent
is a key into that dict, never text passed through**; an unknown one is
treated as no intent. That is what stops the page, or anything that can
reach the endpoint, appending its own instructions to the prompt. If the
call fails the canned sentence goes in instead, so the button always does
something.

They are written **ahead of the press** (asked for 2026-08-29), by
`/mail/openings`, which returns all four in one call — a quarter of the
requests, and four replies written together rather than four that have
each read the message alone. This is the only thing in the project that
calls an API without being pressed, so three limits hold it in:

- **Needs you only, and only mail still waiting on you.** That bucket is
  mail from an address you have written to; spending four sentences on a
  newsletter spends money for nothing.
- **Cached, in `mailroom.openings.v1`, keyed by message and language.**
  The page is rebuilt for every request, so without the cache a reload
  would pay again for sentences it already had. Capped, oldest evicted.
- **A switch in Settings** (`autoOpenings`), because a preference that
  spends money on its own has to be one you can turn off. With it off the
  four buttons ask when pressed, which is where they started.

One request at a time, and the queue stops on the first failure: if the
key or the endpoint is gone, the next twenty will fail the same way.

`draft_reply.py` writes nothing, to any mailbox or any file. A draft is text
in the reply box with the same standing as the four canned scaffolds, and
sending is still `send_mail.py` with the whole message and the recipient on
screen. "Never auto-drafted" on the digest stays true because nothing calls
it on its own. It also refuses a draft that echoes a `[REDACTED:` marker back,
because that text would otherwise be pasted into a real mail.

What redaction covers, and what it does not:

- Fields: `body_text`, `body_raw`, `body_html`, `snippet` and `subject` —
  `OUTBOUND_FIELDS`. Every field that could be transmitted, not just the
  primary body.
- Kinds: passwords following a label (`password:`, `wachtwoord:`, `pwd`),
  control-panel credential blocks, API keys and tokens (high-entropy
  strings, `sk-`/`ghp_`/`AKIA` prefixes), one-time codes, IBANs, addresses,
  and anything adjacent to a login URL.
- **On the outbound path only.** The stored archive stays complete and
  truthful; `data/` is never mutated. `redact_record` returns a new dict.
- Typed markers (`[REDACTED:password]`), so downstream reasoning can tell a
  redaction happened and what kind — and so the page can show a tally.
- **It is best-effort and must be described that way.** An unlabelled secret
  can pass through. Never write copy that reads as a clean bill of health;
  state what matched, which is all that is actually known.
- `body_text` already strips quoted chains, removing the Kees password by
  side effect. **Do not rely on that** — it is a formatting heuristic, not a
  security control, and `body_raw` retains everything.
- Test with fixtures (`tests/fixtures_redaction.py`), never with real mail
  pasted into a test file.

### The contact panel's header lines up with the page header

`.dhead` takes `min-height: var(--hdr)` with `box-sizing: border-box`, so
the rule under the panel's title and the rule under the page header are
one line across the top of the screen rather than two ten pixels apart
(asked for 2026-09-01). `--hdr` is the header's *measured* height — it
wraps to two lines on a narrow window — which is why this is a variable
and not a number. `min-height`, so a long name can still push it taller.

**`header` carries a `min-height` of its own for the same reason.** It was
a pixel shorter on Settings, where there is no search box, so `--hdr` went
stale on every tab change and the two rules were a pixel apart again — and
a pixel apart is still a broken line. Fixing it in the stylesheet beats
re-measuring on each tab switch: one height across the app is a thing you
can read, and a measurement that has to be re-run in a new place is a
thing the next change will forget. (A `ResizeObserver` was tried and taken
out: the `resize` and font-load listeners already cover the case where the
header genuinely changes height, and an observer written as
`new ResizeObserver(...).observe(...)` — with nothing holding the
observer — is collectable.)

## The design, and night mode

The design is **Kinetic Utility** (`design/kinetic_utility/DESIGN.md`, with the
two mockups it came from): a pale ground, white cards, corners at 4px, panels
separated by 1px outlines rather than shadows, and one action blue spent only
on things you can press. It replaced the original dark mint-accented page on
2026-08-30 — that one is gone from the build, and recoverable at commit
`71a006e` if it is ever wanted back.

**Settings → Display → Night mode** offers light, dark and match-my-system,
stored in `PREFS.appearance`. Light is the default: the design is a light one,
and someone who has never touched the control should see it.

- **Dark is one block of colour overrides on `:root[data-appearance="dark"]`,
  and nothing else.** Radii, fonts and every rule in the file are shared. No
  markup, layout or handler knows which ground is showing.
- **`system` is resolved in JavaScript, not in a media query.** It becomes
  light or dark at the moment it is asked — in the head script and in
  `applyAppearance()`, deliberately the same three lines — so the stylesheet
  needs one dark block instead of the same values written twice. A
  `matchMedia` listener keeps following the OS while the page is open.
- **No CSS rule may hardcode a colour.** Every colour, focus ring and floating
  surface goes through a token, or it survives into the ground that cannot use
  it — which is exactly how the toasts and reminders came out as black slabs
  with black text the first time the page went light. If a value needs several
  alphas, name the RGB triple (`--warn-rgb`) rather than one token per alpha.
- The attribute is **`data-appearance`, not `data-theme`**, because
  extensions that force dark mode set `data-theme` on `<html>` — and this
  project has already lost an hour to an extension styling the page from
  underneath (see Gotchas).
- Applied **in the head, before first paint**. Doing it with the rest of
  `PREFS` at the bottom of the page is a white flash on every load for anyone
  reading in the dark. An unreadable store or an unknown value gives light.
- Bucket colours still come from `classify.py` and were picked against a dark
  ground, so the light side asks for `--dot-edge` to contain the palest of
  them. That is the ground's business; do not restyle the buckets.
- **Fonts stay `local()`-only.** The system asks for Geist, which is not
  installed here and is *not* fetched — it falls through to Inter. The page
  makes zero network requests, and that is the point.

## Working practice

**Running the app.** `scripts/dev.sh` is the only supported way to start the
server while working on it. Never start `serve.py` directly, and never leave
one running in a background shell at the end of a session: an orphaned
process holds port 8765 and keeps serving the code it started with, while the
next one fails to bind and the wrong thing gets debugged. If Guy reports that
changes are not showing up, check that first (`lsof -i :8765`) before
anything else.

Normally the endpoint runs under launchd (`com.guyvankoolwijk.mailroom.serve`,
`KeepAlive`), which holds the same port; `dev.sh` stops that job while it runs
and starts it again on the way out. If it is ever killed with `-9`, put it
back with
`launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.guyvankoolwijk.mailroom.serve.plist`.

`dev.sh` also sets `MAILROOM_DEV=1`, which is what makes the page reload
itself: `config.dev_mode()` gates the `/__dev/version` route and the
one-second poller `build_app.py` writes into the page. Both are absent from a
page built without it — a page someone is *using* polls nothing. Editing
`serve.py` or anything in `mailroom/` restarts the server; editing
`build_app.py` reloads the browser, because the page is generated and that
file is its source.

The `no-store` headers are **not** gated on the flag and must not become so.
The page is rebuilt for the request that asks for it, so a browser allowed to
reuse a cached copy would silently undo that — the bug all this exists to
stop, in the one place it would be hardest to see. The JSON routes have
carried `no-store` far longer, and answers about live mail should not be
cached either.

**Work on the branch already checked out in `~/Mailroom`, and do not create
git worktrees.** Three accumulated unwatched, each holding a branch whose work
had already landed, and one stayed locked by a session that outlived it, so
clearing them was archaeology rather than a decision. One checkout also keeps
the code being edited and the code being served the same thing. If work ever
does land on another branch, say so plainly at the end of the session — which
branch, and what is on it.

## Gotchas

- `cryptography` is pinned `<43`: no wheel for this x86_64 macOS, and building
  it needs Rust + OpenSSL headers. Python 3.11 (`./venv`), not the system 3.9.
- Progress output is line-buffered explicitly in `fetch_mail.py:main()`;
  without it a long fetch looks hung when stdout is not a tty.
- `guy@spacekadett.de` had permanent delivery failures in Aug 2026, so it is
  marked `expect_recent_mail: true` — an empty or stale inbox warns loudly
  instead of reporting a clean zero. Do not "fix" that by removing it.
- **The send and mark-read paths read a cached index, not the archive.**
  `data/messages.json` is 56 MB and parsing it costs ~1.4s, which was
  being paid on every send and every Handled press *before* the reply was
  queued — so pressing Send looked for about five seconds like nothing
  had happened. `serve.archive_headers()` keeps the headers only (the
  bodies are all of the size and none of the use on this path: ~5 MB
  instead of 56 — `body_text` is 2.0 MB of the archive while `body_html`
  is 36.6 and `body_raw` 9.4, so the cheap body is cached and the
  expensive ones are not) and is keyed on the file's **mtime and size**, so a fetch
  landing invalidates it at that moment. This is a cache on the one path
  that decides who receives mail — if you touch it, keep the staleness key
  as strict as this and keep the test that a changed archive is picked up.
  `warm_archive()` primes it at startup and after a page rebuild, off the
  request path, so even the first send does not pay; priming is
  best-effort and silent, because a cache that fails to prime is not an
  error, just a slower next call.
- **`inbox_days` is retention; `digest_days` is what you read.** They
  were one number until 2026-08-31, when the window went from 14 days to
  180 so message-and-reply pairs accumulate for a model later — at a
  fortnight only 17 of 2,226 sent replies could be paired with the mail
  they answered, and **nothing can backfill that**: mail that ages out
  before it is fetched is simply never kept. Widening the window alone
  would have taken the digest from 153 rows to thousands, so
  `build_app.within_digest_window()` cuts it back to `digest_days` (14)
  at the page. The cut is above everything else, so no stat, bucket or
  health warning sees the older mail and every number on the page still
  means what it meant. **The first fetch after this change is a long one**
  — six months of inbox per account — and the ones after it are normal,
  because bodies are cached.
- Accounts fetch independently; one failure must never lose the others —
  **including the failed one's own mail** (2026-09-04). `personal` failed
  with a broken pipe, contributed no records, and was simply absent from
  the merged file: the digest silently lost 3,500 messages, its largest
  mailbox. `merge_accounts()` now emits exactly one entry per roster
  account and falls back to that account's last good fetch when this run
  produced nothing — whether it was skipped by `--only` or fetched and
  failed. `ok` keeps its meaning (*did this run fetch it*), so a carried
  failure is `ok: False` **with records attached**, and the merge takes
  records wherever they exist rather than only from `ok` rows.
  `data/messages.json` still carries `complete: false`, which with the
  health banner is what says the data is not fresh.
  - It lives in `merge_accounts()` rather than inline in `main()` **so it
    can be tested**. Inline is how the loss sat there unnoticed, and a
    first attempt at the fix quietly listed a failed account twice.
  - An unauthorised account is not carried: it has no good fetch by
    definition, and pretending otherwise turns unfinished setup back into
    a failure.
- **Every write of a data file goes through a temp file and `os.replace`.**
  `data/personal.json` was corrupted on 2026-09-03 by a write that died
  part-way — 37 MB of a 106 MB file, truncated mid-string, unparseable, so
  even the fallback above had nothing to read. `fetch_mail.write_json_atomic()`
  is the only way those two files are written now. Every other writer here
  already did this (`store.py`, `backup.py`, `mark_read.py`, `roster.py`,
  `envfile.py`); the two biggest files in the project were the ones that
  did not. It catches `BaseException`, not `Exception`, because a
  `KeyboardInterrupt` mid-write is precisely the case it exists for.
  - **The test asserts the property, not the path.** It reads the
    destination *during* the write and requires the old content to still
    be whole — a first version only checked that an exception propagated,
    which passed just as happily against the non-atomic code.
- **A mailbox added and not signed into is unfinished, not broken**
  (2026-09-03). Adding an account to `accounts.yaml` and stopping there —
  the browser window closed, the IMAP password not to hand — used to fail
  the whole scheduled run: `exit 1`, `complete: false`, and a red *1 of 6
  accounts did not fetch* on the digest, for a mailbox that had never
  worked rather than one that had stopped working. Both routes now raise
  `config.NotAuthorised` for it, and `fetch_mail` reports it as
  **waiting to be set up**: exit 0, `complete` unaffected, an amber health
  item naming the account and the one command that finishes it.
  - **`complete` is a claim about mail that was available to fetch.** A
    mailbox nobody has signed into has none, so nothing is missing from
    the archive on its account. It is still named on the page, every run,
    so unfinished never becomes invisible — the point is to stop it
    shouting, not to stop it speaking.
  - **The line between the two is `has_fetched_before()`**, read from
    `data/<key>.json`. An account with a good fetch behind it that can no
    longer authorise has *lost* something and stays a loud failure; only
    one with nothing behind it is unfinished. Do not weaken that to "the
    token is missing" — a revoked grant deletes nothing, and a password
    cleared out of `.env` would otherwise quietly downgrade a working
    account to a to-do.
  - `NotAuthorised` subclasses `ConfigError` so `--check` and the Settings
    credentials test keep working unchanged.
- **`data/cache/` caches bodies, never flags.** A body does not change, so
  a message already cached is not re-downloaded — but `unread`/`\Seen` was
  being cached with it, so a message read since it was first seen stayed
  unread in the archive for ever. The digest went on showing handled mail
  as unread and the archive quietly disagreed with the mailbox: on
  2026-08-31 it claimed 57 unread that Gmail said were read. Both routes
  now re-read the flag on every fetch and restamp every record, cached or
  fresh — Gmail with one extra `is:unread` list call, IMAP with `SEARCH
  UNSEEN` on the mailbox it has already selected. Both are read-only.
  **Anything else cached from a message that can change server-side has
  the same bug**; the fix belongs beside these two, not in the caller.
- **The toast stack scrolls.** With two health banners and four
  reminders it ran off the bottom of the window and a *Not attached*
  toast went unseen (2026-09-11). `.toasts` has a max height and
  `overflow-y: auto` with the scrollbar hidden; it keeps
  `pointer-events: none` so clicks between toasts reach the page, a
  wheel over a toast still scrolls the stack, and `notify()` scrolls a
  new toast into view.
- **Do not name a class `open`, `fix`, or anything else generic, when CSS
  depends on it.** A browser extension injecting styles into the page —
  Claude's, at least — carries rules for both, and stylesheets added with
  `chrome.scripting.insertCSS` do not appear in `document.styleSheets`. So
  nothing in `build_app.py`, and nothing in devtools' stylesheet list,
  explains why `height` on `.msg.open` is ignored while the same `height
  !important` works. The digest card is `expanded` and the bucket button is
  `rebucket` for that reason. If a rule mysteriously will not apply, test
  the class name on a bare `<div>` before doubting the CSS.
