"""Vercel serverless function: POST /api/go

Vercel does not run the long-lived server.py, so /go is provided here as a
per-request function. It reads the cookie pool read-only (Vercel's filesystem
is ephemeral/read-only): cookies come from the NETFLIX_COOKIES env var if set,
otherwise from main.txt bundled via vercel.json includeFiles. No DB writes,
no server-side delay (the page already waits 5s in the browser).
"""

import json
import os
import random
import sys
import time
from http.server import BaseHTTPRequestHandler

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import convert

MAX_ATTEMPTS = 4
PER_REQUEST_TIMEOUT = 10
DEADLINE_SECONDS = 45

_cookies = None


def _load_cookies():
    global _cookies
    if _cookies is not None:
        return _cookies
    raw = os.environ.get("NETFLIX_COOKIES", "")
    if not raw:
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.txt"
        )
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                raw = fh.read()
        except OSError:
            raw = ""
    _cookies = [
        line.strip()
        for line in raw.splitlines()
        if line.strip() and convert.cookie_value(line, "NetflixId")
    ]
    return _cookies


class handler(BaseHTTPRequestHandler):
    def _json(self, status, data):
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self._json(204, {})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length > 0:
            self.rfile.read(length)

        cookies = _load_cookies()
        if not cookies:
            self._json(200, {"ok": False, "code": "empty",
                             "error": "no access links available right now — please try again later"})
            return

        random.shuffle(cookies)
        started = time.time()
        for cookie in cookies[:MAX_ATTEMPTS]:
            if time.time() - started > DEADLINE_SECONDS:
                break
            try:
                token, expires = convert.fetch_netflix_token(
                    cookie, timeout=PER_REQUEST_TIMEOUT
                )
            except convert.TokenError:
                continue
            self._json(200, {"ok": True, **convert.netflix_links(token, expires)})
            return

        self._json(200, {"ok": False, "code": "empty",
                         "error": "no access links available right now — please try again later"})

    def do_GET(self):
        self._json(200, {"ok": True, "service": "netflix4all-go", "cookies": len(_load_cookies())})
