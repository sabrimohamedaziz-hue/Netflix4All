#Code by Yayan XD.
#Open source code

import json
import re
import urllib.parse
from datetime import datetime, timezone

import requests

TIMEOUT = 25

BROWSER_UA = (
    "Mozilla/5.0 (Linux; Android 6.0.1; Redmi 4A Build/MMB29M) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/59.0.3071.92 Mobile Safari/537.36"
)

# Netflix's iOS Argo client exposes account.token.default (the auto-login NFToken)
# when given a valid NetflixId session cookie.
NF_API_URL = "https://ios.prod.ftl.netflix.com/iosui/user/15.48"
NF_PARAMS = {
    "appVersion": "15.48.1",
    "config": (
        '{"gamesInTrailersEnabled":"false","isTrailersEvidenceEnabled":"false",'
        '"cdsMyListSortEnabled":"true","kidsBillboardEnabled":"true",'
        '"addHorizontalBoxArtToVideoSummariesEnabled":"false",'
        '"skOverlayTestEnabled":"false","homeFeedTestTVMovieListsEnabled":"false",'
        '"baselineOnIpadEnabled":"true","trailersVideoIdLoggingFixEnabled":"true",'
        '"postPlayPreviewsEnabled":"false","bypassContextualAssetsEnabled":"false",'
        '"roarEnabled":"false","useSeason1AltLabelEnabled":"false",'
        '"disableCDSSearchPaginationSectionKinds":["searchVideoCarousel"],'
        '"cdsSearchHorizontalPaginationEnabled":"true","searchPreQueryGamesEnabled":"true",'
        '"kidsMyListEnabled":"true","billboardEnabled":"true",'
        '"useCDSGalleryEnabled":"true","contentWarningEnabled":"true",'
        '"videosInPopularGamesEnabled":"true","avifFormatEnabled":"false","sharksEnabled":"true"}'
    ),
    "device_type": "NFAPPL-02-",
    "esn": (
        "NFAPPL-02-IPHONE8%3D1-PXA-02026U9VV5O8AUKEAEO8PUJETCGDD4PQRI9DEB3MDLEMD0EACM4"
        "CS78LMD334MN3MQ3NMJ8SU9O9MVGS6BJCURM1PH1MUTGDPF4S4200"
    ),
    "idiom": "phone",
    "iosVersion": "15.8.5",
    "isTablet": "false",
    "languages": "en-US",
    "locale": "en-US",
    "maxDeviceWidth": "375",
    "model": "saget",
    "modelType": "IPHONE8-1",
    "odpAware": "true",
    "path": '["account","token","default"]',
    "pathFormat": "graph",
    "pixelDensity": "2.0",
    "progressive": "false",
    "responseFormat": "json",
}
NF_ESN = (
    "NFAPPL-02-IPHONE8=1-PXA-02026U9VV5O8AUKEAEO8PUJETCGDD4PQRI9DEB3MDLEMD0EACM4"
    "CS78LMD334MN3MQ3NMJ8SU9O9MVGS6BJCURM1PH1MUTGDPF4S4200"
)
NF_HEADERS = {
    "User-Agent": "Argo/15.48.1 (iPhone; iOS 15.8.5; Scale/2.00)",
    "x-netflix.request.attempt": "1",
    "x-netflix.request.client.user.guid": "A4CS633D7VCBPE2GPK2HL4EKOE",
    "x-netflix.context.profile-guid": "A4CS633D7VCBPE2GPK2HL4EKOE",
    "x-netflix.request.routing": '{"path":"/nq/mobile/nqios/~15.48.0/user","control_tag":"iosui_argo"}',
    "x-netflix.context.app-version": "15.48.1",
    "x-netflix.argo.translated": "true",
    "x-netflix.context.form-factor": "phone",
    "x-netflix.context.sdk-version": "2012.4",
    "x-netflix.client.appversion": "15.48.1",
    "x-netflix.context.max-device-width": "375",
    "x-netflix.context.ab-tests": "",
    "x-netflix.tracing.cl.useractionid": "4DC655F2-9C3C-4343-8229-CA1B003C3053",
    "x-netflix.client.type": "argo",
    "x-netflix.client.ftl.esn": NF_ESN,
    "x-netflix.context.locales": "en-US",
    "x-netflix.context.top-level-uuid": "90AFE39F-ADF1-4D8A-B33E-528730990FE3",
    "x-netflix.client.iosversion": "15.8.5",
    "accept-language": "en-US;q=1",
    "x-netflix.argo.abtests": "",
    "x-netflix.context.os-version": "15.8.5",
    "x-netflix.request.client.context": '{"appState":"foreground"}',
    "x-netflix.context.ui-flavor": "argo",
    "x-netflix.argo.nfnsm": "9",
    "x-netflix.context.pixel-density": "2.0",
    "x-netflix.request.toplevel.uuid": "90AFE39F-ADF1-4D8A-B33E-528730990FE3",
    "x-netflix.request.client.timezoneid": "Asia/Dhaka",
}


