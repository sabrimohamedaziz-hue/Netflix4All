"""Parse cookie files (Netscape / JSON / raw header) and check Netflix validity."""

import json
import os
import re
from concurrent.futures import ThreadPoolExecutor

import convert


NETSCAPE_MARKER = re.compile(r"^#\s*Netscape HTTP Cookie File", re.I)
NETSCAPE_ROW = re.compile(
    r"^(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\d+)\s+([A-Za-z0-9_.-]+)\s+(.+?)\s*$"
)
COOKIE_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")


def _netscape_pair(line):
    """Return (name, value) if line is a Netscape cookie row, else None."""
    if "\t" in line:
        parts = line.split("\t", 6)
        if len(parts) >= 7 and parts[4].strip().isdigit() and COOKIE_NAME.match(parts[5].strip()):
            return parts[5].strip(), parts[6].strip()
    m = NETSCAPE_ROW.match(line)
    if m:
        return m.group(6), m.group(7)
    return None


def _find_netscape_start(lines):
    starts = []
    for i, line in enumerate(lines):
        if NETSCAPE_MARKER.match(line.strip()):
            starts.append(i + 1)
            break
    for i, line in enumerate(lines):
        if _netscape_pair(line.strip()):
            starts.append(i)
            break
    return min(starts) if starts else None


def parse_pairs(text):
    """Return (pairs, format_name) where pairs is a list of (name, value)."""
    text = text.strip()
    if not text:
        return [], "empty"

    stripped = text.lstrip()
    if stripped[0] in "[{":
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            pass
        else:
            pairs = _pairs_from_json(data)
            if pairs:
                return pairs, "json"

    lines = text.splitlines()
    start = _find_netscape_start(lines)
    if start is not None:
        pairs = []
        for line in lines[start:]:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            pair = _netscape_pair(line)
            if pair:
                pairs.append(pair)
            elif pairs:
                break  # end of the cookie block (trailing promo / other text)
        if pairs:
            return pairs, "netscape"

    pairs = []
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        for chunk in line.split(";"):
            if "=" in chunk:
                name, value = chunk.split("=", 1)
                name = name.strip()
                if name:
                    pairs.append((name, value.strip()))

    if not pairs:
        return [], "unrecognized"
    return pairs, "cookie"


def _pairs_from_json(data):
    if isinstance(data, dict) and isinstance(data.get("cookies"), list):
        data = data["cookies"]
    if isinstance(data, list):
        return [(str(c["name"]), str(c.get("value", "")))
                for c in data if isinstance(c, dict) and c.get("name") is not None]
    if isinstance(data, dict):
        if "name" in data and "value" in data:
            return [(str(data["name"]), str(data["value"]))]
        return [(str(k), str(v)) for k, v in data.items()]
    return []


def cookie_header(pairs):
    return "; ".join("%s=%s" % (k, v) for k, v in pairs)


def sessions(pairs):
    """Group cookies into one usable Cookie header per distinct NetflixId."""
    ids = []
    for name, value in pairs:
        if name == "NetflixId" and value and value not in ids:
            ids.append(value)
    if not ids:
        return [cookie_header(pairs)] if pairs else []

    result = []
    for nfid in ids:
        session_pairs = [(name, nfid if name == "NetflixId" else value)
                         for name, value in pairs
                         if not (name == "NetflixId" and value != nfid)]
        result.append(cookie_header(session_pairs))
    return result


def check_header(header):
    """Validate one Cookie header against Netflix; return a result dict."""
    try:
        token, expires = convert.fetch_netflix_token(header)
    except convert.TokenError as exc:
        return {"valid": False, "error": str(exc)}
    return {"valid": True, **convert.netflix_links(token, expires)}


def check_text(text, max_workers=8):
    """Convert pasted/uploaded cookie data and validate every session found."""
    pairs, fmt = parse_pairs(text)
    headers = sessions(pairs)
    results = [None] * len(headers)

    def _one(i, header):
        entry = {"header": header, "auth": _auth_only(header)}
        entry.update(check_header(header))
        return i, entry

    workers = min(max_workers, len(headers)) or 1
    if len(headers) <= 1:
        for i, header in enumerate(headers):
            _, entry = _one(i, header)
            results[i] = entry
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(_one, i, h) for i, h in enumerate(headers)]
            for fut in futures:
                i, entry = fut.result()
                results[i] = entry

    return {
        "format": fmt,
        "cookie_count": len(pairs),
        "session_count": len(results),
        "header": cookie_header(pairs),
        "results": results,
    }


def check_file(path, max_workers=8):
    """Read a cookie file and validate every session found."""
    with open(path, encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    report = check_text(text, max_workers=max_workers)
    report["file"] = os.path.basename(path)
    report["path"] = path
    return report


def check_files(paths, max_workers=8):
    """Read and check multiple cookie files at the same time."""
    if not paths:
        return []
    paths = list(paths)
    results = [None] * len(paths)

    def _one(i, path):
        try:
            return i, check_file(path, max_workers=max_workers)
        except OSError as exc:
            return i, {
                "file": os.path.basename(path),
                "path": path,
                "format": "error",
                "cookie_count": 0,
                "session_count": 0,
                "header": "",
                "results": [],
                "error": str(exc),
            }

    workers = min(max_workers, len(paths)) or 1
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_one, i, p) for i, p in enumerate(paths)]
        for fut in futures:
            i, report = fut.result()
            results[i] = report
    return results


def check_files_data(items, max_workers=8):
    """Check multiple in-memory cookie payloads at the same time.

    items: list of (name, text) or just text strings.
    """
    if not items:
        return []
    normalized = []
    for i, item in enumerate(items):
        if isinstance(item, tuple) and len(item) == 2:
            name, text = item
        else:
            name, text = "input-%d" % (i + 1), item
        normalized.append((name or ("input-%d" % (i + 1)), text or ""))

    results = [None] * len(normalized)

    def _one(i, name, text):
        try:
            report = check_text(text, max_workers=max_workers)
            report["file"] = name
            return i, report
        except Exception as exc:
            return i, {
                "file": name,
                "format": "error",
                "cookie_count": 0,
                "session_count": 0,
                "header": "",
                "results": [],
                "error": str(exc),
            }

    workers = min(max_workers, len(normalized)) or 1
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_one, i, name, text) for i, (name, text) in enumerate(normalized)]
        for fut in futures:
            i, report = fut.result()
            results[i] = report
    return results


def _auth_only(header):
    keep = ("NetflixId", "SecureNetflixId", "nfvdid")
    parts = [p.strip() for p in header.split(";")]
    return "; ".join(p for p in parts if p.split("=", 1)[0] in keep)


def _has_netflix_id(header):
    return bool(re.search(r"(?:^|;\s*)NetflixId=[^;]+", header))
