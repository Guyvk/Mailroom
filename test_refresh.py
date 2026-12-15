#!/usr/bin/env python3
"""The fetch schedule, and backups keeping their own pace.

    ./venv/bin/python test_refresh.py
"""
import os
import sys
import tempfile
import time
from unittest import mock

import fetch_mail
import install_agent
import refresh
import serve


def runs(stamp_age, *flags, said="", archived=False, kinds=False):
    """The steps one refresh takes, with the last backup stamp_age old.

    Every path refresh.py writes is a scratch one: a stamp left in data/
    would tell the next real backup the archive was already safe.
    """
    steps = []

    def run(label, args, timeout):
        steps.append((label, args))
        return True, said if label == "fetch mail" else ""

    with tempfile.TemporaryDirectory() as tmp:
        stamp = os.path.join(tmp, "stamp")
        if stamp_age is not None:
            open(stamp, "w").close()
            then = time.time() - stamp_age
            os.utime(stamp, (then, then))
        archive = os.path.join(tmp, "messages.json")
        open(archive, "w").close()
        if archived:
            with open(os.path.join(tmp, "archived"), "w") as handle:
                handle.write(str(os.stat(archive).st_mtime_ns))
        open(os.path.join(tmp, "mailroom.html"), "w").close()
        with mock.patch.multiple(
                refresh, run=run, BACKUP_STAMP=stamp, ROOT=tmp,
                ARCHIVE=archive,
                ARCHIVE_STAMP=os.path.join(tmp, "archived"),
                LOG_FILE=os.path.join(tmp, "log"),
                LOCK_FILE=os.path.join(tmp, "lock"),
                ask_contacts_sync=lambda: None,
                backup_passphrase_available=lambda: True), \
                mock.patch.object(sys, "argv", ["refresh.py", *flags]):
            assert refresh.main() == 0
            if kinds:
                assert refresh.archive_backed_up()
                return [a for label, a in steps if label == "backup"][0][1:]
            return [label for label, _ in steps], refresh.backup_due()


def test_backup_pace():
    assert runs(None) == (["fetch mail", "intake form", "build page",
                           "backup"], False), "no stamp: back up, then wait"
    assert "backup" not in runs(15 * 60)[0]
    assert "backup" not in runs(3 * 3600)[0]
    assert "backup" in runs(4 * 3600)[0]
    assert "backup" in runs(-3600)[0], "a stamp from the future is due"
    assert runs(None, "--no-backup") == (
        ["fetch mail", "intake form", "build page"], True)


def test_quiet_run():
    assert fetch_mail.NOTHING_NEW.startswith(refresh.NOTHING_NEW)
    assert runs(60, said=fetch_mail.NOTHING_NEW)[0] == [
        "fetch mail", "intake form"], "nothing new: no build, no backup"
    # A quiet run can be the one a backup falls on, and the archive may have
    # changed since the last one.
    quiet = {"said": fetch_mail.NOTHING_NEW, "kinds": True}
    assert runs(None, **quiet) == ["--all"]
    assert runs(None, archived=True, **quiet) == ["--crm", "--files"]


def test_schedule():
    slots = install_agent.build_plist()["StartCalendarInterval"]
    assert slots == [{"Minute": m} for m in (0, 15, 30, 45)]
    assert install_agent.describe(slots) == "every hour at :00, :15, :30, :45"
    fixed = install_agent.schedule([7, 13])
    assert fixed == [{"Hour": 7, "Minute": 0}, {"Hour": 13, "Minute": 0}]
    assert install_agent.describe(fixed) == "07:00, 13:00"
    assert install_agent.build_serve_plist()["ProcessType"] == "Interactive"


def test_fetched_at():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "messages.json")
        assert serve.fetched_at(path) is None
        fetch_mail.write_json_atomic(
            path, {"fetched_at": "2026-12-15T11:41:40+00:00", "messages": []})
        assert serve.fetched_at(path) == "2026-12-15T11:41:40+00:00"


if __name__ == "__main__":
    test_backup_pace()
    test_quiet_run()
    test_schedule()
    test_fetched_at()
    print("ok")
