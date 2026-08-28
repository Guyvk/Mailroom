#!/usr/bin/env python3
"""Sort real inbox mail into buckets derived from what is actually there.

The buckets below came from reading the 144-message inbox, not from a
template. They are rules, not a model: every decision is inspectable and
nothing is sent anywhere to make it.

Order matters. `rules` is evaluated top down and the first hit wins, so
the narrow, high-stakes categories sit above the broad ones — a payment
failure from a company that also sends marketing must land in money,
not in product.

Anything unmatched goes to `unsorted` rather than being forced into the
nearest bucket. An honest "I could not place these" is more useful than a
confident wrong pile.
"""

import json
import os
import re

# One sentence each, and each one says what the rule below actually does
# rather than what the pile feels like. A description that does not match
# the code is worse than none: it is the line a reader uses to decide
# whether a message is filed wrongly, and it was answering a different
# question — what the mail is about, not why it landed here.
BUCKETS = [
    {"id": "needsyou", "name": "Needs you", "color": "#00e599",
     "note": "Not list mail, and from an address you have written to "
             "before &mdash; or a thread you named by hand."},
    {"id": "money", "name": "Money &amp; admin", "color": "#f5c563",
     "note": "The subject or body mentions a payment, an invoice, or a "
             "tax or benefits body."},
    {"id": "security", "name": "Security &amp; account alerts", "color": "#a78bfa",
     "note": "Logins, two-factor changes and account alerts, matched "
             "ahead of money so a card warning lands here rather than "
             "there."},
    {"id": "events", "name": "Events &amp; invitations", "color": "#6366f1",
     "note": "An invitation, or mail from an event platform &mdash; "
             "everything here has a date that expires."},
    {"id": "music", "name": "Music industry", "color": "#22d3ee",
     "note": "A known music domain, or a subject about labels, releases, "
             "promos or venues."},
    {"id": "product", "name": "Product &amp; service mail", "color": "#94a3b8",
     "note": "Matched on the sending domain: a service you use, or one "
             "that wants you to."},
    {"id": "reading", "name": "Newsletters &amp; reading", "color": "#86efac",
     "note": "A subscribed newsletter, or list mail the sender declared "
             "with no better home to go to."},
    {"id": "unsorted", "name": "Not classified", "color": "#6b7280",
     "note": "No rule matched and the sender declared nothing, listed so "
             "the gap is visible rather than hidden in a wrong pile."},
]

# Threads that are live work. Matched on the correspondent, because these
# are people mid-conversation, not senders of a type of mail.
#
# The addresses live in threads.json, which is gitignored, NOT in this
# file. They are real people's private addresses and this module is
# tracked — the same reason contacts.json and correspondents.json are kept
# out of the repo. See threads.example.json for the shape.
#
# Missing or malformed file is not an error: every message simply lands in
# a content bucket instead, and the "Needs you" pile is empty. A tool that
# refused to start because an optional list was absent would be worse.
THREADS_FILE = os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "threads.json")


def _load_people():
    try:
        with open(THREADS_FILE) as handle:
            raw = json.load(handle)
    except (OSError, ValueError):
        return {}
    people = {}
    for label, addresses in raw.items():
        for address in addresses:
            people[address.strip().lower()] = label
    return people


PEOPLE = _load_people()

# ---------------------------------------------------------------------------
# Correspondents: people you have actually written to.
#
# threads.json is a hand-kept list, which means it is a list of the threads
# that were live on the day someone last edited it. It holds five people and
# accounts for seven of 129 messages, and it goes stale the moment a new
# conversation starts.
#
# The sent archive answers the same question without being maintained: mail
# from an address you have written to is mail from someone you have a
# relationship with. It is not a claim that they are waiting on you — only a
# person can decide that — but it is a far better prior than a keyword.
#
# Built by build_app.py from data/messages.json and passed in, rather than
# read here, so this module keeps taking one message and returning a bucket
# with no I/O of its own.
# ---------------------------------------------------------------------------

CORRESPONDENTS = {}

