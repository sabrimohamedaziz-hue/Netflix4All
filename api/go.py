"""Vercel serverless function: POST /api/go (self-contained, stdlib only).

Vercel does not run the long-lived local server, so this file is the
per-request function. It deliberately imports nothing from the project
(only the stdlib), because sibling/root modules are not reliably bundled
into the function — that was causing FUNCTION_INVOCATION_FAILED.
Cookies are loaded from NETFLIX_COOKIES env var, else main.txt, else the
bundled fallback in _cookies.py. No DB writes, no server-side delay.
"""

import json
import os
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler

MAX_ATTEMPTS = 4
PER_REQUEST_TIMEOUT = 10
DEADLINE_SECONDS = 45

NF_API_URL = "https://ios.prod.ftl.netflix.com/iosui/user/15.48"
NF_PARAMS = {
    "appVersion": "15.48.1",
    "config": (
        '{"gamesInTrailersEnabled":"false","isTrailersEvidenceEnabled":"false",'
        '"cdsMyListSortEnabled":"true","kidsBillboardEnabled":"true",'
        '"addHorizontalBoxArtToVideoSummariesEnabled":"false",'
        '"autoDownloads":"false","autoPlayTrailers":"false",'
        '"blockbusterCardEnabled":"false","continueWatching":"false",'
        '"gamesEnabled":"true","heroEnabled":"true","lidEnabled":"true",'
        '"myListEnabled":"true","panelEnabled":"true","profilesEnabled":"true",'
        '"searchEnabled":"true","sharingEnabled":"true","signUpEnabled":"true",'
        '"upiEnabled":"true","useLocalStorage":"true","useWebCrypto":"true"}'
    ),
    "device_type": "NFAPPL-02-",
}


class TokenError(Exception):
    pass


def _cookie_value(cookie, name):
    match = re.search(r"(?:^|;\s*)" + re.escape(name) + r"=([^;]+)", cookie)
    return match.group(1).strip() if match else None


def _fetch_token(cookie, timeout):
    netflix_id = _cookie_value(cookie, "NetflixId")
    if not netflix_id:
        raise TokenError("missing NetflixId cookie")
    params = dict(NF_PARAMS)
    params.update({
        "esn": (
            "NFAPPL-02-IPHONE8%3D1-PXA-02026U9VV5O8AUKEAEO8PUJETCGDD4PQRI9DEB3MDLEMD0EACM4"
            "CS78LMD334MN3MQ3NMJ8SU9O9MVGS6BJCURM1PH1MUTGDPF4S4200"
        ),
        "idiom": "phone",
        "iosVersion": "15.8.5",
        "isTablet": "false",
        "languages": "en-US",
        "locale": "en-US",
        "movieid": "",
        "path": '["account","token","default"]',
        "pathFormat": "graph",
        "pixelDensity": "2.0",
        "rating": "",
        "responseFormat": "json",
        "showAll": "false",
        "supports3D": "true",
        "supportsHEVC": "true",
        "timezone": "Asia/Dhaka",
    })
    url = NF_API_URL + "?" + urllib.parse.urlencode(params)
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Linux; Android 6.0.1; Redmi 4A Build/MMB29M) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/59.0.3071.92 Mobile Safari/537.36"
        ),
        "Cookie": "NetflixId=" + netflix_id,
        "x-netflix.request.attempt": "1",
        "x-netflix.request.client.user.guid": "A4CS633D7VCBPE2GPK2HL4EKOE",
        "x-netflix.context.profile-guid": "A4CS633D7VCBPE2GPK2HL4EKOE",
        "Accept": "application/json",
    }
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as exc:
        raise TokenError(str(exc)) from exc
    token_data = (((data.get("value") or {}).get("account") or {}).get("token") or {}).get("default") or {}
    token = token_data.get("token")
    if not token:
        raise TokenError("cookie invalid or expired (no token returned)")
    return token, token_data.get("expires")


def _format_expiry(expires):
    if isinstance(expires, (int, float)):
        seconds = expires / 1000 if len(str(int(expires))) == 13 else expires
        return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    return "Unknown"


def _links(token, expires):
    encoded = urllib.parse.quote(token, safe="")
    return {
        "token": token,
        "login_url": "https://www.netflix.com/browse?nftoken=" + encoded,
        "tv_url": "https://www.netflix.com/tv2?nftoken=" + encoded,
        "expires": _format_expiry(expires),
    }


_cookies = None


def _load_cookies():
    global _cookies
    if _cookies is not None:
        return _cookies
    raw = os.environ.get("NETFLIX_COOKIES", "")
    if not raw:
        here = os.path.dirname(os.path.abspath(__file__))
        for path in (os.path.join(here, "..", "main.txt"), os.path.join(here, "main.txt"), "main.txt"):
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    raw = fh.read()
                break
            except OSError:
                continue
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if not lines:
        try:
            from _cookies import COOKIES

            lines = list(COOKIES)
        except Exception:
            lines = []
    _cookies = [line for line in lines if _cookie_value(line, "NetflixId")]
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

        cookies = list(_load_cookies())
        if not cookies:
            self._json(200, {"ok": False, "code": "empty",
                             "error": "no access links available right now — please try again later"})
            return

        random.shuffle(cookies)
        started = time.time()
        for cookie in cookies[:MAX_ATTEMPTS]:
            remaining = DEADLINE_SECONDS - (time.time() - started)
            if remaining <= 0:
                break
            try:
                token, expires = _fetch_token(cookie, timeout=min(PER_REQUEST_TIMEOUT, remaining))
            except TokenError:
                continue
            self._json(200, {"ok": True, **_links(token, expires)})
            return

        self._json(200, {"ok": False, "code": "empty",
                         "error": "no access links available right now — please try again later"})

    def do_GET(self):
        self._json(200, {"ok": True, "service": "netflix4all-go", "cookies": len(_load_cookies())})
