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

BUCKETS = [
    {"id": "needsyou", "name": "Needs you", "color": "#00e599",
     "note": "Live threads with a person waiting on you. "
             "<span class=\"lock\">Never auto-drafted.</span>"},
    {"id": "money", "name": "Money &amp; admin", "color": "#f5c563",
     "note": "Payments, invoices, tax and social security. "
             "Deadlines hide in here."},
    {"id": "security", "name": "Security &amp; account alerts", "color": "#a78bfa",
     "note": "Logins, 2FA changes, account warnings. "
             "Mostly noise, occasionally not."},
    {"id": "events", "name": "Events &amp; invitations", "color": "#6366f1",
     "note": "Things with a date attached. These expire."},
    {"id": "music", "name": "Music industry", "color": "#22d3ee",
     "note": "Labels, releases, promos, venues. Reading, not replying."},
    {"id": "product", "name": "Product &amp; service mail", "color": "#94a3b8",
     "note": "Tools you use, and tools that want you to."},
    {"id": "reading", "name": "Newsletters &amp; reading", "color": "#86efac",
     "note": "Subscribed reading. Batch it or skip it."},
    {"id": "unsorted", "name": "Not classified", "color": "#6b7280",
     "note": "No rule matched. Listed so the gap is visible "
             "rather than hidden in a wrong pile."},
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

    if address in PEOPLE:
        return "needsyou", f"live thread: {PEOPLE[address]}"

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
    return "unsorted", "no rule matched"


def thread_of(message):
    """The live-work thread a message belongs to, or None."""
    return PEOPLE.get(_address(message))
