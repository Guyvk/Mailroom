#!/usr/bin/env python3
"""Redact secret-shaped strings on the outbound path.

This is the pass CLAUDE.md requires before any message text leaves the
machine or is written into a derived artefact. It is deliberately blunt:
a false positive costs a reader one unreadable token, a false negative
leaks a live credential.

Two rules govern the design.

**Outbound only.** Nothing here mutates data/. `redact_record()` returns a
new dict; the stored archive stays complete and truthful. Callers writing
derived files (build_app.py) redact on the way out.

**Typed markers.** A hit becomes `[REDACTED:password]`, not a row of
asterisks, so a downstream reader can tell a redaction happened and what
kind of thing was removed.

Covered, per CLAUDE.md: labelled passwords (en/nl), control-panel
credential blocks, API keys and tokens, one-time codes, IBANs, and
anything adjacent to a login URL.

Known limits, stated rather than papered over:

- A password containing whitespace is not fully caught. `wachtwoord: two
  words` redacts only the first token, because a greedy rule would eat
  whole sentences after any labelled line.
- Free-standing secrets with no label and no distinctive shape cannot be
  detected at all. A short lowercase dictionary word used as a password
  is indistinguishable from prose.
- ENTROPY_RE will not fire below 20 characters, so short API keys without
  a known prefix pass through.
- The entropy rule skips URL interiors, so subscriber tokens inside
  newsletter tracking and unsubscribe links survive. This is a chosen
  trade: scanning URLs caught 1,553 tracking tokens in one 144-message
  inbox and made the mail unreadable, for no gain against real
  credentials. Vendor-prefixed keys and login-URL lines are still caught
  inside URLs. If message text is ever sent to a third party, strip URLs
  wholesale rather than relying on this.

Test with fixtures. Never paste real mail into a test file.
"""

import math
import re

MARKER = "[REDACTED:{kind}]"

# Fields that must be scrubbed before transmission. Named explicitly rather
# than "every string field", so adding a field to the record schema forces a
# deliberate decision here instead of silently shipping it unredacted.
OUTBOUND_FIELDS = ("body_text", "body_raw", "body_html", "snippet", "subject")

# --- password labels -------------------------------------------------------
# English + Dutch. The value is a single non-space run: see the whitespace
# limitation in the module docstring.
_PW_LABEL = (r"(?:pass\s?word|passwd|pwd|wachtwoord|ww|senha|kennwort|"
             r"pass|login\s?code|access\s?code)")
PASSWORD_RE = re.compile(
    rf"(?P<label>\b{_PW_LABEL}\b\s*[:=]\s*)(?P<secret>\S+)",
    re.IGNORECASE)

# "je wachtwoord is X" / "the password is X" — label and value joined by a
# copula rather than a colon.
PASSWORD_IS_RE = re.compile(
    rf"(?P<label>\b{_PW_LABEL}\b\s+(?:is|luidt|=)\s+)(?P<secret>\S+)",
    re.IGNORECASE)

USERNAME_RE = re.compile(
    r"(?P<label>\b(?:user\s?name|username|gebruikersnaam|user|login|"
    r"inlognaam|account)\b\s*[:=]\s*)(?P<secret>\S+)",
    re.IGNORECASE)

# --- keys and tokens -------------------------------------------------------
# Vendor prefixes are unambiguous: if it matches, it is a credential.
PREFIXED_KEY_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{16,}"
    r"|pk-[A-Za-z0-9_-]{16,}"
    r"|ghp_[A-Za-z0-9]{20,}"
    r"|gho_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[abprs]-[A-Za-z0-9-]{10,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|ASIA[0-9A-Z]{16}"
    r"|AIza[0-9A-Za-z_-]{35}"
    r"|ya29\.[0-9A-Za-z_-]{20,}"
    r"|Bearer\s+[A-Za-z0-9._-]{20,}"
    r"|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})")

