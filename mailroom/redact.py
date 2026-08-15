#!/usr/bin/env python3
"""Redact secret-shaped strings on the outbound path.

This is the pass CLAUDE.md requires before any message text leaves the
machine or is written into a derived artefact.

Design rule: **match on assignment context, not on substrings.** A secret
is recognised by the position it occupies — the value after a label, the
value after `token=` in a URL, a long high-entropy run that cannot be
prose — rather than by looking secret-ish. Substring matching is what
produced `github.[REDACTED:key]` and `let'[REDACTED:key]` in the first
version: an entropy class containing `-`, `_` and `/` swallowed
hyphenated English compounds and unschemed URL paths whole.

Two invariants.

**Outbound only.** Nothing here mutates data/. `redact_record()` returns a
new dict; the stored archive stays complete and truthful.

**Typed markers.** A hit becomes `[REDACTED:password]`, not asterisks, so
a reader can tell what kind of thing was removed.

Types emitted: password, username, key, otp, iban, account, document,
email, credential.

Detection is best-effort and the caller must say so. Known limits:

- A password containing whitespace is caught only up to the first space.
  A greedy rule would eat the rest of the sentence.
- An unlabelled secret with no distinctive shape cannot be detected. A
  short lowercase dictionary word used as a password is prose.
- The entropy rule needs 24+ characters and a digit/letter mix, so short
  keys without a known vendor prefix pass through.
- Tracking tokens inside marketing URLs are left alone unless the
  parameter is named like a credential. Scanning every URL caught 1,553
  click-trackers in one 144-message inbox and made the mail unreadable.
  If message text is ever sent to a third party, strip URLs wholesale
  rather than relying on this.

Test with fixtures. Never paste real mail into a test file.
"""

import math
import re

MARKER = "[REDACTED:{kind}]"

# Fields scrubbed before transmission. Named explicitly so that adding a
# field to the record schema forces a decision here rather than silently
# shipping it unredacted.
OUTBOUND_FIELDS = ("body_text", "body_raw", "body_html", "snippet", "subject")

# ---------------------------------------------------------------------------
# Labelled values: `<label><separator><value>`
#
# Each entry is (compiled label pattern, kind). The pattern matches the
# label and its separator only; the value is taken from what follows, on
# the same line, or on the next non-empty line when the label ends a line.
# That second case is not academic: a Google Workspace welcome mail puts
# "Username:" at the end of one line and the address on the next, which
# the same-line-only version redacted to nothing while leaving the
# address in plaintext.
# ---------------------------------------------------------------------------

# Two separators, deliberately.
#
# The colon/equals form is safe anywhere. The copula form ("the password
# is X") is restricted to password labels, because several label words are
# also ordinary English nouns: with a shared copula rule, "Maddie's Secret
# are sometimes jarring" parsed as an assignment and redacted the word
# after it. `are` is dropped entirely — no credential is announced in the
# plural.
_SEP = r"\s*[:=]\s*"
_SEP_COPULA = r"\s*[:=]\s*|\s+(?:is|luidt)\s+"

LABEL_RULES = [
    (re.compile(
        r"\b(?:pass\s?word|passwd|pwd|wachtwoord|kennwort|senha|"
        r"login\s?code|access\s?code)\b(?:" + _SEP_COPULA + r")", re.I),
     "password"),
    (re.compile(
        r"\b(?:user\s?name|gebruikersnaam|inlognaam|login\s?name|"
        r"account\s?name)\b(?:" + _SEP + r")", re.I), "username"),
    (re.compile(
        r"\b(?:api[\s_-]?key|api[\s_-]?secret|secret[\s_-]?key|"
        r"access[\s_-]?token|auth[\s_-]?token|client[\s_-]?secret|"
        r"private[\s_-]?key|secret|token)\b(?:" + _SEP + r")", re.I), "key"),
    (re.compile(
        r"\b(?:iban|account\s?(?:number|no\.?|#)|rekeningnummer|"
        r"bank\s?account|sort\s?code|routing\s?number)\b(?:"
        + _SEP + r")", re.I), "account"),
    (re.compile(
        r"\b(?:invoice|factuur|bestelling|order|reference|referentie|"
        r"document|policy|contract|customer|klant)\s?"
        r"(?:number|nummer|no\.?|nr\.?|id|#)\b(?:" + _SEP + r")", re.I),
     "document"),
]

