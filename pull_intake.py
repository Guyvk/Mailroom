#!/usr/bin/env python3
"""Collect people who filled in the intake form, as proposed contacts.

    ./venv/bin/python pull_intake.py

Reads the Supabase `intake` table, saves each entry into `pending` as a
hand-added contact waiting on Apply, then deletes the entries it saved.
refresh.py runs this on every refresh. See mailroom/intake.py.

Exit 0 when it worked or is simply not set up yet (no secret key in .env —
a machine that has not been given one has not opted in), 1 on a real
failure, which leaves every entry where it was.
"""

import sys

from mailroom import intake


def main():
    _, secret = intake.settings()
    if not secret:
        print("intake: skipped, MAILROOM_SUPABASE_SECRET_KEY is not in .env")
        return 0
    try:
        result = intake.pull()
    except (intake.IntakeError, OSError) as exc:
        print(f"intake: FAILED, {exc}")
        return 1
    except Exception as exc:        # requests' own errors, a bad reply
        print(f"intake: FAILED, {type(exc).__name__}: {exc}")
        return 1

    added = result["added"]
    if added:
        print(f"intake: {len(added)} new, waiting on Apply: "
              + ", ".join(added))
    else:
        print("intake: nothing new")
    for p in result.get("projects") or []:
        print(f"intake: project on the board, at Open: {p['title']} "
              f"({p['contact']})")
    for cid, where in result["skipped"]:
        print(f"intake: {cid} already {where}, cleared from the form table")
    if result["refused"]:
        print(f"intake: {len(result['refused'])} unusable entr"
              f"{'y' if len(result['refused']) == 1 else 'ies'} discarded "
              f"(no name, or no address and no number)")
    if result["more"]:
        print("intake: more are waiting; they come in on the next run")
    return 0


if __name__ == "__main__":
    sys.exit(main())
