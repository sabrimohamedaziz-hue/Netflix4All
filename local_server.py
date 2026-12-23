"""Netflix4All simple generator — one-folder server.

Serves index.html (the simple generate page) and POST /go, which waits
--go-delay seconds, then picks a random working cookie from main.db
(auto-imported from ./lists on startup) and returns fresh login links.

Run:  python3 local_server.py --host 0.0.0.0 --port 8765
"""

import argparse
import json
import os
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import mainstore

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PUBLIC_IMAGES = frozenset({"favicon.png", "logo-256.png"})


class Handler(BaseHTTPRequestHandler):
    server_version = "Netflix4All/1.0"

    def _send(self, status, content_type, body):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data):
        self._send(200, "application/json; charset=utf-8", json.dumps(data).encode("utf-8"))

    def _serve_page(self):
        with open(os.path.join(BASE_DIR, "index.html"), "rb") as fh:
            self._send(200, "text/html; charset=utf-8", fh.read())

    def _serve_image(self, name):
        if name not in PUBLIC_IMAGES:
            self._send(404, "text/plain; charset=utf-8", b"Not found")
            return
        full = os.path.join(BASE_DIR, "image", name)
        if not os.path.isfile(full):
            self._send(404, "text/plain; charset=utf-8", b"Not found")
            return
        with open(full, "rb") as fh:
            body = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "public, max-age=3600")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path in ("/", "/index.html", "/simple", "/simple.html"):
            self._serve_page()
        elif path.startswith("/image/"):
            self._serve_image(os.path.basename(path))
        else:
            self._send(404, "text/plain; charset=utf-8", b"Not found")

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        if not (path.rstrip("/").endswith("/go") or path.rstrip("/").endswith("/api/go")):
            self._send(404, "text/plain; charset=utf-8", b"Not found")
            return
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length > 0:
            self.rfile.read(length)  # ignore any body
        try:
            delay = getattr(self.server, "go_delay", 5.0)
            if delay > 0:
                time.sleep(delay)
            data, _remaining = mainstore.random_link()
        except Exception as exc:
            self._json({"ok": False, "code": "error", "error": "server error: %s" % exc})
            return
        if data:
            self._json({"ok": True, **data})
        else:
            self._json({"ok": False, "code": "empty",
                        "error": "no access links available right now — please try again later"})

    def log_message(self, fmt, *args):
        print("%s - %s %s" % (self.address_string(), self.command, self.path), flush=True)


def main():
    parser = argparse.ArgumentParser(description="Netflix4All simple link generator")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--go-delay", type=float, default=5.0,
                        help="seconds to wait before issuing a link (default: 5)")
    args = parser.parse_args()

    imported = mainstore.import_folder()
    if imported["new"]:
        print("Auto-imported %d new list(s) from lists/: %d valid cookie(s) added (total %d)"
              % (imported["new"], imported["added"], imported["total"]), flush=True)
    print("Main pool ready: %d valid cookie(s) saved in main.db" % mainstore.count(), flush=True)

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.go_delay = max(0.0, args.go_delay)
    print("Generator page: http://%s:%d/ (%.1fs wait per link)" % (args.host, args.port, server.go_delay), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
