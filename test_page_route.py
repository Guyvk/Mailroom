#!/usr/bin/env python3
"""Checks for serving the page and rebuilding it when it has gone stale.

The page is generated, which used to mean you had to remember to
regenerate it — and a page that is merely old looks exactly like a change
that did not work. `GET /` rebuilds first when anything the build reads is
newer than the build, so a reload is the whole ritual.

What is worth proving, and is proved below: that a fresh page is served
without paying for a build, that a touched input does cause one, that a
failing build shows the failure rather than yesterday's page, and that
`?stale=1` still gets you in while a build is broken.

Runs against a temporary directory and a two-line stand-in for
build_app.py — no real page is built and no real data is read.

    ./venv/bin/python test_page_route.py
"""

import http.client
import os
import shutil
import sys
import tempfile
import textwrap
import threading
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

scratch = tempfile.mkdtemp(prefix="mailroom-page-")
os.environ["MAILROOM_DB"] = os.path.join(scratch, "store.db")
os.environ["MAILROOM_CONTACTS"] = os.path.join(scratch, "contacts.json")

import serve                                                     # noqa: E402
import summarise_chat                                            # noqa: E402

failures = []


def check(name, got, want):
    if got != want:
        failures.append(f"{name}\n    got:  {got!r}\n    want: {want!r}")


def ok(name, condition, detail=""):
    if not condition:
        failures.append(f"{name}{(chr(10) + '    ' + detail) if detail else ''}")


PAGE = os.path.join(scratch, "mailroom.html")
BUILDER = os.path.join(scratch, "build_app.py")
MESSAGES = os.path.join(scratch, "messages.json")
CONTACTS = os.path.join(scratch, "contacts.json")
TALLY = os.path.join(scratch, "builds")

# A stand-in for build_app.py: it writes a page saying which version of
# itself wrote it, and counts its own runs so a test can tell a rebuild
# from a page served off disk.
def install_builder(marker, fail=False):
    body = textwrap.dedent(f"""
        import sys
        with open({TALLY!r}, "a") as handle:
            handle.write("x")
        if {fail!r}:
            sys.stderr.write("the builder fell over: {marker}\\n")
            sys.exit(1)
        with open({PAGE!r}, "w") as handle:
            handle.write("<h1>{marker}</h1>")
    """)
    with open(BUILDER, "w") as handle:
        handle.write(body)
    return BUILDER


def newer_than_page(path):
    """Make `path` unambiguously newer than the page.

    Set rather than touched: two writes inside one filesystem timestamp
    tick would make this test pass or fail on how fast the machine is.
    """
    try:
        base = os.path.getmtime(PAGE)
    except OSError:
        return
    os.utime(path, (base + 10, base + 10))


def builds():
    try:
        with open(TALLY) as handle:
            return len(handle.read())
    except OSError:
        return 0


for path in (MESSAGES, CONTACTS):
    with open(path, "w") as handle:
        handle.write("{}")

install_builder("first build")

serve.ROOT = scratch
serve.PAGE_FILE = PAGE
serve.BUILD_SCRIPT = BUILDER
serve.MESSAGES_FILE = MESSAGES
summarise_chat.CONTACTS_FILE = CONTACTS

httpd = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
port = httpd.server_address[1]
threading.Thread(target=httpd.serve_forever, daemon=True).start()


def get(path):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
    conn.request("GET", path)
    response = conn.getresponse()
    status = response.status
    headers = dict(response.getheaders())
    body = (response.read() or b"").decode("utf-8", "replace")
    conn.close()
    return status, headers, body


try:
    # --- no page yet ------------------------------------------------------
    status, headers, body = get("/")
    check("a missing page is built on demand", status, 200)
    ok("and it is the page the builder wrote", "first build" in body, body[:200])
    check("it is served as a document",
          headers.get("Content-Type"), "text/html; charset=utf-8")
    # A cached copy would undo the whole point of rebuilding for the request.
    check("and never cached", headers.get("Cache-Control"), "no-store")
    check("one build so far", builds(), 1)

    # --- nothing has moved ------------------------------------------------
    status, _, body = get("/")
    check("a current page is served as it is", status, 200)
    check("without building again", builds(), 1)

    # --- the code changed -------------------------------------------------
    install_builder("second build")
    newer_than_page(BUILDER)
    status, _, body = get("/")
    check("a newer build_app.py is rebuilt", status, 200)
    ok("and the reload shows the change", "second build" in body, body[:200])
    check("that cost one build", builds(), 2)

    # --- data changed too -------------------------------------------------
    install_builder("third build")
    newer_than_page(MESSAGES)
    status, _, body = get("/")
    ok("newer mail rebuilds as well", "third build" in body, body[:200])

    install_builder("fourth build")
    newer_than_page(CONTACTS)
    status, _, body = get("/")
    ok("so do newer contacts", "fourth build" in body, body[:200])

    # --- the same page under its own name ---------------------------------
    status, _, body = get("/mailroom.html")
    check("the file's own name serves it too", status, 200)
    ok("with the same content", "fourth build" in body, body[:200])

    # --- a build that fails -----------------------------------------------
    before = builds()
    install_builder("on purpose", fail=True)
    newer_than_page(BUILDER)
    status, _, body = get("/")
    check("a failed rebuild is not a page", status, 500)
    ok("it says what the builder said",
       "the builder fell over: on purpose" in body, body[:400])
    ok("and it does not pass off the old page as current",
       "fourth build" not in body, body[:400])
    check("the failed build was attempted", builds(), before + 1)

    # The last good page is still on disk, and is still reachable. A broken
    # build should cost you today's changes, not the whole CRM.
    status, _, body = get("/?stale=1")
    check("the escape hatch answers", status, 200)
    ok("with the last good build", "fourth build" in body, body[:200])
    check("and does not try to build", builds(), before + 1)

    # --- everything else is still an endpoint -----------------------------
    status, headers, body = get("/nothing-here")
    check("an unknown path is still a 404", status, 404)
    ok("still answered as JSON",
       headers.get("Content-Type", "").startswith("application/json"),
       repr(headers.get("Content-Type")))

finally:
    httpd.shutdown()
    httpd.server_close()
    shutil.rmtree(scratch, ignore_errors=True)

if failures:
    print("page route: FAILED\n")
    for failure in failures:
        print(f"  {failure}\n")
    sys.exit(1)

print("page route: all checks passed")
