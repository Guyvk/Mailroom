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
        self._send(200 if ok else 500, {"ok": ok, "steps": steps}, origin)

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

        try:
            clean, tally, trimmed, total = summarise_chat.build_payload(chat)
        except SystemExit as exc:
            self._send(503, {"error": str(exc)}, origin)
            return

        key = summarise_chat.api_key()
        if not key:
            self._send(424, {"error": "no ANTHROPIC_API_KEY in .env"}, origin)
            return
        try:
            import anthropic
        except ImportError:
            self._send(424, {"error": "anthropic package not installed — "
                                      "./venv/bin/pip install anthropic"},
                       origin)
            return

        try:
            client = anthropic.Anthropic(api_key=key)
            response = client.messages.create(
                model=summarise_chat.DEFAULT_MODEL,
                max_tokens=1200,
                messages=[{"role": "user",
                           "content": summarise_chat.PROMPT + clean}])
            reply = "".join(p.text for p in response.content
                            if getattr(p, "type", "") == "text").strip()
        except Exception as exc:                       # network, auth, quota
            self._send(502, {"error": f"{type(exc).__name__}: {exc}"}, origin)
            return

        if reply.startswith("```"):
            reply = reply.split("```")[1]
            if reply.startswith("json"):
                reply = reply[4:]
        try:
            profile = json.loads(reply)
        except ValueError:
            self._send(502, {"error": "model did not return JSON"}, origin)
            return

        profile["_meta"] = {
            "source": "whatsapp",
            "chat": chat["title"],
            "messages_read": total,
            "trimmed": trimmed,
            "redacted": redact.summarise([tally]),
            "model": summarise_chat.DEFAULT_MODEL,
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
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