# Addresses that send but never receive. Writing to one of these is a
# transaction, not a correspondence: a booking confirmation you replied to,
# a support form, a list you once wrote in to. Without this, "I have emailed
# them" makes newsletters look like live threads.
NOREPLY_RE = re.compile(
    r"^(no-?reply|do-?not-?reply|noreply|donotreply|bounce|mailer-daemon|"
    r"postmaster|notifications?|alerts?|automated|auto-?confirm)@|"
    r"@(reply|bounces?|mailer|notifications?)\.", re.I)


def set_correspondents(mapping):
    """Install the sent-history index. Keys are normalised addresses."""
    global CORRESPONDENTS
    CORRESPONDENTS = mapping or {}


# Role addresses — a desk, not a person. One mail to support@ is a ticket,
# and tickets do not need you the way people do. Two or more is a
# conversation, which does. A named address gets in on a single send: you
# emailed a person once, that is a relationship.
ROLE_RE = re.compile(
    r"^(support|info|help|contact|hello|billing|sales|admin|office|"
    r"service|team|hi)@", re.I)

ROLE_MINIMUM = 2


def is_correspondent(address):
    """Have you written to this address, and is it a person to write to?"""
    if not address or NOREPLY_RE.search(address):
        return False
    sent = CORRESPONDENTS.get(address)
    if not sent:
        return False
    if ROLE_RE.search(address):
        return sent >= ROLE_MINIMUM
    return True

# ---------------------------------------------------------------------------
# Corrections: what you said, above what the rules guessed.
#
# The rules below are keywords and domain lists. They are wrong sometimes,
# and until now the only way to fix one was to edit this file. A correction
# is the reader saying "that belongs there" once, in the page, and having
# it hold from then on.
#
# It is deliberately not a model. A stored fact replayed verbatim can be
# read, undone and explained in one line — "you moved this here on the
# 22nd" — and it cannot quietly re-learn something you corrected. That is
# worth more here than anything a classifier would infer from a handful of
# examples.
#
# Loaded from the store by build_app.py and installed through
# set_corrections(), for the same reason CORRESPONDENTS is: this module
# takes a message and returns a bucket, and does no I/O of its own.
#
# Narrowest scope wins. A sender moved wholesale to `music` can still have
# one invoice pulled back out into `money`, and the specific statement is
# always the more recent thought.
# ---------------------------------------------------------------------------

CORRECTIONS = {"message": {}, "sender": {}, "domain": {}}


def set_corrections(rows):
    """Install the correction set. `rows` is what store.load_corrections
    returns: dicts of scope, match and bucket."""
    global CORRECTIONS
    fresh = {"message": {}, "sender": {}, "domain": {}}
    for row in rows or []:
        scope = row.get("scope")
        match = (row.get("match") or "").strip()
        bucket = row.get("bucket")
        if scope not in fresh or not match or not bucket:
            continue
        fresh[scope][match if scope == "message" else match.lower()] = bucket
    CORRECTIONS = fresh
    return fresh


def _corrected(message):
    """(bucket, reason) if you have already ruled on this, else None."""
    message_id = (message.get("message_id") or "").strip()
    if message_id and message_id in CORRECTIONS["message"]:
        return (CORRECTIONS["message"][message_id],
                "you filed this message here")
    address = _address(message)
    if address and address in CORRECTIONS["sender"]:
        return (CORRECTIONS["sender"][address],
                f"you file mail from {address} here")
    domain = _domain(message)
    if domain and domain in CORRECTIONS["domain"]:
        return (CORRECTIONS["domain"][domain],
                f"you file mail from {domain} here")
    return None


MONEY_RE = re.compile(
    r"payment|invoice|receipt|betaling|ontvangstbewijs|factuur|"
    r"unsuccessful|failed|overschrijving|belasting|\bbill\b|"
    r"segurança social|autoridade tribut|declaração|"
    r"subscription|billing|refund|fatura", re.I)

SECURITY_RE = re.compile(
    r"security alert|new login|login attempt|two-factor|2fa|"
    r"verification code|password reset|suspicious|action required|"
    r"unusual activity|inloggegevens|account.*(?:preserve|restrict)", re.I)

EVENT_RE = re.compile(
    r"registration|rsvp|invit|you're invited|ticket|line-?up|"
    r"festival|session #|gather|programma|weekend|tonight|"
    r"see you in|doors open|guestlist", re.I)

