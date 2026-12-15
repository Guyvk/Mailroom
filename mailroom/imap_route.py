"""IMAP route — strictly read-only.

Two independent guarantees that a fetch cannot mark anything as seen:
  1. every mailbox is opened with SELECT ... (readonly=True), i.e. EXAMINE
  2. every fetch uses BODY.PEEK[] rather than BODY[], which would set \\Seen

This module issues no STORE, APPEND, COPY, EXPUNGE or DELETE. The only
IMAP write in the project is the \\Seen flag set by mark_read.py, which
opens its own connection; nothing here can reach it.
"""

import base64
import email
import imaplib
import re
import socket
import ssl
from datetime import datetime, timedelta, timezone

from . import cache, normalize
from .config import imap_credentials

# Generous, because some servers are slow to hand over large sent folders.
TIMEOUT = 60
CHUNK = 50

# \Sent is the reliable signal (RFC 6154). Names are the fallback for servers
# that do not advertise SPECIAL-USE.
SENT_NAME_CANDIDATES = [
    "sent", "sent items", "sent mail", "sent messages",
    "verzonden", "verzonden items", "verzonden berichten",
    "gesendet", "elementos enviados", "envoyés", "posta inviata",
]


class ImapError(Exception):
    pass


def _connect(creds):
    try:
        context = ssl.create_default_context()
        conn = imaplib.IMAP4_SSL(
            creds["host"], creds["port"], ssl_context=context, timeout=TIMEOUT)
    except (socket.gaierror, socket.timeout, OSError, ssl.SSLError) as e:
        raise ImapError(f"connect to {creds['host']}:{creds['port']} failed: {e}")
    try:
        conn.login(creds["user"], creds["password"])
    except imaplib.IMAP4.error as e:
        raise ImapError(f"login as {creds['user']} rejected: {e}")
    return conn


# The credentials tab tests a login without fetching anything, and reaching
# into another module's underscore for that is how a private helper quietly
# becomes public without anyone deciding it. This is the deliberate version
# of the same thing: connect, and nothing else, is the supported entry point
# for a caller outside the fetch path.
connect = _connect


def decode_modified_utf7(name):
    """Decode IMAP's modified UTF-7 (RFC 3501 §5.1.3): &AOk- -> é.

    Python has no built-in codec for this, so folders like "Verzonden
    berichten" on non-ASCII-named servers would otherwise come back mangled.
    """
    if "&" not in name:
        return name
    out, i = [], 0
    while i < len(name):
        char = name[i]
        if char != "&":
            out.append(char)
            i += 1
            continue
        end = name.find("-", i + 1)
        if end == -1:
            out.append(name[i:])
            break
        chunk = name[i + 1:end]
        if chunk == "":
            out.append("&")               # "&-" is a literal ampersand
        else:
            try:
                padded = chunk.replace(",", "/")
                padded += "=" * (-len(padded) % 4)
                out.append(base64.b64decode(padded).decode("utf-16-be"))
            except Exception:
                out.append(name[i:end + 1])
        i = end + 1
    return "".join(out)


def _decode_mailbox_name(raw):
    """Parse one LIST line into (flags, wire_name, display_name).

    The wire name is what SELECT must be given back; the display name is the
    decoded form used for matching and for messages to the user.
    """
    name = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    match = re.search(r'\(([^)]*)\)\s+("[^"]*"|NIL)\s+(.*)$', name)
    if not match:
        wire = name.strip().strip('"')
        return set(), wire, decode_modified_utf7(wire)
    flags = {f.lower() for f in match.group(1).split()}
    wire = match.group(3).strip().strip('"')
    return flags, wire, decode_modified_utf7(wire)


def list_mailboxes(conn):
    typ, data = conn.list()
    if typ != "OK":
        raise ImapError("LIST failed; cannot enumerate mailboxes")
    return [_decode_mailbox_name(raw) for raw in data if raw]