# A captured value is only plausible if it looks like a value rather than
# the start of a sentence.
_VALUE_RE = re.compile(r"\S+")
_PROSE_VALUE = re.compile(r"^(?:the|a|an|your|de|het|een|is|will|and)$", re.I)
# A "value" with no alphanumerics is punctuation, not a secret. This is the
# markdown case: `**Username:**` offers `**` as the value, which the first
# version dutifully redacted while leaving the actual address on the line
# below in plaintext.
_PUNCT_ONLY = re.compile(r"^[^\w]+$")


def _is_value(token):
    return not (_PROSE_VALUE.match(token) or _PUNCT_ONLY.match(token))

# ---------------------------------------------------------------------------
# Credential-bearing URL parameters
# ---------------------------------------------------------------------------
URL_SECRET_RE = re.compile(
    r"(?P<label>[?&#](?:token|code|key|secret|auth|otp|pass|pwd|"
    r"access_token|id_token|api_key|session|sig)=)(?P<secret>[^&\s#]+)",
    re.I)

# ---------------------------------------------------------------------------
# Vendor-prefixed keys. Unambiguous: if it matches, it is a credential.
# ---------------------------------------------------------------------------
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

# ---------------------------------------------------------------------------
# Identifiers
# ---------------------------------------------------------------------------
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z0-9.-]*"
                      r"[A-Za-z]{2,}\b")

# Length after the check digits is country-specific and not a multiple of
# four: a Dutch IBAN has 14. Grouping in fours silently stopped matching
# bare IBANs altogether, which the label rule masked.
IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]){10,30}\b")

OTP_RE = re.compile(
    r"(?P<label>\b(?:one[\s-]?time|verification|security|confirmation|"
    r"authentication|2fa|otp|pin|sms)[\s-]?(?:code|pin|password)?\b"
    r"[^\n\d]{0,24}?)(?P<secret>\b\d{4,8}\b)",
    re.IGNORECASE)

# ---------------------------------------------------------------------------
# Free-standing high-entropy runs.
#
# `-` is deliberately absent from the class. With it, "psych-pop-indie-rock"
# and "let's-actually-real-life" matched as single 20+ character tokens and
# were redacted as keys. `/` is absent for the same reason: it turned
# "github.com/anthropics/claude-code" into a match.
# ---------------------------------------------------------------------------
ENTROPY_RE = re.compile(r"\b[A-Za-z0-9+/=_]{24,}\b")
ENTROPY_THRESHOLD = 3.6

URL_RE = re.compile(
    r"https?://\S+"
    r"|\bwww\.\S+"
    # Unschemed host/path, the gap that let github.com/... through.
    r"|\b(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}/\S*",
    re.IGNORECASE)

CRED_BLOCK_RE = re.compile(
    r"(?P<host>\b(?:[\w-]+\.)+[a-z]{2,}(?:/\S*)?\s+)"
    r"(?P<user>[\w.+-]+(?:@[\w.-]+)?\s+)"
    r"(?P<secret>\S{6,})(?=\s|$)",
    re.IGNORECASE)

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


def _looks_like_secret(token):
    """A high-entropy run that cannot plausibly be a word or a number.

    Requires both a digit and a letter. Every false positive in the first
    version was pure prose; none of them mixed the two.
    """
    if len(token) < 24:
        return False
    if not (any(c.isdigit() for c in token) and any(c.isalpha() for c in token)):
        return False
    return _shannon(token) >= ENTROPY_THRESHOLD


def _mark(kind, tally):
    tally[kind] = tally.get(kind, 0) + 1
    return MARKER.format(kind=kind)


