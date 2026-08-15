#!/usr/bin/env python3
"""Fixtures for the outbound redaction pass.

Every secret in this file is invented. No real mail, and no real
credential, is ever pasted here — CLAUDE.md requires it and it would put
the thing we are trying to protect into a tracked file.

The negative cases matter as much as the positive ones. A redactor that
eats ordinary prose gets switched off, and a switched-off redactor
protects nothing.
"""

import sys

from mailroom.redact import redact_record, redact_text

PASSES = []
FAILS = []


def check(name, condition, detail=""):
    (PASSES if condition else FAILS).append((name, detail))


def redacts(name, text, kind, must_not_contain):
    out, tally = redact_text(text)
    check(f"{name}: secret removed", must_not_contain not in out,
          f"still present in {out!r}")
    check(f"{name}: typed {kind}", kind in tally, f"got {tally!r}")


def keeps(name, text):
    out, tally = redact_text(text)
    check(f"{name}: left alone", out == text, f"changed to {out!r}")


# --- labelled passwords ----------------------------------------------------
redacts("password colon", "Password: hunter2quux", "password", "hunter2quux")
redacts("wachtwoord nl", "wachtwoord: geheim9xyz", "password", "geheim9xyz")
redacts("pwd short", "pwd=Zt4rrq!", "password", "Zt4rrq!")
redacts("password is", "The password is Tr0ub4dor", "password", "Tr0ub4dor")
redacts("wachtwoord luidt", "Het wachtwoord luidt Qw3rtyZ", "password",
        "Qw3rtyZ")

# The label survives so the reader knows what was taken.
out, _ = redact_text("Password: hunter2quux")
check("marker keeps label", out == "Password: [REDACTED:password]", repr(out))

# --- control-panel block ---------------------------------------------------
redacts("cred block",
        "cp.example-host.nl  guy@example.com  Xj4mLp0q2",
        "credential", "Xj4mLp0q2")

# --- login URL adjacency ---------------------------------------------------
redacts("login url line",
        "https://cp.example.nl/login  guyvk  Mn8xZq2w",
        "credential", "Mn8xZq2w")
keeps("bare login url", "Log in at https://example.nl/login when you can.")

# --- keys and tokens -------------------------------------------------------
redacts("openai key", "key sk-abcdefghij0123456789ABCD", "key",
        "sk-abcdefghij0123456789ABCD")
redacts("github pat", "use ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123", "key",
        "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123")
redacts("aws id", "AKIAIOSFODNN7EXAMPLE", "key", "AKIAIOSFODNN7EXAMPLE")
redacts("api key label", "api_key: 9f8e7d6c5b4a39281706", "key",
        "9f8e7d6c5b4a39281706")
redacts("jwt", "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0."
        "dozjgNryP4J3jVmNHl0w5N", "key", "dozjgNryP4J3jVmNHl0w5N")

# --- one-time codes --------------------------------------------------------
redacts("otp", "Your verification code is 483927", "otp", "483927")
redacts("2fa", "2FA code: 8812", "otp", "8812")

# --- IBAN ------------------------------------------------------------------
redacts("iban nl", "NL91ABNA0417164300", "iban", "NL91ABNA0417164300")
keeps("not an iban", "Meeting in NL22 next week.")

# --- prose must survive ----------------------------------------------------
keeps("plain prose", "Hi Guy, can we move the call to Thursday afternoon?")
keeps("dutch prose", "Ik heb de site gisteren overgezet, alles werkt nu.")
keeps("url only", "See https://example.com/page for the details.")
keeps("date", "Released 2026-08-14 as planned.")
keeps("long word", "Unaufmerksamkeitsblindheit is a real word.")
keeps("email address", "Reach me at guy@example.com any time.")

# --- record-level ----------------------------------------------------------
record = {
    "message_id": "<abc@example.com>",
    "subject": "Login details, password: Sw0rdf1sh99",
    "body_text": "Panel: https://cp.example.nl/login\nwachtwoord: Zt9qLm4x",
    "body_raw": "wachtwoord: Zt9qLm4x",
    "body_html": "<p>pwd: Zt9qLm4x</p>",
    "snippet": "password: Sw0rdf1sh99",
    "from": [{"email": "someone@example.com"}],
}
clean = redact_record(record)

for field in ("subject", "body_text", "body_raw", "body_html", "snippet"):
    check(f"record {field} scrubbed", "Zt9qLm4x" not in clean[field]
          and "Sw0rdf1sh99" not in clean[field], repr(clean[field]))

check("record reports tally", clean.get("redacted", {}).get("password", 0) >= 3,
      repr(clean.get("redacted")))
check("input not mutated", record["body_text"] == "Panel: "
      "https://cp.example.nl/login\nwachtwoord: Zt9qLm4x",
      "redact_record mutated its input — data/ would be corrupted")
check("non-target field untouched",
      clean["from"] == record["from"] and
      clean["message_id"] == record["message_id"])

# --- report ----------------------------------------------------------------
for name, detail in FAILS:
    print(f"FAIL  {name}" + (f"\n      {detail}" if detail else ""))
print(f"\n{len(PASSES)} passed, {len(FAILS)} failed")
sys.exit(1 if FAILS else 0)