API_KEY_LABEL_RE = re.compile(
    r"(?P<label>\b(?:api[\s_-]?key|api[\s_-]?secret|secret[\s_-]?key|"
    r"access[\s_-]?token|auth[\s_-]?token|client[\s_-]?secret|"
    r"private[\s_-]?key|token)\b\s*[:=]\s*)(?P<secret>\S+)",
    re.IGNORECASE)

# --- other identifiers -----------------------------------------------------
IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}[\sA-Z0-9]{10,30}\b")

OTP_RE = re.compile(
    r"(?P<label>\b(?:one[\s-]?time|verification|security|confirmation|"
    r"authentication|2fa|otp|pin|sms)[\s-]?(?:code|pin|password)?\b"
    r"[^\n\d]{0,24}?)(?P<secret>\b\d{4,8}\b)",
    re.IGNORECASE)

# High-entropy free-standing strings. Length floor is high to keep this off
# base64 images, message-ids and ordinary long words.
URL_RE = re.compile(r"https?://\S+|\bwww\.\S+", re.IGNORECASE)

ENTROPY_RE = re.compile(r"\b[A-Za-z0-9+/=_-]{20,}\b")
ENTROPY_THRESHOLD = 3.6

# Words that reach the entropy floor but are never secrets.
_ENTROPY_ALLOW = re.compile(
    r"^(?:[A-Za-z]+|\d+|(?:19|20)\d{2}[-_]\d\d[-_]\d\d.*)$")

# --- credential blocks -----------------------------------------------------
# A control-panel line: host, then user, then password, space separated.
# This is the shape CLAUDE.md names explicitly.
CRED_BLOCK_RE = re.compile(
    r"(?P<host>\b(?:[\w-]+\.)+[a-z]{2,}(?:/\S*)?\s+)"
    r"(?P<user>[\w.+-]+(?:@[\w.-]+)?\s+)"
    r"(?P<secret>\S{6,})(?=\s|$)",
    re.IGNORECASE)

# Anything on a line that also carries a login URL.
LOGIN_URL_RE = re.compile(
    r"https?://\S*(?:login|signin|sign-in|admin|cpanel|controlpanel|"
    r"webmail|plesk|directadmin|wp-admin|auth)\S*",
    re.IGNORECASE)


def _shannon(text):
    if not text:
        return 0.0
    counts = {}
    for char in text:
        counts[char] = counts.get(char, 0) + 1
    length = len(text)
    return -sum((n / length) * math.log2(n / length) for n in counts.values())


def _sub_labelled(pattern, kind, text, tally):
    def replace(match):
        tally[kind] = tally.get(kind, 0) + 1
        return match.group("label") + MARKER.format(kind=kind)
    return pattern.sub(replace, text)


def _redact_entropy(text, tally):
    """Entropy rule, applied outside URLs only.

    Marketing mail is full of long high-entropy tracking tokens inside
    link targets. Redacting those produced 1,553 hits across a 144-message
    inbox and made newsletters unreadable, for no security gain — a click
    tracker is not a credential.

    URLs are therefore masked out before this rule runs. Real secrets that
    appear inside a URL are still caught, because PREFIXED_KEY_RE and the
    login-URL rule both run earlier and both apply to URL text.
    """
    def replace(match):
        token = match.group(0)
        if _ENTROPY_ALLOW.match(token):
            return token
        if _shannon(token) < ENTROPY_THRESHOLD:
            return token
        tally["key"] = tally.get("key", 0) + 1
        return MARKER.format(kind="key")

    parts = []
    last = 0
    for url in URL_RE.finditer(text):
        parts.append(ENTROPY_RE.sub(replace, text[last:url.start()]))
        parts.append(url.group(0))          # left intact
        last = url.end()
    parts.append(ENTROPY_RE.sub(replace, text[last:]))
    return "".join(parts)