def _redact_labelled(text, tally):
    """Label-then-value, including the value-on-the-next-line case."""
    lines = text.split("\n")
    out = []
    pending = None            # kind whose value we expect on a later line

    for line in lines:
        if pending and line.strip():
            match = _VALUE_RE.search(line)
            if match and _is_value(match.group(0)):
                line = (line[:match.start()] + _mark(pending, tally)
                        + line[match.end():])
                pending = None
                out.append(line)
                continue
            # Still only punctuation (a `**` on its own line): keep waiting.
            if match and _PUNCT_ONLY.match(match.group(0)):
                out.append(line)
                continue
            pending = None
            out.append(line)
            continue

        for pattern, kind in LABEL_RULES:
            position = 0
            while True:
                match = pattern.search(line, position)
                if not match:
                    break
                tail = line[match.end():]
                value = _VALUE_RE.search(tail)
                if value and _is_value(value.group(0)):
                    start = match.end() + value.start()
                    end = match.end() + value.end()
                    marker = _mark(kind, tally)
                    line = line[:start] + marker + line[end:]
                    position = start + len(marker)
                elif not tail.strip() or (value
                                          and _PUNCT_ONLY.match(value.group(0))):
                    # Label ends the line, or is followed only by markup
                    # (`**Username:**`). Either way the value is below.
                    pending = kind
                    position = match.end()
                else:
                    position = match.end()
        out.append(line)

    return "\n".join(out)


def _redact_entropy(text, tally):
    """Entropy rule, applied outside URLs only."""
    def replace(match):
        token = match.group(0)
        if not _looks_like_secret(token):
            return token
        return _mark("key", tally)

    parts = []
    last = 0
    for url in URL_RE.finditer(text):
        parts.append(ENTROPY_RE.sub(replace, text[last:url.start()]))
        parts.append(url.group(0))
        last = url.end()
    parts.append(ENTROPY_RE.sub(replace, text[last:]))
    return "".join(parts)


def _redact_cred_blocks(text, tally):
    """`<host> <user> <password>` on one line, on credential-shaped lines only.

    Applied to running prose this rule matched any sentence containing a
    domain followed by two words. A credential block is a short standalone
    line, so lines with sentence punctuation or more than five tokens are
    skipped.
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
                return (match.group("host") + match.group("user")
                        + _mark("credential", tally))
            line = CRED_BLOCK_RE.sub(_cred, line)
        out.append(line)
    return "\n".join(out)


def _redact_login_lines(text, tally):
    """A credential-looking trailing token on a line carrying a login URL."""
    out = []
    for line in text.split("\n"):
        if LOGIN_URL_RE.search(line):
            stripped = LOGIN_URL_RE.sub(" ", line)
            tokens = stripped.split()
            if len(tokens) >= 2:
                secret = tokens[-1]
                if len(secret) >= 6 and not secret.endswith((".", ",", ":")):
                    line = (line[:line.rfind(secret)]
                            + _mark("credential", tally))
        out.append(line)
    return "\n".join(out)


def redact_text(text):
    """Return (redacted_text, {kind: count}).

    Order matters. Labelled and positional rules run first so a secret is
    typed by its context (`password`, `account`) rather than falling
    through to the vaguer `key`. The entropy rule runs last, on whatever
    context did not claim.
    """
    if not text:
        return text, {}
    tally = {}

    text = _redact_labelled(text, tally)
    text = OTP_RE.sub(
        lambda m: m.group("label") + _mark("otp", tally), text)
    text = URL_SECRET_RE.sub(
        lambda m: m.group("label") + _mark("key", tally), text)
    text = PREFIXED_KEY_RE.sub(lambda m: _mark("key", tally), text)

    def _iban(match):
        raw = match.group(0)
        # Enough digits to be an account number, not a postcode or a date.
        if sum(c.isdigit() for c in raw) < 10:
            return raw
        return _mark("iban", tally)
    text = IBAN_RE.sub(_iban, text)

    text = _redact_login_lines(text, tally)
    text = _redact_cred_blocks(text, tally)
    text = EMAIL_RE.sub(lambda m: _mark("email", tally), text)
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
