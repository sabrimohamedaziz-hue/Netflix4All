"""Small SQLite database behind the main pool of VALID cookies used by GO.

Tracks uploaded lists, the valid cookies saved into main, and GO link usage.
main.txt is kept synced as an easy-to-read export of the main pool.
"""

import hashlib
import os
import random
import sqlite3
import threading
from datetime import datetime, timezone

import convert
import cookiecheck

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "main.db")
STORE_PATH = os.path.join(BASE_DIR, "main.txt")
LISTS_DIR = os.path.join(BASE_DIR, "lists")
_lock = threading.Lock()


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with _lock:
        with _connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS lists (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    filename TEXT NOT NULL,
                    checked INTEGER NOT NULL DEFAULT 0,
                    valid INTEGER NOT NULL DEFAULT 0,
                    added INTEGER NOT NULL DEFAULT 0,
                    duplicates INTEGER NOT NULL DEFAULT 0,
                    invalid INTEGER NOT NULL DEFAULT 0,
                    hash TEXT,
                    uploaded_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS cookies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    netflix_id TEXT NOT NULL UNIQUE,
                    auth TEXT NOT NULL,
                    list_id INTEGER,
                    filename TEXT,
                    saved_at TEXT NOT NULL,
                    uses INTEGER NOT NULL DEFAULT 0,
                    last_used_at TEXT,
                    last_expires TEXT
                );
                CREATE TABLE IF NOT EXISTS go_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    cookie_id INTEGER,
                    filename TEXT,
                    created_at TEXT NOT NULL,
                    expires TEXT,
                    ok INTEGER NOT NULL
                );
            """)
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(lists)").fetchall()}
            if "hash" not in cols:
                conn.execute("ALTER TABLE lists ADD COLUMN hash TEXT")
            # Import existing main.txt into the DB on first run.
            total = conn.execute("SELECT COUNT(*) FROM cookies").fetchone()[0]
            if total == 0 and os.path.exists(STORE_PATH):
                with open(STORE_PATH, encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line or line.startswith("#") or not cookiecheck._has_netflix_id(line):
                            continue
                        nfid = convert.cookie_value(line, "NetflixId")
                        if nfid:
                            conn.execute(
                                "INSERT OR IGNORE INTO cookies (netflix_id, auth, filename, saved_at) "
                                "VALUES (?, ?, ?, ?)", (nfid, line, "imported", _now())
                            )
                conn.commit()
        _sync_file()


def _sync_file():
    """Export the main cookie pool to main.txt."""
    with _connect() as conn:
        rows = conn.execute("SELECT auth FROM cookies ORDER BY id").fetchall()
    tmp = STORE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(row["auth"] + "\n")
    os.replace(tmp, STORE_PATH)


def count():
    with _lock:
        with _connect() as conn:
            return conn.execute("SELECT COUNT(*) FROM cookies").fetchone()[0]


def stats():
    with _lock:
        with _connect() as conn:
            lists = conn.execute("SELECT COUNT(*) FROM lists").fetchone()[0]
            cookies = conn.execute("SELECT COUNT(*) FROM cookies").fetchone()[0]
            generated = conn.execute("SELECT COUNT(*) FROM go_log WHERE ok = 1").fetchone()[0]
            recent_lists = [dict(r) for r in conn.execute(
                "SELECT filename, checked, valid, added, duplicates, invalid, uploaded_at "
                "FROM lists ORDER BY id DESC LIMIT 10"
            ).fetchall()]
            recent_cookies = [dict(r) for r in conn.execute(
                "SELECT filename, saved_at, uses, last_used_at, last_expires "
                "FROM cookies ORDER BY id DESC LIMIT 10"
            ).fetchall()]
    return {
        "lists": lists,
        "cookies": cookies,
        "generated": generated,
        "recent_lists": recent_lists,
        "recent_cookies": recent_cookies,
    }


def record_upload(filename, checked, valid, added, duplicates, invalid, digest=None):
    """Save an uploaded list's report in the database; return its list id."""
    with _lock:
        with _connect() as conn:
            cur = conn.execute(
                "INSERT INTO lists (filename, checked, valid, added, duplicates, invalid, hash, uploaded_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (filename or "pasted", checked, valid, added, duplicates, invalid, digest, _now()),
            )
            conn.commit()
            return cur.lastrowid


def update_upload(list_id, added, duplicates):
    with _lock:
        with _connect() as conn:
            conn.execute("UPDATE lists SET added = ?, duplicates = ? WHERE id = ?",
                         (added, duplicates, list_id))
            conn.commit()