def find_sent_mailbox(conn):
    """Locate the sent folder. Returns (wire_name, how) or raises ImapError."""
    mailboxes = list_mailboxes(conn)

    for flags, wire, display in mailboxes:
        if "\\sent" in flags:
            return wire, f"SPECIAL-USE \\Sent flag ({display})"

    by_display = {display.lower(): wire for _f, wire, display in mailboxes}
    for candidate in SENT_NAME_CANDIDATES:
        if candidate in by_display:
            return by_display[candidate], f"name match '{candidate}'"
    # INBOX-prefixed variants: INBOX.Sent, INBOX/Sent Items, ...
    for display, wire in by_display.items():
        bare = re.sub(r"^inbox[./]", "", display)
        if bare in SENT_NAME_CANDIDATES:
            return wire, f"name match '{bare}' under INBOX"

    raise ImapError(
        "could not identify a sent folder — refusing to return an empty sent "
        "set silently. Folders on this server: "
        + ", ".join(sorted(d for _f, _w, d in mailboxes))
        + ". Add the right name to SENT_NAME_CANDIDATES in mailroom/"
        "imap_route.py, or set `sent_folder:` for this account in accounts.yaml."
    )


def _select_readonly(conn, mailbox):
    """EXAMINE the mailbox. Never SELECT for write."""
    typ, data = conn.select(f'"{mailbox}"', readonly=True)
    if typ != "OK":
        raise ImapError(f"cannot open mailbox {mailbox!r}: {data}")
    try:
        return int(data[0])
    except (ValueError, TypeError, IndexError):
        return 0


def _search(conn, criteria):
    typ, data = conn.uid("SEARCH", None, *criteria)
    if typ != "OK":
        raise ImapError(f"SEARCH {criteria} failed: {data}")
    if not data or not data[0]:
        return []
    return data[0].split()


def _fetch_chunk(conn, uids):
    """BODY.PEEK[] — reads the message without setting \\Seen."""
    uid_set = b",".join(uids).decode("ascii")
    typ, data = conn.uid("FETCH", uid_set, "(UID FLAGS BODY.PEEK[])")
    if typ != "OK":
        raise ImapError(f"FETCH failed for {uid_set}: {data}")

    out = {}
    for item in data:
        if not isinstance(item, tuple) or len(item) < 2:
            continue
        prefix = item[0].decode("ascii", "replace")
        uid_match = re.search(r"UID (\d+)", prefix)
        if not uid_match:
            continue
        flags = re.search(r"FLAGS \(([^)]*)\)", prefix)
        flag_set = flags.group(1).lower().split() if flags else []
        out[uid_match.group(1)] = {"raw": item[1], "seen": "\\seen" in flag_set}
    return out


def _to_record(account, direction, uid, raw_bytes, seen):
    msg = email.message_from_bytes(raw_bytes)
    headers = {k.lower(): v for k, v in msg.items()}
    plain, html = normalize.extract_bodies(msg)
    mid = normalize.clean_message_id(headers.get("message-id")) or \
        f"imap:{account['key']}:{direction}:{uid}"
    return normalize.build_record(
        account=account,
        direction=direction,
        message_id=mid,
        thread_id=normalize.thread_root(
            mid, headers.get("in-reply-to"), headers.get("references")),
        headers=headers,
        body_text_raw=plain,
        body_html=html,
        unread=not seen,
        source_id=str(uid),
        labels=[],
        snippet=(normalize.strip_quotes(plain or normalize.html_to_text(html))
                 or "")[:200],
    )


