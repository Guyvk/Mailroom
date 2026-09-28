#!/usr/bin/env python3
"""Keeping people on a reply can only ever narrow who gets it.

    ./venv/bin/python test_reply_cc.py

Replies drop the Cc, and that is how a thread's other readers quietly stop
hearing from you — the Apple Support thread on 2026-08-31 had cc'd the
same address four times and the Mailroom reply did not. Tick boxes fix it.

What must stay true is the rule they are built inside: recipients come
from the archived message and nowhere else. The boxes SUBTRACT from the
original's own Cc header; nothing anywhere adds to it. So the interesting
tests are the refusals — an address the page invented, one smuggled in
with different casing or whitespace, and the empty case.
"""

import sys

sys.path.insert(0, __file__.rsplit("/", 1)[0])
from mailroom import send_mail                          # noqa: E402

failures = []


def check(ok, label):
    print(("  ok   " if ok else "  FAIL ") + label)
    if not ok:
        failures.append(label)


ORIGINAL = {
    "subject": "Re: 20000144567202",
    "from": [{"name": "Apple Support", "email": "acsupportcase@apple.com"}],
    "cc": [{"name": "Guy", "email": "guyvk@hotmail.com"},
           {"name": "", "email": "Someone.Else@Example.COM"}],
}

print("what it keeps")
check(send_mail.reply_cc(ORIGINAL, []) == [], "nothing ticked is no cc")
check(send_mail.reply_cc(ORIGINAL, ["guyvk@hotmail.com"])
      == ["guyvk@hotmail.com"], "one ticked is that one")
check(send_mail.reply_cc(ORIGINAL, ["guyvk@hotmail.com",
                                    "Someone.Else@Example.COM"])
      == ["guyvk@hotmail.com", "Someone.Else@Example.COM"],
      "both ticked keeps both, in the original's own casing")
check(send_mail.reply_cc(ORIGINAL, ["GUYVK@HOTMAIL.COM"])
      == ["guyvk@hotmail.com"],
      "matching ignores case but the address sent is the original's")
check(send_mail.reply_cc(ORIGINAL, ["  guyvk@hotmail.com  "])
      == ["guyvk@hotmail.com"], "surrounding space does not defeat the check")
check(send_mail.reply_cc(ORIGINAL, ["guyvk@hotmail.com",
                                    "guyvk@hotmail.com"])
      == ["guyvk@hotmail.com"], "a repeat is not cc'd twice")


def refuses(wanted, label):
    try:
        send_mail.reply_cc(ORIGINAL, wanted)
        check(False, label)
    except send_mail.SendError:
        check(True, label)


print("what it refuses — the whole point")
refuses(["attacker@evil.com"], "an address not on the message is refused")
refuses(["guyvk@hotmail.com", "attacker@evil.com"],
        "one bad address refuses the send rather than silently dropping it")
refuses(["acsupportcase@apple.com"],  # From is not To or Cc
        "even the sender cannot be added as a cc through this route")
check(send_mail.reply_cc({"cc": []}, []) == [],
      "a message with no cc and nothing ticked is fine")
refuses_original = {"cc": []}
try:
    send_mail.reply_cc(refuses_original, ["anyone@example.com"])
    check(False, "a message with no cc refuses every address")
except send_mail.SendError:
    check(True, "a message with no cc refuses every address")

print("Reply All: the To line counts too (2026-09-25)")
NELSON = {
    "subject": "Re: Vervolggesprek en kennismaking met Guy",
    "from": [{"name": "Nelson da Silva", "email": "nelson@pr.co"}],
    "to": [{"name": "Rieko | JetConsult", "email": "rieko@jetconsult.com"}],
    "cc": [{"name": "Guy van Koolwijk", "email": "guy@pr.co"}],
}
check(send_mail.reply_cc(NELSON, ["rieko@jetconsult.com"])
      == ["rieko@jetconsult.com"],
      "someone the original was addressed to can be kept on the reply")
try:
    send_mail.reply_cc(NELSON, ["rieko@jetconsult.com", "new@stranger.nl"])
    check(False, "the To line widens nothing beyond the original's headers")
except send_mail.SendError:
    check(True, "the To line widens nothing beyond the original's headers")
m = send_mail.build_reply(NELSON, "hi", from_name="Guy", from_address="guy@pr.co",
                          cc=send_mail.reply_cc(NELSON, ["rieko@jetconsult.com"]))
check(m["To"] == "nelson@pr.co" and m["Cc"] == "rieko@jetconsult.com",
      "the sender is To and the rest of the thread is Cc")

import build_app                                        # noqa: E402
others = build_app.reply_others(
    dict(NELSON, to=NELSON["to"] + [{"name": "N", "email": "Nelson@pr.co"}],
         cc=NELSON["cc"] + [{"name": "R", "email": "RIEKO@jetconsult.com"}]),
    "nelson@pr.co", "guy@pr.co")
check([p["email"] for p in others] == ["rieko@jetconsult.com"],
      "the page offers the thread minus you and the sender, each once")

print("the built message carries it")
message = send_mail.build_reply(
    ORIGINAL, "hello", from_name="Guy", from_address="guyvankool@gmail.com",
    cc=send_mail.reply_cc(ORIGINAL, ["guyvk@hotmail.com"]))
check(message["Cc"] == "guyvk@hotmail.com", "Cc header is set")
check(message["To"] == "acsupportcase@apple.com",
      "To still comes from the original and is unchanged")

plain = send_mail.build_reply(
    ORIGINAL, "hello", from_name="Guy", from_address="guyvankool@gmail.com",
    cc=None)
check(plain["Cc"] is None, "no cc means no Cc header at all")

if failures:
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1)
print("\nreply cc: all checks passed")