def add_valid(headers):
    """Save valid cookie headers into the DB (and main.txt), skipping duplicates.

    headers: list of auth strings, (auth, filename), or (auth, filename, list_id).
    Returns (added, duplicates, total).
    """
    items = []
    for item in headers:
        if isinstance(item, tuple):
            auth = item[0]
            filename = item[1] if len(item) > 1 and item[1] else "pasted"
            list_id = item[2] if len(item) > 2 else None
        else:
            auth, filename, list_id = item, "pasted", None
        items.append((auth, filename, list_id))

    with _lock:
        with _connect() as conn:
            added = dup = 0
            for auth, filename, list_id in items:
                nfid = convert.cookie_value(auth, "NetflixId")
                if not nfid:
                    continue
                if list_id is None:
                    row = conn.execute(
                        "SELECT id FROM lists WHERE filename = ? ORDER BY id DESC LIMIT 1", (filename,)
                    ).fetchone()
                    list_id = row["id"] if row else None
                row = conn.execute("SELECT id FROM cookies WHERE netflix_id = ?", (nfid,)).fetchone()
                if row:
                    dup += 1
                    continue
                conn.execute(
                    "INSERT INTO cookies (netflix_id, auth, list_id, filename, saved_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (nfid, auth, list_id, filename, _now()),
                )
                added += 1
            conn.commit()
            total = conn.execute("SELECT COUNT(*) FROM cookies").fetchone()[0]
        if added:
            _sync_file()
        return added, dup, total


def _remove(cookie_id):
    with _lock:
        with _connect() as conn:
            conn.execute("DELETE FROM cookies WHERE id = ?", (cookie_id,))
            conn.commit()
        _sync_file()


def random_link(max_attempts=8):
    """Pick a random saved cookie and generate a fresh working link now.

    Expired/failing cookies are deleted from the DB; attempts are logged.
    Returns (links_dict_or_None, remaining_count).
    """
    with _lock:
        with _connect() as conn:
            rows = conn.execute("SELECT id, auth, filename FROM cookies").fetchall()
    rows = [dict(r) for r in rows]

    attempts = 0
    while rows and attempts < max_attempts:
        attempts += 1
        choice = random.choice(rows)
        try:
            token, expires = convert.fetch_netflix_token(choice["auth"])
        except convert.TokenError:
            _remove(choice["id"])
            with _lock:
                with _connect() as conn:
                    conn.execute(
                        "INSERT INTO go_log (cookie_id, filename, created_at, ok) VALUES (?, ?, ?, 0)",
                        (choice["id"], choice["filename"], _now()),
                    )
                    conn.commit()
            rows = [r for r in rows if r["id"] != choice["id"]]
            continue

        links = convert.netflix_links(token, expires)
        with _lock:
            with _connect() as conn:
                conn.execute(
                    "UPDATE cookies SET uses = uses + 1, last_used_at = ?, last_expires = ? WHERE id = ?",
                    (_now(), links["expires"], choice["id"]),
                )
                conn.execute(
                    "INSERT INTO go_log (cookie_id, filename, created_at, expires, ok) VALUES (?, ?, ?, ?, 1)",
                    (choice["id"], choice["filename"], _now(), links["expires"]),
                )
                conn.commit()
        return links, count()

    return None, count()


def save_reports(reports, digests=None):
    """Persist check reports: log each list and save every VALID cookie to main."""
    digests = digests or {}
    checked = valid_found = added_total = dup_total = 0
    for report in reports:
        filename = report.get("file", "pasted")
        sessions = report.get("results", [])
        valid_headers = [(s.get("auth") or s.get("header", ""), filename)
                         for s in sessions if s.get("valid")]
        checked += len(sessions)
        valid_found += len(valid_headers)

        list_id = record_upload(filename, len(sessions), len(valid_headers),
                                0, 0, len(sessions) - len(valid_headers), digests.get(filename))
        added, dup, _ = add_valid([(auth, filename, list_id) for auth, _ in valid_headers])
        update_upload(list_id, added, dup)
        added_total += added
        dup_total += dup
    return {
        "checked": checked,
        "valid_found": valid_found,
        "added": added_total,
        "duplicates": dup_total,
        "invalid": checked - valid_found,
        "total": count(),
    }


def import_folder(folder=None, max_workers=8):
    """Auto-import cookie lists from a folder once (skips already-imported file hashes).

    Called on server startup so rehosting works without re-uploading.
    """
    folder = folder or LISTS_DIR
    if not os.path.isdir(folder):
        return {"scanned": 0, "new": 0, "checked": 0, "valid_found": 0, "added": 0, "total": count()}

    items, digests = [], {}
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if not os.path.isfile(path) or not name.lower().endswith((".txt", ".json")):
            continue
        with open(path, "rb") as fh:
            raw = fh.read()
        digest = hashlib.sha256(raw).hexdigest()
        items.append((name, raw.decode("utf-8", errors="replace")))
        digests[name] = digest

    with _connect() as conn:
        seen = {r[0] for r in conn.execute(
            "SELECT hash FROM lists WHERE hash IS NOT NULL"
        ).fetchall()}
    todo = [(name, text) for name, text in items if digests[name] not in seen]
    if not todo:
        return {"scanned": len(items), "new": 0, "checked": 0, "valid_found": 0,
                "added": 0, "total": count()}

    reports = cookiecheck.check_files_data(todo, max_workers=max_workers)
    result = save_reports(reports, digests)
    return {"scanned": len(items), "new": len(todo), **result}


def clear():
    with _lock:
        with _connect() as conn:
            conn.execute("DELETE FROM cookies")
            conn.execute("DELETE FROM go_log")
            conn.execute("DELETE FROM lists")
            conn.commit()
        _sync_file()
    return 0


init_db()
