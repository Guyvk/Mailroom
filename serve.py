#!/usr/bin/env python3
"""Localhost-only CRM lookup endpoint for the HTML prototype.

    GET /crm/lookup?email=<address>

    200  {"found": true,  "record": {...}}
    200  {"found": false, "record": null}      no match
    400  bad or missing email parameter
    404  any other path
    503  contacts.json / crm_matches.json missing or unreadable

Scope, deliberately narrow:

- Binds 127.0.0.1 only. Never 0.0.0.0 — contact data must not leave this
  machine, and a bind to all interfaces would expose the CRM to the network.
- One route. No directory listing, no static files, no write methods.
- Read-only: it serves mailroom.crm_lookup, which opens the JSON stores for
  reading and nothing else. Nothing here writes to data/ or fetches mail.

CORS: the prototype is opened as a file://, whose Origin is the literal
string "null". That single value is echoed back; a real web origin gets no
CORS headers and the browser blocks the read. Credentials are never allowed.
"""

import argparse
import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from mailroom import crm_lookup

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
ROUTE = "/crm/lookup"

# file:// documents send Origin: null. Nothing else is granted access.
ALLOWED_ORIGINS = {"null"}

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
        if origin in ALLOWED_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        origin = self.headers.get("Origin")
        self.send_response(204)
        if origin in ALLOWED_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
            self.send_header("Access-Control-Max-Age", "600")
            self.send_header("Vary", "Origin")
        self.end_headers()

    def do_GET(self):
        origin = self.headers.get("Origin")
        parsed = urlparse(self.path)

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
    print(f"\n  CRM lookup on http://{HOST}:{args.port}{ROUTE}?email=...")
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
