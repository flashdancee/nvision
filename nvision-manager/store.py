"""Private, single-operator archive. Media and metadata share one transaction."""
import hashlib
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager

MIB = 1024 * 1024
CLAIM_MS = 600_000
OFFLINE_MS = 45_000
STALE_MS = 120_000
CAMERA = r"[a-z][a-z0-9_-]{0,62}"
SITE = r"[0-9a-f]{32}"
MAX_TIME = 253402300679999  # leave room for a 120-second clip in year 9999
SCHEMA = """
CREATE TABLE IF NOT EXISTS sites(
    site_id TEXT PRIMARY KEY, name TEXT NOT NULL,
    claim_hash TEXT UNIQUE, expires_ms INTEGER, token_hash TEXT UNIQUE,
    heartbeat_ms INTEGER
);
CREATE TABLE IF NOT EXISTS cameras(
    site_id TEXT REFERENCES sites, id TEXT, state TEXT,
    queued_clips INTEGER, queued_bytes INTEGER, dropped_clips INTEGER, last_capture_ms INTEGER,
    PRIMARY KEY(site_id,id)
);
CREATE TABLE IF NOT EXISTS pairings(
    site_id TEXT PRIMARY KEY REFERENCES sites,
    claimed_ms INTEGER NOT NULL, previous_clip_id INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS segments(
    id INTEGER PRIMARY KEY, site_id TEXT NOT NULL REFERENCES sites,
    camera TEXT NOT NULL, start_ms INTEGER NOT NULL, duration_ms INTEGER NOT NULL,
    sha256 TEXT NOT NULL, bytes INTEGER NOT NULL, media BLOB NOT NULL,
    UNIQUE(site_id,camera,start_ms)
);
CREATE INDEX IF NOT EXISTS coverage ON segments(site_id,camera,start_ms,duration_ms);
CREATE INDEX IF NOT EXISTS payload_sizes ON segments(bytes);
"""


