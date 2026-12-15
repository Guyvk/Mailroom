#!/usr/bin/env python3
"""A fetch that finds nothing new loads and writes nothing big, and a
fetch that finds anything at all still produces the whole archive.

    ./venv/bin/python test_quiet_fetch.py
"""
import json
import os
import sys
import tempfile
from unittest import mock

import fetch_mail
from mailroom import cache, config, normalize

ACCOUNTS = [{"key": k, "label": k, "address": f"{k}@example.com",
             "route": "fake", "inbox_days": 180, "sent_limit": 10}
            for k in ("one", "two")]


class Box:
    """Two pretend mailboxes behind one route shaped like the real ones."""

    def __init__(self):
        self.mail = {"one": {"a": True, "b": False}, "two": {"c": False}}
        self.broken, self.failures, self.loaded = set(), {}, []

    def fetch(self, account, interactive=True, progress=print, known=None):
        key = account["key"]
        if key in self.broken:
            raise RuntimeError("no network")
        mail = self.mail[key]
        unread = [i for i, flag in mail.items() if flag]
        mark = cache.fingerprint(account, [], list(mail), unread)
        meta = {"fingerprint": mark, "failures": self.failures.get(key, [])}
        if known and known == mark:
            return None, meta
        self.loaded.append(key)
        return [{"message_id": i, "account_key": key, "direction": "inbox",
                 "source_id": i, "unread": flag, "date": "2026-12-15T10:00",
                 "subject": "café \U0001f3b5"}
                for i, flag in mail.items()], meta


def run(box, tmp, *flags):
    """(exit code, accounts loaded, did the archive change, the archive)"""
    path = lambda name: os.path.join(tmp, name)
    box.loaded = []
    with mock.patch.multiple(config, DATA_DIR=tmp, load_dotenv=lambda: None,
                             load_roster=lambda: [dict(a) for a in ACCOUNTS],
                             migrate_legacy_token=lambda a: None), \
            mock.patch.multiple(fetch_mail, MERGED_FILE=path("messages.json"),
                                STATE_FILE=path("state.json"),
                                CHECKED_FILE=path("checked.json"),
                                ROUTES={"fake": box.fetch}), \
            mock.patch.object(sys, "argv", ["fetch_mail.py", *flags]), \
            open(os.devnull, "w") as quiet, \
            mock.patch.object(sys, "stdout", quiet), \
            mock.patch.object(sys, "stderr", quiet):
        before = fetch_mail.merged_stamp()
        try:
            fetch_mail.main()
        except SystemExit as exc:
            code = exc.code
        changed = fetch_mail.merged_stamp() != before
    with open(path("messages.json"), encoding="utf-8") as handle:
        archive = json.load(handle)
    assert os.path.exists(path("checked.json"))
    return code, box.loaded, changed, archive


def ids(archive):
    return {m["message_id"]: m["unread"] for m in archive["messages"]}


def main():
    with tempfile.TemporaryDirectory() as tmp:
        box = Box()
        everything = {"a": True, "b": False, "c": False}

        code, loaded, changed, archive = run(box, tmp)
        assert (code, loaded, changed) == (0, ["one", "two"], True)
        assert ids(archive) == everything
        assert archive["messages"][0]["subject"] == "café \U0001f3b5"
        with open(os.path.join(tmp, "messages.json"), "rb") as handle:
            assert handle.read().isascii(), "the archive is ASCII JSON"

        assert run(box, tmp)[:3] == (0, [], False), "nothing new, no writing"

        # One new message: that account is loaded, the other still there.
        box.mail["two"]["d"] = True
        code, loaded, changed, archive = run(box, tmp)
        assert (code, loaded, changed) == (0, ["two"], True)
        assert ids(archive) == {**everything, "d": True}

        # Read elsewhere, or gone from the inbox: both are news.
        box.mail["one"]["a"] = False
        assert ids(run(box, tmp)[3])["a"] is False
        del box.mail["one"]["b"]
        assert "b" not in ids(run(box, tmp)[3])
        assert run(box, tmp)[:3] == (0, [], False)

        # A failure is written once, keeps the mail, and stays a failure.
        box.broken.add("one")
        code, loaded, changed, archive = run(box, tmp)
        assert (code, changed, archive["complete"]) == (1, True, False)
        assert set(ids(archive)) == {"a", "c", "d"}
        assert run(box, tmp)[:3] == (1, [], False)
        box.mail["two"]["e"] = True
        code, loaded, changed, archive = run(box, tmp)
        assert code == 1 and set(ids(archive)) == {"a", "c", "d", "e"}
        box.broken.clear()
        code, loaded, changed, archive = run(box, tmp)
        assert (code, changed, archive["complete"]) == (0, True, True)
        assert set(ids(archive)) == {"a", "c", "d", "e"}
        assert run(box, tmp)[:3] == (0, [], False)

        # An archive that changed behind the state, or grew old, is redone.
        merged = os.path.join(tmp, "messages.json")
        os.utime(merged)
        assert run(box, tmp)[2], "an archive somebody touched"
        assert not run(box, tmp)[2]
        with mock.patch.object(fetch_mail, "FULL_EVERY_SECONDS", 0):
            assert run(box, tmp)[2], "an archive past its age"

        # An account file that went missing is fetched, not left out.
        os.unlink(os.path.join(tmp, "one.json"))
        box.mail["two"]["f"] = True
        assert set(ids(run(box, tmp)[3])) == {"a", "c", "d", "e", "f"}

        # A message that would not download is tried again next time.
        box.failures["two"] = [{"id": "g", "error": "x"}]
        box.mail["two"]["h"] = True
        run(box, tmp)
        assert run(box, tmp)[1] == ["two"]

        # --only still carries the rest, and is never skipped.
        box.failures.clear()
        code, loaded, changed, archive = run(box, tmp, "--only", "one")
        assert loaded == ["one"] and changed and "c" in ids(archive)

    a = ACCOUNTS[0]
    base = cache.fingerprint(a, ["s"], ["1", "2"], ["1"])
    assert base == cache.fingerprint(a, ["s"], ["1", "2"], ["1", "old"]), \
        "unread mail outside the window is not news"
    assert base != cache.fingerprint(dict(a, label="x"), ["s"], ["1", "2"], ["1"])
    with mock.patch.object(normalize, "SCHEMA_VERSION", -1):
        assert base != cache.fingerprint(a, ["s"], ["1", "2"], ["1"])
    print("ok")


if __name__ == "__main__":
    main()