def fetch(account, progress=print, known=None, **_):
    """Fetch sent + recent inbox for one IMAP account. Returns (records, meta).

    `known` is the fingerprint of the last good fetch. When the mailbox
    still matches it, records is None: nothing changed, nothing was loaded.
    """
    creds = imap_credentials(account)
    meta = {"resolved_address": creds["user"], "warnings": [], "failures": []}
    conn = _connect(creds)
    records = []
    try:
        if account.get("sent_folder"):
            sent_mailbox, how = account["sent_folder"], "set in accounts.yaml"
        else:
            sent_mailbox, how = find_sent_mailbox(conn)
        meta["sent_folder"] = f"{sent_mailbox} (via {how})"
        progress(f"  {account['key']}: sent folder = {sent_mailbox!r} ({how})")

        cutoff = datetime.now(timezone.utc) - timedelta(days=account["inbox_days"])
        since = cutoff.strftime("%d-%b-%Y")

        plan = [
            ("inbox", "INBOX", ["SINCE", since], None),
            ("sent", sent_mailbox, ["ALL"], account["sent_limit"]),
        ]

        listed = {}
        for direction, mailbox, criteria, limit in plan:
            total = _select_readonly(conn, mailbox)
            uids = _search(conn, criteria)
            if limit and len(uids) > limit:
                uids = uids[-limit:]        # newest N
            unseen = (set(_search(conn, ["UNSEEN"])) if direction == "inbox"
                      else set())
            listed[direction] = (total, uids, unseen)
        meta["fingerprint"] = cache.fingerprint(
            account, [u.decode() for u in listed["sent"][1]],
            [u.decode() for u in listed["inbox"][1]],
            [u.decode() for u in listed["inbox"][2]])
        if known and known == meta["fingerprint"]:
            progress(f"  {account['key']}: nothing new")
            return None, meta

        for direction, mailbox, criteria, limit in plan:
            total, uids, unseen = listed[direction]
            _select_readonly(conn, mailbox)
            # \Seen changes; the body does not. The cache is here so a
            # body is fetched once, but it was keeping the flag too, so a
            # message read since first sight stayed unread in the archive
            # for ever. SEARCH UNSEEN (above) costs one round trip and
            # makes the flag true again.
            cached = cache.load(account["key"], direction)
            fresh = [u for u in uids if u.decode() not in cached]
            progress(f"  {account['key']}/{direction}: {len(uids)} uids in "
                     f"{mailbox!r} ({total} total, {len(fresh)} to fetch)")

            for i in range(0, len(fresh), CHUNK):
                batch = fresh[i:i + CHUNK]
                try:
                    fetched = _fetch_chunk(conn, batch)
                except ImapError as e:
                    meta["failures"].append({"uids": [u.decode() for u in batch],
                                             "error": str(e)})
                    continue
                for uid, payload in fetched.items():
                    try:
                        cached[uid] = _to_record(account, direction, uid,
                                                 payload["raw"], payload["seen"])
                    except Exception as e:
                        meta["failures"].append({"uid": uid, "error": repr(e)})
                if i and i % (CHUNK * 10) == 0:
                    progress(f"    {i}/{len(fresh)}")

            if direction == "inbox":
                for uid in uids:
                    key = uid.decode()
                    if key in cached:
                        cached[key]["unread"] = uid in unseen

            # Only for a new body; the flags are restamped on every fetch.
            if fresh:
                cache.save(account["key"], direction, cached)
            records.extend(cached[u.decode()] for u in uids
                           if u.decode() in cached)

            if direction == "inbox":
                meta["inbox_seen_count"] = len(uids)
                meta["inbox_total_in_mailbox"] = total
    finally:
        try:
            conn.logout()
        except Exception:
            pass

    _check_liveness(account, records, meta)
    return records, meta


def _check_liveness(account, records, meta):
    """Flag an inbox that connects fine but is not actually receiving mail.

    An empty inbox is always worth saying out loud: it is indistinguishable
    from a successful fetch unless something names it. Accounts flagged
    expect_recent_mail get the stronger wording.
    """
    inbox = [r for r in records if r["direction"] == "inbox" and r["date"]]
    if not inbox:
        total = meta.get("inbox_total_in_mailbox", 0)
        if account.get("expect_recent_mail"):
            meta["warnings"].append(
                f"INBOX for {account['address']} is EMPTY over the last "
                f"{account['inbox_days']} days ({total} older messages exist). "
                "This address produced permanent delivery failures — it may "
                "not be receiving mail at all. Do not read this as 'nothing "
                "arrived'; verify MX/routing."
            )
        else:
            meta["warnings"].append(
                f"INBOX for {account['address']} is EMPTY over the last "
                f"{account['inbox_days']} days, though the mailbox holds "
                f"{total} older messages. Verify this address still receives "
                "mail before treating the zero as real."
            )
        return

    if not account.get("expect_recent_mail"):
        return
    newest = max(r["date"] for r in inbox)
    age_days = (datetime.now(timezone.utc)
                - datetime.fromisoformat(newest)).days
    if age_days >= 3:
        meta["warnings"].append(
            f"INBOX for {account['address']} is STALE — newest message is "
            f"{age_days} days old ({newest[:10]}). Given the known delivery "
            "failures for this domain, treat inbound mail as suspect."
        )
