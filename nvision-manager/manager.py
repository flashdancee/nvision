#!/usr/bin/env python3
"""nvision Manager pilot. Local operator console and v1 archive receiver."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import secrets
import shutil
import sqlite3
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from media import render, validate_clip
from store import (Archive, CAMERA, MAX_TIME, MIB, SITE, Problem, check, existing,
                   site_for, usage, validate_heartbeat)

STATIC = Path(__file__).parent / "static"
ASSETS = {"/": ("index.html", "text/html; charset=utf-8"),
          "/app.css": ("app.css", "text/css"), "/app.js": ("app.js", "text/javascript")}


class Server(ThreadingHTTPServer):
    def __init__(self, archive, port):
        self.archive = archive
        self.key = archive.operator_key()
        self.renders = threading.BoundedSemaphore(2)
        self.uploads = threading.BoundedSemaphore(2)
        super().__init__(("127.0.0.1", port), Handler)


class Handler(BaseHTTPRequestHandler):
    timeout = 15
    server_version = "nvision"
    sys_version = ""

    def log_message(self, *args):
        pass  # Never record credentials, request targets or bodies.

    def headers_for(self, status, content_type, size, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; media-src blob:; img-src 'self' blob:; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'none'; object-src 'none'")
        self.send_header("Referrer-Policy", "no-referrer")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()

    def reply(self, status, data):
        body = json.dumps(data, allow_nan=False).encode()
        self.headers_for(status, "application/json", len(body))
        self.wfile.write(body)

    def header(self, key, status=400):
        values = self.headers.get_all(key, [])
        check(len(values) == 1, f"Expected one {key} header", status)
        return values[0]

    def bearer(self):
        match = re.fullmatch(r"Bearer ([a-zA-Z0-9_-]{43})", self.header("Authorization", 401), re.I)
        check(match, "Missing bearer token", 401)
        return match[1]

    def length(self, limit, kind):
        check(self.header("Content-Type", 415).split(";")[0].strip().lower() == kind,
              "Unsupported content type", 415)
        value = self.header("Content-Length", 411)
        check(re.fullmatch("[0-9]{1,16}", value) and int(value) > 0, "Invalid content length")
        check(int(value) <= limit, "Payload too large", 413)
        return int(value)

    def payload(self):
        size = self.length(256 * 1024, "application/json")
        body = self.rfile.read(size)
        check(len(body) == size, "Incomplete request")
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, RecursionError):
            raise Problem(400, "Invalid JSON") from None
        check(isinstance(data, dict))
        return data

    def dispatch(self):
        try:
            self.route()
        except Problem as err:
            self.reply(err.status, {"error": str(err)})
        except (TimeoutError, ConnectionError):
            return
        except (OSError, sqlite3.Error) as err:
            print("Storage error:", type(err).__name__, file=sys.stderr)
            self.reply(503, {"error": "Storage unavailable"})

    do_GET = do_POST = do_PUT = dispatch

    def route(self):
        host = self.header("Host")
        check(host in {f"{h}:{self.server.server_port}" for h in ("127.0.0.1", "localhost")}
              or (self.server.server_port == 80 and host in ("127.0.0.1", "localhost")),
              "Invalid local host", 403)
        check("Transfer-Encoding" not in self.headers and "Content-Encoding" not in self.headers)
        check(self.path.startswith("/"))
        url = urlsplit(self.path)
        path = url.path
        method = self.command
        db = self.server.archive
        if method == "GET" and path in ASSETS:
            name, mime = ASSETS[path]
            data = (STATIC / name).read_bytes()
            self.headers_for(200, mime, len(data))
            self.wfile.write(data)
            return
        if method == "GET" and path == "/health":
            return self.reply(200, {"ok": True})
        if path.startswith("/api/"):
            check(secrets.compare_digest(self.bearer(), self.server.key), "Invalid operator key", 401)
            return self.operator(method, path, url.query)
        check(not url.query)
        if method == "POST" and path == "/v1/claim":
            data = self.payload()
            check(set(data) == {"code"})
            return self.reply(200, db.claim(data["code"]))
        token = self.bearer()
        with db.connect() as conn:
            site_for(conn, token)
        if method == "POST" and path == "/v1/heartbeat":
            db.heartbeat(token, validate_heartbeat(self.payload()))
            return self.reply(200, {})
        if method == "PUT" and path.startswith("/v1/segments/"):
            match = re.fullmatch(rf"/v1/segments/({CAMERA})/([0-9]{{1,15}})/([a-f0-9]{{64}})", path)
            check(match and int(match[2]) <= MAX_TIME, "Invalid segment path")
            check(self.server.uploads.acquire(blocking=False), "Ingest busy", 503)
            try:
                status = self.upload(token, match[1], int(match[2]), match[3])
            finally:
                self.server.uploads.release()
            return self.reply(status, {})
        raise Problem(404, "Unknown endpoint")

    def upload(self, token, camera, start, sha):
        db = self.server.archive
        size = self.length(64 * MIB, "video/mp4")
        value = self.header("X-Duration-Ms")
        check(re.fullmatch("[0-9]{1,6}", value) and 1 <= int(value) <= 120000, "Invalid duration")
        duration = int(value)
        with tempfile.TemporaryFile(dir=db.root) as stream:
            remaining = size
            digest = hashlib.sha256()
            while remaining:
                part = self.rfile.read(min(remaining, MIB))
                check(part, "Incomplete upload")
                digest.update(part)
                stream.write(part)
                remaining -= len(part)
            check(digest.hexdigest() == sha, "Digest mismatch")
            with db.connect() as conn:
                site = site_for(conn, token)
                if existing(conn, site, camera, start, sha, duration):
                    return 200
                check(usage(conn) + size <= db.quota, "Archive quota reached", 507)
            validate_clip(stream, duration)
            return db.commit_clip(token, camera, start, sha, duration, size, stream)

    def operator(self, method, path, query):
        db = self.server.archive
        if path == "/api/sites":
            if method == "GET":
                return self.reply(200, dict(db.status(), quota_bytes=db.quota))
            if method == "POST":
                data = self.payload()
                check(set(data) == {"name"})
                return self.reply(201, db.issue(name=data["name"]))
        action = re.fullmatch(rf"/api/sites/({SITE})/(revoke|pair)", path)
        if action and method == "POST":
            if action[2] == "pair":
                return self.reply(200, db.issue(site=action[1]))
            db.revoke(action[1])
            return self.reply(200, {})
        match = re.fullmatch(rf"/api/sites/({SITE})/segments"
                             r"(?:/([1-9][0-9]{0,18})(?:/(preview[.]jpg|compat[.]mp4))?)?", path)
        if method == "GET" and match:
            if match[2]:
                check(int(match[2]) < 2**63)
                if match[3]:
                    return self.derived(match[1], int(match[2]), match[3] == "preview.jpg")
                return self.play(match[1], int(match[2]))
            values = parse_qs(query)
            camera = values.get("camera", [""])[0]
            before = values.get("before", [str(MAX_TIME + 1)])[0]
            check(re.fullmatch(CAMERA, camera) and re.fullmatch("[0-9]{1,15}", before),
                  "Supply a camera ID and optional before timestamp")
            return self.reply(200, db.segments(match[1], camera, int(before)))
        raise Problem(404, "Unknown endpoint")

    def derived(self, site, clip_id, preview):
        archive = self.server.archive
        check(self.server.renders.acquire(timeout=5), "Media renderer busy", 503)
        try:
            with tempfile.TemporaryFile(dir=archive.root) as src, tempfile.TemporaryFile(dir=archive.root) as dst:
                with archive.connect() as conn:
                    check(conn.execute("SELECT 1 FROM segments WHERE id=? AND site_id=?",
                                       (clip_id, site)).fetchone(), "Unknown clip", 404)
                    with conn.blobopen("segments", "media", clip_id, readonly=True) as clip:
                        shutil.copyfileobj(clip, src, MIB)
                size = render(src, dst, preview=preview)
                self.headers_for(200, "image/jpeg" if preview else "video/mp4", size)
                shutil.copyfileobj(dst, self.wfile, MIB)
        finally:
            self.server.renders.release()

    def play(self, site, clip_id):
        with self.server.archive.connect() as conn:
            row = conn.execute("SELECT bytes FROM segments WHERE site_id=? AND id=?",
                               (site, clip_id)).fetchone()
            check(row, "Unknown clip", 404)
            size = row[0]
            start, end = 0, size - 1
            extra = {"Accept-Ranges": "bytes"}
            if "Range" in self.headers:
                parts = re.fullmatch(r"bytes=([0-9]{0,18})-([0-9]{0,18})", self.header("Range"))
                if parts and parts[1]:
                    start = int(parts[1])
                    end = min(end, int(parts[2] or end))
                elif parts and parts[2]:
                    start = max(0, size - int(parts[2]))
                else:
                    start = size
                if start > end:
                    return self.headers_for(416, "video/mp4", 0, {"Content-Range": f"bytes */{size}"})
                extra["Content-Range"] = f"bytes {start}-{end}/{size}"
            left = end - start + 1
            self.headers_for(206 if "Range" in self.headers else 200, "video/mp4", left, extra)
            with conn.blobopen("segments", "media", clip_id, readonly=True) as blob:
                blob.seek(start)
                while left:
                    chunk = blob.read(min(left, MIB))
                    if not chunk:
                        return
                    self.wfile.write(chunk)
                    left -= len(chunk)


def main():
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.environ.pop("FFREPORT", None)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", required=True, type=Path)
    commands = parser.add_subparsers(required=True, dest="command")
    serve = commands.add_parser("serve")
    serve.add_argument("--port", type=int, default=8787)
    serve.add_argument("--quota-mib", type=int, default=1024)
    for cmd in ("create", "pair", "revoke", "status"):
        sub = commands.add_parser(cmd)
        if cmd != "status":
            sub.add_argument("name" if cmd == "create" else "site_id")
        if cmd in ("create", "pair"):
            sub.add_argument("--code-file", required=True, type=Path)
    args = parser.parse_args()
    try:
        db = Archive(args.data, getattr(args, "quota_mib", 1024))
        if args.command == "serve":
            check(0 <= args.port <= 65535 and args.quota_mib > 0, "Invalid port or quota")
            check(shutil.which("ffmpeg") and shutil.which("ffprobe"), "Install FFmpeg and ffprobe")
            with Server(db, args.port) as server:
                print(f"nvision Manager http://127.0.0.1:{server.server_port}/", flush=True)
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
            return
        if args.command == "status":
            result = db.status()
        elif args.command == "revoke":
            db.revoke(args.site_id)
            result = {"site_id": args.site_id, "state": "revoked"}
        elif args.command == "pair":
            result = db.issue(site=args.site_id, code_file=args.code_file)
        else:
            result = db.issue(name=args.name, code_file=args.code_file)
        print(json.dumps(result))
    except (Problem, sqlite3.Error, OSError) as err:
        parser.exit(1, f"{err}\n")


if __name__ == "__main__":
    main()
