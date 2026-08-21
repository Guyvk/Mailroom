#!/usr/bin/env python3
"""Checks for a chat export dropped onto a contact in the CRM panel.

The destination is a synced folder, so what matters is what the endpoint
refuses: a name that tries to leave the folder, an archive that is not a
chat export, a second copy of one already filed. Every export here is
built in the test — no real conversation is read, pasted or committed.

    ./venv/bin/python test_drop_chat.py
"""

import base64
import io
import os
import shutil
import sys
import tempfile
import zipfile

import serve

failures = []


def check(name, got, want):
    if got != want:
        failures.append(f"{name}\n    got:  {got!r}\n    want: {want!r}")


def export(lines, inner="_chat.txt"):
    """A .zip shaped like a WhatsApp export, as raw bytes."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        bundle.writestr(inner, "\n".join(lines))
    return buffer.getvalue()


CHAT = [
    "[30/01/2024, 12:54:13] Jane Bloggs: hoi hoe is het ?",
    "[30/01/2024, 13:02:01] Guy: goed! en met jou",
    "[14/03/2024, 09:10:00] Jane Bloggs: prima, spreken we snel",
]


# --- the name we are willing to create -----------------------------------

check("keeps a WhatsApp name as it is",
      serve.safe_export_name("WhatsApp Chat - Jane Bloggs.zip"),
      "WhatsApp Chat - Jane Bloggs.zip")

check("a traversal keeps only its basename",
      serve.safe_export_name("../../../../etc/WhatsApp Chat - evil.zip"),
      "WhatsApp Chat - evil.zip")

check("a windows path keeps only its basename",
      serve.safe_export_name(r"C:\Users\me\WhatsApp Chat - Jane.zip"),
      "WhatsApp Chat - Jane.zip")

check("an absolute path cannot escape",
      serve.safe_export_name("/etc/passwd"),
      "WhatsApp Chat - passwd.zip")

check("a name without 'chat' gets the prefix, so it is indexed",
      serve.safe_export_name("jane-2024.zip"),
      "WhatsApp Chat - jane-2024.zip")

check("an empty name still produces one",
      serve.safe_export_name(""),
      "WhatsApp Chat - dropped.zip")

check("a name of only dots produces one",
      serve.safe_export_name("..."),
      "WhatsApp Chat - dropped.zip")

check("control characters are dropped",
      serve.safe_export_name("WhatsApp Chat - Ja\x00ne\n.zip"),
      "WhatsApp Chat - Jane.zip")

check("the extension is normalised, not doubled",
      serve.safe_export_name("WhatsApp Chat - Jane.ZIP"),
      "WhatsApp Chat - Jane.zip")

check("a very long name is cut to something creatable",
      len(serve.safe_export_name("chat " + "x" * 400 + ".zip")) <= 125,
      True)


# --- what actually lands in the folder ------------------------------------

folder = tempfile.mkdtemp(prefix="mailroom-drop-test-")
original_dir = serve.EXPORT_DIR
serve.EXPORT_DIR = folder
try:
    good = export(CHAT)

    name, facts, error = serve.store_export(good, "WhatsApp Chat - Jane.zip")
    check("a real export is accepted", error, None)
    check("it is filed under its own name", name, "WhatsApp Chat - Jane.zip")
    check("it is on disk", os.path.exists(os.path.join(folder, name)), True)
    check("the bytes are the ones we were given",
          open(os.path.join(folder, name), "rb").read(), good)
    check("it counted the messages", facts["messages_total"], 3)
    check("it found the counterpart", facts["participants"], ["Jane Bloggs"])
    check("day-first was proved by a day past the 12th",
          facts["dates_unambiguous"], True)

    # Nothing is unpacked. The messages keep one durable home.
    check("nothing was extracted beside it",
          sorted(os.listdir(folder)), ["WhatsApp Chat - Jane.zip"])

    # The same file again is the same export, not a second one.
    again_name, _, error = serve.store_export(good, "WhatsApp Chat - Jane.zip")
    check("re-dropping the same file is not an error", error, None)
    check("re-dropping reuses the file already filed",
          again_name, "WhatsApp Chat - Jane.zip")
    check("re-dropping made no second copy", len(os.listdir(folder)), 1)

    # A different chat under a name already taken must not overwrite it.
    other = export(CHAT + ["[15/03/2024, 10:00:00] Jane Bloggs: nog iets"])
    other_name, _, error = serve.store_export(other,
                                              "WhatsApp Chat - Jane.zip")
    check("a different export under a taken name is kept", error, None)
    check("it is suffixed the way a re-export is",
          other_name, "WhatsApp Chat - Jane 2.zip")
    check("the first file was not overwritten",
          open(os.path.join(folder, "WhatsApp Chat - Jane.zip"), "rb").read(),
          good)

    # Refusals. None of these may leave anything behind.
    before = sorted(os.listdir(folder))

    _, _, error = serve.store_export(b"this is not a zip at all", "chat.zip")
    check("a file that is not a zip is refused", bool(error), True)

    _, _, error = serve.store_export(export([], inner="notes.md"), "chat.zip")
    check("a zip with no transcript is refused", bool(error), True)

    _, _, error = serve.store_export(export(["nothing timestamped here"]),
                                     "chat.zip")
    check("a transcript with no messages is refused", bool(error), True)

    check("a refusal leaves nothing behind",
          sorted(os.listdir(folder)), before)

    # A missing exports folder is said plainly rather than created.
    serve.EXPORT_DIR = os.path.join(folder, "not-there")
    _, _, error = serve.store_export(good, "WhatsApp Chat - Jane.zip")
    check("a missing exports folder is refused", bool(error), True)
    check("and it is not created",
          os.path.exists(os.path.join(folder, "not-there")), False)
finally:
    serve.EXPORT_DIR = original_dir
    shutil.rmtree(folder, ignore_errors=True)


# --- the endpoint itself, over real HTTP ----------------------------------
#
# The import/merge/build chain is stubbed. It writes to the contact store,
# and a test that runs it either writes into real contacts or re-implements
# three scripts to prove something none of them is being asked here: that a
# request is read, checked and answered correctly.

import http.client
import json
import threading
from http.server import ThreadingHTTPServer

folder = tempfile.mkdtemp(prefix="mailroom-drop-http-")
serve.EXPORT_DIR = folder
serve.LINKS_FILE = os.path.join(folder, "whatsapp_links.json")

chain_ran = []


def stub_import(self, origin, created=(), dropped=None):
    chain_ran.append(dropped)
    self._send(200, {"ok": True, "steps": [], "review": [],
                     "created": list(created),
                     "dropped": dropped}, origin)


real_import = serve.Handler._import_chats
serve.Handler._import_chats = stub_import
httpd = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
port = httpd.server_address[1]
threading.Thread(target=httpd.serve_forever, daemon=True).start()


def post(path, payload, raw=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    body = raw if raw is not None else json.dumps(payload).encode()
    conn.request("POST", path, body,
                 {"Content-Type": "application/json", "Origin": "null"})
    response = conn.getresponse()
    status = response.status
    try:
        data = json.loads(response.read() or b"{}")
    except ValueError:
        data = {}
    conn.close()
    return status, data


def b64(data):
    return base64.b64encode(data).decode()


try:
    good = export(CHAT)

    status, data = post("/crm/drop-chat", {
        "contact": "jane-bloggs-1234ab", "filename": "WhatsApp Chat - Jane.zip",
        "zip_base64": b64(good)})
    check("a dropped export is accepted", status, 200)
    check("it reports the file it filed",
          data.get("dropped", {}).get("file"), "WhatsApp Chat - Jane.zip")
    check("it reports the message count",
          data.get("dropped", {}).get("messages"), 3)
    check("it reports who the chat is with",
          data.get("dropped", {}).get("participants"), ["Jane Bloggs"])
    check("the export is in the folder",
          os.path.exists(os.path.join(folder, "WhatsApp Chat - Jane.zip")),
          True)
    check("the import chain was run", len(chain_ran), 1)

    links = json.load(open(serve.LINKS_FILE, encoding="utf-8"))
    check("the assignment was written",
          links["WhatsApp Chat - Jane.zip"]["contact"], "jane-bloggs-1234ab")
    check("and recorded as a drop",
          links["WhatsApp Chat - Jane.zip"]["by"], "drop")

    # Refusals. None of them may run the chain or leave a file behind.
    before = sorted(os.listdir(folder))
    chain_ran.clear()

    status, data = post("/crm/drop-chat",
                        {"filename": "chat.zip", "zip_base64": b64(good)})
    check("a drop with no contact is refused", status, 400)

    status, data = post("/crm/drop-chat", {"contact": "someone"})
    check("a drop with no file is refused", status, 400)

    status, data = post("/crm/drop-chat",
                        {"contact": "someone", "filename": "chat.zip",
                         "zip_base64": "not base64 !!"})
    check("a body that is not base64 is refused", status, 400)

    status, data = post("/crm/drop-chat",
                        {"contact": "someone", "filename": "chat.zip",
                         "zip_base64": b64(b"this is not a zip")})
    check("a file that is not a chat export is refused", status, 422)
    check("and it says why", bool(data.get("error")), True)

    status, data = post("/crm/drop-chat",
                        {"contact": "someone", "filename": "chat.zip",
                         "zip_base64": b64(b"x" * (serve.MAX_DROP_BYTES + 1))})
    check("a file over the limit is refused", status, 413)

    status, _ = post("/crm/drop-chat", None, raw=b"{not json")
    check("an unreadable body is refused", status, 400)

    check("no refusal ran the import chain", chain_ran, [])
    check("no refusal left a file behind",
          sorted(os.listdir(folder)), before)

    # The route exists only under its own path.
    status, _ = post("/crm/drop-chats", {"contact": "x"})
    check("a near-miss path is a 404", status, 404)
finally:
    httpd.shutdown()
    serve.Handler._import_chats = real_import
    shutil.rmtree(folder, ignore_errors=True)


if failures:
    print(f"{len(failures)} check(s) failed:\n")
    for failure in failures:
        print(f"  {failure}\n")
    sys.exit(1)
print("all drop-chat checks passed")