def cookie_value(cookie, name):
    match = re.search(rf"(?:^|;\s*){re.escape(name)}=([^;]+)", cookie)
    return match.group(1).strip() if match else None


def format_expiry(expires):
    if isinstance(expires, (int, float)):
        seconds = expires / 1000 if len(str(int(expires))) == 13 else expires
        return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    return "Unknown"


class TokenError(Exception):
    """Raised when a token cannot be obtained from the supplied cookie."""


def fetch_netflix_token(cookie, timeout=TIMEOUT):
    netflix_id = cookie_value(cookie, "NetflixId")
    if not netflix_id:
        raise TokenError("missing NetflixId cookie")

    headers = dict(NF_HEADERS)
    headers["Cookie"] = "NetflixId=" + netflix_id
    try:
        response = requests.get(NF_API_URL, params=NF_PARAMS, headers=headers, timeout=timeout)
        response.raise_for_status()
        data = response.json()
    except (requests.RequestException, json.JSONDecodeError) as exc:
        raise TokenError("request failed: %s" % exc) from exc

    token_data = (((data.get("value") or {}).get("account") or {}).get("token") or {}).get("default") or {}
    token = token_data.get("token")
    if not token:
        raise TokenError("cookie invalid or expired (no token returned)")
    return token, token_data.get("expires")


def netflix_links(token, expires=None):
    # Use /browse (not /): the root URL redirects with a double-encoded token,
    # which Netflix rejects and sends to the login page.
    encoded = urllib.parse.quote(token, safe="")
    return {
        "token": token,
        "login_url": "https://www.netflix.com/browse?nftoken=" + encoded,
        "tv_url": "https://www.netflix.com/tv2?nftoken=" + encoded,
        "expires": format_expiry(expires),
    }


def netflix_token(cookie):
    try:
        token, expires = fetch_netflix_token(cookie)
    except TokenError as exc:
        print("! %s" % exc)
        return

    links = netflix_links(token, expires)
    print("\n✓ your token: %s" % links["token"])
    print("✓ login link: %s" % links["login_url"])
    print("✓ tv link   : %s" % links["tv_url"])
    print("✓ expires   : %s\n" % links["expires"])


def facebook_token(cookie):
    head = {
        "Host": "business.facebook.com",
        "cache-control": "max-age=0",
        "upgrade-insecure-requests": "1",
        "user-agent": BROWSER_UA,
        "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,image/apng,*/*;q=0.8",
        "content-type": "text/html; charset=utf-8",
        "accept-encoding": "gzip, deflate",
        "accept-language": "id-ID,id;q=0.9,en-US;q=0.8,en;q=0.7",
        "cookie": cookie,
    }
    try:
        asww = requests.get("https://business.facebook.com/creatorstudio/home", headers=head, timeout=TIMEOUT)
        reqq = re.search(r'{"accessToken":"(EAA\w+)', asww.text)
        if not reqq:
            print("! cookie invalid or expired")
            return
        print("\n✓ your token: %s\n\n" % reqq.group(1))
    except requests.RequestException as exc:
        print("! request failed: %s" % exc)


def cek():
    print("\nPaste your cookies here!\n")
    try:
        cookie = input("? your cookie : ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return

    if not cookie:
        print("! don't be empty")
        return

    if cookie_value(cookie, "NetflixId"):
        netflix_token(cookie)
    elif cookie_value(cookie, "c_user") or cookie_value(cookie, "xs"):
        facebook_token(cookie)
    else:
        print("! unsupported cookie: expected a Netflix (NetflixId) or Facebook (c_user/xs) cookie")


if __name__ == "__main__":
    cek()