MUSIC_RE = re.compile(
    r"vinyl|bandcamp|release|album|\bEP\b|remix|label|"
    r"pitchfork|juno|wonderwheel|serenade|dj\b|track|mastering|"
    r"spotify|soundcloud|beatport|playlist", re.I)

MUSIC_DOMAINS = {
    "wonderwheelrecordings.com", "lists.juno.co.uk", "pitchfork.com",
    "eml.condenast.com", "email.serenade.co", "ghost.io",
    "bird-rotterdam.nl", "openstageit.com", "bucht-der-traeumer.de",
    "wildemoehre.org",
}

PRODUCT_DOMAINS = {
    "dropbox.com", "drop.cobrand.com", "neuralframes.com", "otter.ai",
    "mail.anthropic.com", "framer.com", "backboard.io", "artizen.fund",
    "mail.instagram.com", "fathom.video", "email.apple.com",
    "accounts.google.com", "google.com", "googlemail.com",
    "updates.otter.ai", "marketing.otter.ai", "email.openai.com",
    "smailer2.binance.com", "binance.us",
    # Insurance and utilities: service mail about an account you hold,
    # even when the contents are marketing.
    "fidelidade.pt", "id.apple.com", "shopify.com",
}

EVENT_DOMAINS = {
    "user.luma-mail.com", "calendar.luma-mail.com", "fridayhappiness.org",
}

READING_DOMAINS = {
    "substack.com", "markmanson.net", "farnamstreetblog.com",
    "mail.goodreads.com", "innersource.net", "mail.breatheandflow.yoga",
    "twotoneams.nl",
}


def _domain(message):
    sender = message["from"][0] if message.get("from") else {}
    return (sender.get("email") or "").split("@")[-1].lower()


def _address(message):
    sender = message["from"][0] if message.get("from") else {}
    return (sender.get("email") or "").lower()


def _haystack(message):
    return " ".join(filter(None, [message.get("subject"),
                                  message.get("snippet")]))


def classify(message):
    """Return (bucket_id, reason). The reason is shown in the UI so a
    misfiled message can be traced to the rule that put it there."""
    address = _address(message)
    domain = _domain(message)
    text = _haystack(message)

    # Above everything, including the hand-kept thread list: a correction
    # is the one signal here that someone actually looked at the message.
    correction = _corrected(message)
    if correction:
        return correction

    if address in PEOPLE:
        return "needsyou", f"live thread: {PEOPLE[address]}"

    # List mail can never need you, however often you have written to the
    # address. A newsletter from a company you also correspond with is still
    # a newsletter, and this is the check that tells them apart — the sender
    # declared it themselves in List-Unsubscribe.
    bulk = message.get("bulk")

    # Someone you have written to, writing back. Below the hand-kept list so
    # a named thread keeps its label, and above every content rule: a person
    # you correspond with mentioning an invoice is a person, not a bill.
    if not bulk and is_correspondent(address):
        sent = CORRESPONDENTS[address]
        return "needsyou", (f"you have emailed this address "
                            f"{sent}{'x' if sent > 1 else ' time'}")

    # Security before money: "action required" on a payment card is a
    # security mail, and both regexes would otherwise claim it.
    if SECURITY_RE.search(text):
        return "security", "subject matches an account-alert pattern"
    if MONEY_RE.search(text):
        return "money", "subject mentions a payment, invoice or tax body"
    if domain in EVENT_DOMAINS or EVENT_RE.search(text):
        return "events", "invitation, or an event platform"
    if domain in MUSIC_DOMAINS or MUSIC_RE.search(text):
        return "music", f"music sender or subject ({domain})"
    if domain in PRODUCT_DOMAINS:
        return "product", f"service you use ({domain})"
    if domain in READING_DOMAINS or domain.endswith(".substack.com"):
        return "reading", f"subscribed newsletter ({domain})"
    # Declared list mail with no better home is reading, not "unclassified".
    # The sender told us what it is; saying "no rule matched" would be
    # throwing away the one unambiguous signal in the message.
    if bulk:
        return "reading", "sender declares it as list mail (List-Unsubscribe)"
    return "unsorted", "no rule matched"


def thread_of(message):
    """The live-work thread a message belongs to, or None."""
    return PEOPLE.get(_address(message))