class Problem(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


def check(condition, message="Invalid request", status=400):
    if not condition:
        raise Problem(status, message)


def now_ms():
    return time.time_ns() // 1_000_000


def digest(secret):
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def write_private(path, secret):
    # Never truncate another secret (or follow a dangling symlink).
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as out:
        out.write(secret + "\n")
        out.flush()
        os.fsync(out.fileno())


def validate_heartbeat(payload):
    check(set(payload) == {"cameras"} and isinstance(payload["cameras"], list))
    seen = set()
    for cam in payload["cameras"]:
        check(isinstance(cam, dict) and set(cam) == {
            "id", "state", "last_capture_ms", "queued_clips", "queued_bytes", "dropped_clips"})
        name = cam["id"]
        check(isinstance(name, str) and re.fullmatch(CAMERA, name) and name not in seen)
        seen.add(name)
        check(cam["state"] in ("starting", "recording", "offline", "paused", "error"))
        for key in ("queued_clips", "queued_bytes", "dropped_clips"):
            check(type(cam[key]) is int and 0 <= cam[key] < 2**63)
        last = cam["last_capture_ms"]
        check(last is None or (type(last) is int and 0 <= last <= MAX_TIME))
    return payload["cameras"]


def site_for(db, token):
    row = db.execute("SELECT site_id FROM sites WHERE token_hash=?", (digest(token),)).fetchone()
    check(row, "Invalid connector credential", 401)
    return row[0]


def existing(db, site, camera, start, sha, duration):
    row = db.execute("""SELECT sha256,duration_ms FROM segments
                       WHERE site_id=? AND camera=? AND start_ms=?""",
                     (site, camera, start)).fetchone()
    if row:
        check(tuple(row) == (sha, duration), "Capture time already occupied", 409)
        return True
    return False


def usage(db):
    return db.execute("SELECT COALESCE(SUM(bytes),0) FROM segments").fetchone()[0]


class Archive:
    def __init__(self, directory, quota_mib=1024):
        self.root = Path(directory)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = self.root.stat()
        check(not self.root.is_symlink() and info.st_uid == os.getuid() and not info.st_mode & 0o022,
              "Choose a dedicated directory you own without group or public write access")
        self.quota = quota_mib * MIB
        with self.connect(initialize=True) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    @contextmanager
    def connect(self, *, write=False, initialize=False):
        db = sqlite3.connect(self.root / "manager.sqlite", timeout=15, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            with db:
                if not initialize:
                    db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
        finally:
            db.close()

    def operator_key(self):
        path = self.root / "operator.key"
        try:
            write_private(path, secrets.token_urlsafe(32))
        except FileExistsError:
            pass
        check(not path.is_symlink() and path.is_file() and not path.stat().st_mode & 0o077,
              "operator.key must be a private file (mode 0600)")
        key = path.read_text().strip()
        check(re.fullmatch(r"[A-Za-z0-9_-]{43}", key), "Invalid operator.key")
        return key

    def issue(self, *, name=None, site=None, code_file=None):
        code = secrets.token_urlsafe(24)
        with self.connect(write=True) as db:
            if site is None:
                check(isinstance(name, str) and 0 < len(name.strip()) <= 80 and
                      name.strip().isprintable(), "Enter a site name of 1–80 printable characters")
                site = secrets.token_hex(16)
                db.execute("INSERT INTO sites(site_id,name) VALUES(?,?)", (site, name.strip()))
            else:
                self._disconnect(db, site)
            expires = now_ms() + CLAIM_MS
            db.execute("UPDATE sites SET claim_hash=?, expires_ms=? WHERE site_id=?",
                       (digest(code), expires, site))
            info = dict(db.execute("SELECT site_id,name FROM sites WHERE site_id=?", (site,)).fetchone())
            if code_file is not None:
                write_private(code_file, code)
            else:
                info.update(code=code, expires_ms=expires)
            return info

    @staticmethod
    def _disconnect(db, site):
        result = db.execute("""UPDATE sites SET claim_hash=NULL,expires_ms=NULL,
                            token_hash=NULL,heartbeat_ms=NULL WHERE site_id=?""", (site,))
        check(result.rowcount, "Unknown site", 404)
        db.execute("DELETE FROM cameras WHERE site_id=?", (site,))
        db.execute("DELETE FROM pairings WHERE site_id=?", (site,))

    def revoke(self, site):
        with self.connect(write=True) as db:
            self._disconnect(db, site)

    def claim(self, code):
        check(isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_-]{32}", code),
              "Invalid or expired code", 401)
        with self.connect(write=True) as db:
            row = db.execute("SELECT site_id FROM sites WHERE claim_hash=? AND expires_ms>?",
                             (digest(code), now_ms())).fetchone()
            check(row, "Invalid or expired code", 401)
            token = secrets.token_urlsafe(32)
            db.execute("""UPDATE sites SET claim_hash=NULL,expires_ms=NULL,token_hash=?
                          WHERE site_id=?""", (digest(token), row[0]))
            # Segment IDs only increase. Footage retained across a replacement
            # cannot establish recording health for the new connector.
            db.execute("""INSERT INTO pairings SELECT ?,?,COALESCE(MAX(id),0) FROM segments""",
                       (row[0], now_ms()))
            return {"site_id": row[0], "token": token}

    def heartbeat(self, token, cameras):
        with self.connect(write=True) as db:
            site = site_for(db, token)
            db.execute("UPDATE sites SET heartbeat_ms=? WHERE site_id=?", (now_ms(), site))
            db.execute("DELETE FROM cameras WHERE site_id=?", (site,))
            db.executemany("""INSERT INTO cameras VALUES(:site,:id,:state,:queued_clips,
                              :queued_bytes,:dropped_clips,:last_capture_ms)""",
                           (dict(cam, site=site) for cam in cameras))

    def commit_clip(self, token, camera, start, sha, duration, size, stream):
        # Recheck credentials, identity, collision and quota under the same write lock.
        with self.connect(write=True) as db:
            site = site_for(db, token)
            if existing(db, site, camera, start, sha, duration):
                return 200
            check(usage(db) + size <= self.quota, "Archive quota reached", 507)
            row = db.execute("""INSERT INTO segments(site_id,camera,start_ms,sha256,duration_ms,bytes,media)
                                VALUES(?,?,?,?,?,?,zeroblob(?))""",
                             (site, camera, start, sha, duration, size, size))
            stream.seek(0)
            with db.blobopen("segments", "media", row.lastrowid) as blob:
                while chunk := stream.read(MIB):
                    blob.write(chunk)
                check(blob.tell() == size, "Incomplete staging file", 500)
            return 201

    def status(self):
        with self.connect() as db:
            now = now_ms()
            sites = []
            for row in db.execute("""SELECT * FROM sites LEFT JOIN pairings USING(site_id)
                                     ORDER BY sites.rowid"""):
                site = row["site_id"]
                heartbeat = row["heartbeat_ms"]
                if row["token_hash"]:
                    state = "paired" if heartbeat is None else "online"
                    last_contact = heartbeat if heartbeat is not None else row["claimed_ms"]
                    if last_contact is not None and now - last_contact > OFFLINE_MS:
                        state = "offline"
                elif row["claim_hash"]:
                    state = "pending" if row["expires_ms"] > now else "expired"
                else:
                    state = "revoked"
                cameras = {c["id"]: dict(c) for c in db.execute(
                    """SELECT id,state,queued_clips,queued_bytes,dropped_clips,last_capture_ms
                       FROM cameras WHERE site_id=? ORDER BY rowid""", (site,))}
                for clip in db.execute("""SELECT camera,COUNT(*) AS clips,
                                         MAX(start_ms+duration_ms) AS last_clip_ms,
                                         MAX(CASE WHEN id>? THEN start_ms+duration_ms END) AS current_end
                                         FROM segments WHERE site_id=? GROUP BY camera""",
                                       (row["previous_clip_id"] or 0, site)):
                    cam = cameras.setdefault(clip["camera"], dict(
                        id=clip["camera"], state="archive", queued_clips=0, queued_bytes=0,
                        dropped_clips=0, last_capture_ms=None))
                    latest = db.execute("""SELECT id,start_ms FROM segments
                                           WHERE site_id=? AND camera=?
                                           ORDER BY start_ms DESC LIMIT 1""",
                                        (site, clip["camera"])).fetchone()
                    cam.update(latest_id=latest["id"], latest_start_ms=latest["start_ms"],
                               clips=clip["clips"], last_clip_ms=clip["last_clip_ms"],
                               current_end=clip["current_end"])
                for cam in cameras.values():
                    cam.setdefault("clips", 0)
                    cam.setdefault("last_clip_ms", None)
                    end = cam.pop("current_end", None)
                    cam["reported_state"] = cam["state"] if cam["state"] != "archive" else None
                    if state == "offline" and cam["reported_state"]:
                        cam["state"] = "offline"
                    elif cam["state"] == "recording":
                        if end is None:
                            cam["state"] = "waiting"
                        elif end > now + 5000:
                            cam["state"] = "clock"
                        elif now - end > STALE_MS:
                            cam["state"] = "stale"
                sites.append(dict(site_id=site, name=row["name"], state=state, heartbeat_ms=heartbeat,
                                  cameras=list(cameras.values())))
            return dict(sites=sites, used_bytes=usage(db), now_ms=now)

    def segments(self, site, camera, before):
        with self.connect() as db:
            check(db.execute("SELECT 1 FROM sites WHERE site_id=?", (site,)).fetchone(),
                  "Unknown site", 404)
            rows = db.execute("""SELECT id,camera,start_ms,duration_ms,sha256,bytes FROM segments
                                 WHERE site_id=? AND camera=? AND start_ms<?
                                 ORDER BY start_ms DESC LIMIT 101""", (site, camera, before)).fetchall()
            result = {"segments": [dict(row) for row in rows[:100]]}
            if len(rows) > 100:
                result["before"] = rows[99]["start_ms"]
            return result
