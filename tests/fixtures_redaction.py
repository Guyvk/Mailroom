#!/usr/bin/env python3
"""Synthetic fixtures for the outbound redaction pass.

Every string here is invented. No real mail and no real credential is ever
pasted into this file — CLAUDE.md requires it, and doing so would commit
the thing the redactor exists to protect.

The suite is deliberately balanced. Cases 1-11 are under-firing: a secret
that must not survive. Cases 12-18 are over-firing: ordinary text that must
come through untouched. A redactor tuned only against the first half
mangles real mail and gets switched off, which protects nothing.

Several cases are regressions with a known origin, noted inline: the
markdown username label, the hyphenated compound, the unschemed repo URL,
the bare IBAN, and the label word that is also an English noun.

Run directly:  ./venv/bin/python tests/fixtures_redaction.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mailroom.redact import redact_record, redact_text  # noqa: E402

# Each case: (name, text, must_vanish, must_be_typed, must_survive)
#   must_vanish     substrings that must NOT appear in the output
#   must_be_typed   redaction kinds that must appear in the tally
#   must_survive    substrings that MUST still appear (context preserved)
CASES = [
    # ---- under-firing: secrets that must be caught ----------------------
    ("1 labelled password",
     "Password: Hn7qLm2xT",
     ["Hn7qLm2xT"], ["password"], ["Password:"]),

    ("2 dutch password label",
     "Wachtwoord: Zq9rTm4x",
     ["Zq9rTm4x"], ["password"], ["Wachtwoord:"]),

    ("3 value on the following line",
     # The Workspace shape: label ends the line, value sits below it.
     "Your new account\n\n**Username:\nnew.person@example.org\n",
     ["new.person@example.org"], ["username"], ["**Username:"]),

    ("3b markdown label, value below",
     # The shape that actually failed: `**Username:**` offers `**` as the
     # value, so the address on the next line survived in plaintext.
     "Welcome to your workspace\n\n**Username:**\n\nnew.person@example.org\n",
     ["new.person@example.org"], ["username"], ["**Username:"]),

    ("4 token in a url fragment",
     "Open https://example.com/login#token=Ab3xQ9zK2mVr0pLw to sign in.",
     ["Ab3xQ9zK2mVr0pLw"], ["key"], ["https://example.com/login#token="]),

    ("5 code in a url query",
     "Visit https://example.org/verify?code=884213xyz please.",
     ["884213xyz"], ["key"], ["?code="]),

    ("6 vendor prefixed key",
     "export KEY=sk-abcdefghij0123456789ABCDEF",
     ["sk-abcdefghij0123456789ABCDEF"], ["key"], ["export"]),

    ("7 free-standing high-entropy run",
     "The blob is Xk9mQ2pLw7Zr4tYv8Bn3Hd6Fj1 and expires soon.",
     ["Xk9mQ2pLw7Zr4tYv8Bn3Hd6Fj1"], ["key"], ["expires soon"]),

    ("8 email address in a body",
     "Forwarded from someone.else@example.net yesterday.",
     ["someone.else@example.net"], ["email"], ["Forwarded from"]),

    ("9 iban and account label",
     "IBAN: NL91ABNA0417164300",
     ["NL91ABNA0417164300"], ["account"], ["IBAN:"]),

    ("9b bare iban, no label",
     # Caught by shape alone. Length after the check digits is 14 here,
     # which a four-character grouping rule silently fails to match.
     "Transfer to NL91ABNA0417164300 before Friday.",
     ["NL91ABNA0417164300"], ["iban"], ["before Friday"]),

    ("9c postcode is not an iban",
     "Meeting in NL22 next week, room AB12.",
     [], [], ["NL22", "AB12"]),

    ("10 invoice document number",
     "Invoice number: INV-2026-0098412",
     ["INV-2026-0098412"], ["document"], ["Invoice number:"]),

    ("11 one-time code",
     "Your verification code is 483927.",
     ["483927"], ["otp"], ["verification code"]),

    ("11b more vendor prefixes",
     "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123 and AKIAIOSFODNN7EXAMPLE",
     ["ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123", "AKIAIOSFODNN7EXAMPLE"],
     ["key"], []),

    ("11c jwt",
     "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N",
     ["dozjgNryP4J3jVmNHl0w5N"], ["key"], []),

    ("11d control-panel credential block",
     "cp.example-host.nl  admin.user  Xj4mLp0q2",
     ["Xj4mLp0q2"], ["credential"], ["cp.example-host.nl"]),

    # ---- over-firing: prose that must survive intact ---------------------
    ("12 hyphenated compounds are not keys",
     # The exact shape that produced [REDACTED:key] mid-sentence before:
     # a hyphen-joined run long enough to clear the length floor.
     "A psych-pop-indie-rock-revival band, self-described as "
     "genre-defying-but-not-really.",
     [], [], ["psych-pop-indie-rock-revival", "genre-defying-but-not-really"]),

    ("13 unschemed repo url survives",
     "The entire harness. github.com/anthropics/claude-code Star it.",
     [], [], ["github.com/anthropics/claude-code"]),

    ("14 long ordinary words survive",
     "Unaufmerksamkeitsblindheit and antidisestablishmentarianism both "
     "clear twenty characters.",
     [], [], ["Unaufmerksamkeitsblindheit", "antidisestablishmentarianism"]),

    ("15 apostrophes and marketing urls survive",
     "One of the funnier let's-do-this attempts. "
     "See https://news.example.com/track/aGVsbG8gdGhlcmUgZnJpZW5k for more.",
     [], [], ["let's-do-this",
              "https://news.example.com/track/aGVsbG8gdGhlcmUgZnJpZW5k"]),

    ("16 plain correspondence survives",
     "Hoi Guy, ik heb de site gisteren overgezet. Kun je even kijken of "
     "alles werkt? Groeten, R.",
     [], [], ["ik heb de site gisteren overgezet"]),

    ("17 bare login url is not a credential",
     "Log in at https://example.nl/login when you can.",
     [], [], ["https://example.nl/login"]),

    ("18 label words that are ordinary nouns",
     # `secret` and `token` are label words. With a permissive copula
     # separator this sentence parsed as an assignment and redacted the
     # word after "are".
     "Maddie's Secret are sometimes jarring, and her token gestures are too.",
     [], [], ["sometimes jarring", "token gestures"]),
]

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append((name, detail))


def run():
    for name, text, vanish, kinds, survive in CASES:
        out, tally = redact_text(text)
        for needle in vanish:
            check(f"{name}: removes secret", needle not in out,
                  "secret survived redaction")
        for kind in kinds:
            check(f"{name}: types as {kind}", kind in tally,
                  f"tally was {sorted(tally)}")
        for needle in survive:
            check(f"{name}: preserves context", needle in out,
                  f"lost {needle!r} from output")
        if not vanish and not kinds:
            check(f"{name}: no redaction at all", out == text,
                  "text was modified but should have been left alone")

    # Record level: every outbound field is covered, input is not mutated.
    record = {
        "message_id": "<abc@example.com>",
        "subject": "Login, password: Sw0rdf1sh99",
        "body_text": "wachtwoord: Zt9qLm4x",
        "body_raw": "wachtwoord: Zt9qLm4x",
        "body_html": "<p>pwd: Zt9qLm4x</p>",
        "snippet": "password: Sw0rdf1sh99",
        "from": [{"email": "someone@example.com"}],
    }
    before = dict(record)
    clean = redact_record(record)
    for field in ("subject", "body_text", "body_raw", "body_html", "snippet"):
        check(f"record: {field} scrubbed",
              "Zt9qLm4x" not in clean[field]
              and "Sw0rdf1sh99" not in clean[field], repr(clean[field]))
    check("record: reports a tally", bool(clean.get("redacted")))
    check("record: input not mutated", record == before,
          "redact_record mutated its input — data/ would be corrupted")
    check("record: untargeted fields untouched",
          clean["message_id"] == record["message_id"])

    for name, detail in FAILS:
        print(f"FAIL  {name}" + (f"\n      {detail}" if detail else ""))
    print(f"\n{len(PASSES)} passed, {len(FAILS)} failed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(run())