def _redact_login_lines(text, tally):
    """On a line carrying a login URL, redact a trailing credential-ish token.

    CLAUDE.md asks for "anything adjacent to a login URL". Adjacency is
    read narrowly as same-line, because a whole-paragraph rule would
    redact the surrounding prose and make the message unreadable.
    """
    out = []
    for line in text.split("\n"):
        if LOGIN_URL_RE.search(line):
            stripped = LOGIN_URL_RE.sub(" ", line)
            tokens = stripped.split()
            # A short line is just a link; leave it. A link plus two or more
            # bare tokens looks like a credential handover.
            if len(tokens) >= 2:
                secret = tokens[-1]
                if len(secret) >= 6 and not secret.endswith((".", ",", ":")):
                    tally["credential"] = tally.get("credential", 0) + 1
                    line = line[:line.rfind(secret)] + \
                        MARKER.format(kind="credential")
        out.append(line)
    return "\n".join(out)


def _redact_cred_blocks(text, tally):
    """`<host> <user> <password>` on one line, restricted to lines that
    actually look like a credential handover.

    Applied to running prose this rule was catastrophic: any sentence
    containing a domain name followed by two words matched, giving 194
    false hits on a 144-message inbox. A credential block is a short
    standalone line, not a sentence, so lines carrying sentence
    punctuation or more than five tokens are skipped.
    """
    out = []
    for line in text.split("\n"):
        stripped = line.strip()
        tokens = stripped.split()
        prose = (len(tokens) > 5
                 or stripped.endswith((".", "!", "?", ":", ","))
                 or ", " in stripped)
        if not prose:
            def _cred(match):
                tally["credential"] = tally.get("credential", 0) + 1
                return (match.group("host") + match.group("user")
                        + MARKER.format(kind="credential"))
            line = CRED_BLOCK_RE.sub(_cred, line)
        out.append(line)
    return "\n".join(out)


def redact_text(text):
    """Return (redacted_text, {kind: count}).

    Order matters: labelled rules run before the shape-based ones so a
    labelled secret is typed `password` rather than the vaguer `key`.
    """
    if not text:
        return text, {}
    tally = {}

    text = _sub_labelled(PASSWORD_RE, "password", text, tally)
    text = _sub_labelled(PASSWORD_IS_RE, "password", text, tally)
    text = _sub_labelled(API_KEY_LABEL_RE, "key", text, tally)
    text = _sub_labelled(OTP_RE, "otp", text, tally)
    text = _sub_labelled(USERNAME_RE, "username", text, tally)

    def _prefixed(match):
        tally["key"] = tally.get("key", 0) + 1
        return MARKER.format(kind="key")
    text = PREFIXED_KEY_RE.sub(_prefixed, text)

    def _iban(match):
        raw = match.group(0)
        # Needs enough digits to be an account number, not a date or a
        # postcode that happens to start with two letters.
        if sum(c.isdigit() for c in raw) < 10:
            return raw
        tally["iban"] = tally.get("iban", 0) + 1
        return MARKER.format(kind="iban")
    text = IBAN_RE.sub(_iban, text)

    text = _redact_login_lines(text, tally)

    text = _redact_cred_blocks(text, tally)

    text = _redact_entropy(text, tally)
    return text, tally


def redact_record(record, fields=OUTBOUND_FIELDS):
    """Redact a message record for transmission. Returns a new dict.

    The input is never mutated: data/ must stay complete.
    """
    out = dict(record)
    tally = {}
    for field in fields:
        value = record.get(field)
        if not isinstance(value, str):
            continue
        cleaned, hits = redact_text(value)
        out[field] = cleaned
        for kind, count in hits.items():
            tally[kind] = tally.get(kind, 0) + count
    if tally:
        out["redacted"] = tally
    return out


def summarise(tallies):
    """Fold a list of per-record tallies into one total."""
    total = {}
    for tally in tallies:
        for kind, count in (tally or {}).items():
            total[kind] = total.get(kind, 0) + count
    return total
