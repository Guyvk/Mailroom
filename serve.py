#!/usr/bin/env python3
"""Localhost-only endpoints for the Mailroom page.

    GET /crm/lookup?email=<address>

    200  {"found": true,  "record": {...}}
    200  {"found": false, "record": null}      no match
    400  bad or missing email parameter
    404  any other path
    503  contacts.json / crm_matches.json missing or unreadable

    GET /crm/import-chats

    200  {"ok": true,  "steps": [...]}         re-imported and rebuilt
    500  {"ok": false, "steps": [...]}         a step failed, output included

    GET /crm/link-chat?file=<export filename>&contact=<id>

    200  {"ok": true, "steps": [...], "review": [...]}   assigned, re-imported
    400  missing file or contact parameter
    404  no indexed chat with that filename
    500  a step of the re-import failed

    GET /crm/summarise?contact=<id>

    200  {"ok": true, "profile": {...}}        model output, verbatim
    400  missing contact parameter
    404  no indexed WhatsApp chat for that contact
    424  no API key, or the anthropic package is missing
    502  the model returned something that was not JSON
    503  whatsapp.json missing — run import_whatsapp.py

Scope, deliberately narrow:

- Binds 127.0.0.1 only. Never 0.0.0.0 — contact data must not leave this
  machine, and a bind to all interfaces would expose the CRM to the network.
- Three routes. No directory listing, no static files, no PUT/POST/DELETE.
- This file writes nothing itself. /crm/lookup reads the JSON stores;
  /crm/summarise reads one chat export and returns what the model said,
  which the page holds as a local edit for apply_edits.py to persist.
  /crm/import-chats does change files, but only by running
  import_whatsapp.py, merge_whatsapp.py and build_app.py — each with its
  own safeguards, including a backup of contacts.json before the merge.

One exception to "nothing leaves this machine", and it is opt-in per
request: /crm/summarise sends one redacted chat transcript to the Anthropic
API. It is the same code path as summarise_chat.py, including the redaction
pass. Nothing is sent unless this endpoint is called for a named contact.

CORS: the page is normally opened as a file://, whose Origin is the literal
string "null". That value and loopback origins (127.0.0.1, localhost, ::1 on
any port) are echoed back; any other origin gets no CORS headers and the
browser blocks the read. A remote site cannot present a loopback origin, so
this stays a guard against the case it was written for. Credentials are
never allowed.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from datetime import datetime, timezone

import summarise_chat
from mailroom import crm_lookup, redact

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
ROUTE = "/crm/lookup"
SUMMARISE_ROUTE = "/crm/summarise"
IMPORT_ROUTE = "/crm/import-chats"
LINK_ROUTE = "/crm/link-chat"
LINKS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "whatsapp_links.json")
ROOT = os.path.dirname(os.path.abspath(__file__))

# file:// documents send Origin: null. Loopback origins are allowed too:
# opening the page through a local static server is a normal thing to do,
# and the threat this list guards against is a *remote* site reaching the
# CRM — which cannot present a loopback origin. Without this the page
# fails with "nothing is listening" when the server is in fact running and
# the browser is quietly blocking the response, which is a bad hour spent.
ALLOWED_ORIGINS = {"null"}
LOOPBACK_ORIGIN_RE = re.compile(
    r"^http://(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?$")


def origin_allowed(origin):
    return origin in ALLOWED_ORIGINS or bool(
        origin and LOOPBACK_ORIGIN_RE.match(origin))

_QUERY_RE = re.compile(r"\?\S*")
_ADDR_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def _scrub(text):
    """Strip query strings and bare addresses out of anything logged."""
    return _ADDR_RE.sub("[address]", _QUERY_RE.sub("?[redacted]", text))


def review():
    """Per-chat state, for the page to show after an import.

    Deliberately says what happened to every chat, not only the failures.
    A matcher that guessed right is still a guess, and the case that
    started this — a chat quietly attaching to the wrong person, or to
    nobody — is invisible if the page only reports counts. No message
    content is included: title, filename, counts and the match.
    """
    try:
        with open(summarise_chat.WHATSAPP_FILE, encoding="utf-8") as handle:
            chats = json.load(handle)["chats"]
    except (OSError, ValueError, KeyError):
        return []

    labels = {}
    try:
        with open(summarise_chat.CONTACTS_FILE, encoding="utf-8") as handle:
            for contact in json.load(handle).get("contacts") or []:
                labels[contact["id"]] = (contact.get("display_name")
                                         or contact.get("company")
                                         or contact["id"])
    except (OSError, ValueError):
        pass

    out = []
    for chat in chats:
        ids = chat.get("contact_ids") or []
        out.append({
            "file": chat["file"],
            "title": chat["title"],
            "messages": chat["facts"]["messages_total"],
            "first": chat["facts"]["first"],
            "last": chat["facts"]["last"],
            "matched_how": chat.get("matched_how"),
            "contact_ids": ids,
            "contact_labels": [labels.get(i, i) for i in ids],
            "assigned_to": chat.get("assigned_to"),
            "settled": len(ids) == 1,
        })
    out.sort(key=lambda c: (c["settled"], -c["messages"]))
    return out


class Handler(BaseHTTPRequestHandler):
    server_version = "MailroomCRM/1"
    sys_version = ""

    def _send(self, status, payload, origin=None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if origin_allowed(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        origin = self.headers.get("Origin")
        self.send_response(204)
        if origin_allowed(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
            self.send_header("Access-Control-Max-Age", "600")
            self.send_header("Vary", "Origin")
        self.end_headers()

    def do_GET(self):
        origin = self.headers.get("Origin")
        parsed = urlparse(self.path)

        if parsed.path == IMPORT_ROUTE:
            self._import_chats(origin)
            return

        if parsed.path == LINK_ROUTE:
            self._link_chat(parse_qs(parsed.query), origin)
            return

        if parsed.path == SUMMARISE_ROUTE:
            self._summarise(parse_qs(parsed.query), origin)
            return

        if parsed.path != ROUTE:
            self._send(404, {"error": "not found"}, origin)
            return

        values = parse_qs(parsed.query).get("email") or []
        email = values[0].strip() if values else ""
        if not email or "@" not in email:
            self._send(400, {"error": "email parameter required"}, origin)
            return

        try:
            record = crm_lookup.lookup(email)
        except crm_lookup.CrmDataUnavailable as exc:
            self._send(503, {"error": str(exc)}, origin)
            return

        self._send(200, {"found": record is not None, "record": record}, origin)

    def _import_chats(self, origin):
        """Re-run the WhatsApp import, merge and page build.

        Unlike the other two routes this one changes files on disk — but
        it does so only by running the scripts built for it, each with its
        own safeguards: merge_whatsapp.py backs contacts.json up first and
        refuses a first-name-only match. Nothing is written by this file.

        Synchronous because the whole chain takes under a second for two
        dozen chats. If that stops being true it should become a job with
        a status endpoint rather than a longer timeout.
        """
        steps, ok = [], True
        for label, script in (("import", "import_whatsapp.py"),
                              ("merge", "merge_whatsapp.py"),
                              ("build", "build_app.py")):
            result = subprocess.run(
                [sys.executable, os.path.join(ROOT, script)],
                cwd=ROOT, capture_output=True, text=True, timeout=600)
            steps.append({"step": label,
                          "ok": result.returncode == 0,
                          "output": (result.stdout or "").strip()[-1500:],
                          "error": (result.stderr or "").strip()[-500:]})
            if result.returncode != 0:
                ok = False
                break
        self._send(200 if ok else 500,
                   {"ok": ok, "steps": steps, "review": review()}, origin)

    def _link_chat(self, query, origin):
        """Assign one chat export to one contact, by hand.

        Written to whatsapp_links.json, which import_whatsapp.py treats as
        outranking every heuristic. Only the assignment is stored here —
        attaching it to the contact is still merge_whatsapp.py's job, with
        its backup, so there is one write path into contacts.json and not
        two.
        """
        wanted_file = (query.get("file") or [""])[0].strip()
        contact_id = (query.get("contact") or [""])[0].strip()
        if not wanted_file or not contact_id:
            self._send(400, {"error": "file and contact parameters required"},
                       origin)
            return

        try:
            chats = summarise_chat.load(summarise_chat.WHATSAPP_FILE)["chats"]
        except SystemExit as exc:
            self._send(503, {"error": str(exc)}, origin)
            return
        if not any(c["file"] == wanted_file for c in chats):
            self._send(404, {"error": "no indexed chat with that filename"},
                       origin)
            return

        links = {}
        if os.path.exists(LINKS_FILE):
            try:
                with open(LINKS_FILE, encoding="utf-8") as handle:
                    links = json.load(handle) or {}
            except (OSError, ValueError):
                links = {}
        # An empty contact id would have been rejected above, so this is
        # always an assignment, never a silent clear. Unlinking is a
        # separate, explicit thing if it is ever wanted.
        links[wanted_file] = {
            "contact": contact_id,
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "by": "hand",
        }
        try:
            with open(LINKS_FILE, "w", encoding="utf-8") as handle:
                json.dump(links, handle, indent=2, ensure_ascii=False)
            os.chmod(LINKS_FILE, 0o600)
        except OSError as exc:
            self._send(500, {"error": f"cannot write the links file: {exc}"},
                       origin)
            return

        self._import_chats(origin)

    def _summarise(self, query, origin):
        """Summarise one chat. Sends a redacted transcript to the API.

        Deliberately not a POST despite having a side effect off-machine:
        the page is a file:// document and a GET keeps the CORS story
        simple. The endpoint is bound to loopback and writes nothing, so
        the usual reason to insist on POST — a drive-by request changing
        server state — does not apply. What it does spend is API credit,
        which is why the page asks before calling it.
        """
        values = query.get("contact") or []
        contact_id = values[0].strip() if values else ""
        if not contact_id:
            self._send(400, {"error": "contact parameter required"}, origin)
            return

        try:
            chats = summarise_chat.load(summarise_chat.WHATSAPP_FILE)["chats"]
        except SystemExit as exc:
            self._send(503, {"error": str(exc)}, origin)
            return

        chat = summarise_chat.chat_for(contact_id, chats)
        if not chat:
            self._send(404, {"error": "no indexed chat for that contact"},
                       origin)
            return

        # One code path with the CLI, including redaction, the JSON prefill
        # and the tolerant parse. Duplicating it here is how the two drift.
        try:
            profile = summarise_chat.summarise(chat)
        except summarise_chat.SummariseError as exc:
            message = str(exc)
            code = 424 if "ANTHROPIC_API_KEY" in message or \
                          "anthropic package" in message else 502
            self._send(code, {"error": message}, origin)
            return

        self._send(200, {"ok": True, "profile": profile}, origin)

    def log_request(self, code="-", size="-"):
        """Method, path and status. Never the query string.

        The base implementation logs self.requestline, which carries
        ?email=... verbatim — that would write real addresses into the
        terminal and into anything capturing this output. Path only.
        """
        sys.stderr.write(f"{self.address_string()} {self.command} "
                         f"{urlparse(self.path).path} {code}\n")

    def log_message(self, fmt, *args):
        """Error path (log_error). Scrubbed, because some base-class error
        messages embed the raw request line."""
        text = fmt % args if args else fmt
        sys.stderr.write(f"{self.address_string()} {_scrub(text)}\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = ap.parse_args()

    try:
        indexed = crm_lookup.indexed_count()
        unreachable = crm_lookup.unreachable_count()
    except crm_lookup.CrmDataUnavailable as exc:
        print(f"warning: {exc}\n  serving anyway; lookups will return 503")
        indexed = unreachable = "?"

    httpd = ThreadingHTTPServer((HOST, args.port), Handler)
    print(f"\n  CRM lookup on  http://{HOST}:{args.port}{ROUTE}?email=...")
    print(f"  summarise on   http://{HOST}:{args.port}{SUMMARISE_ROUTE}?contact=...")
    print(f"  import chats   http://{HOST}:{args.port}{IMPORT_ROUTE}")
    print(f"  {indexed} addresses indexed, {unreachable} contacts unreachable "
          f"by email")
    print(f"  bound to {HOST} only — contact data stays on this machine")
    print("  ctrl-c to stop\n")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n  stopped")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
