#!/usr/bin/env python3
"""nvision Connect • outbound site recorder for the private v1 archive."""
import argparse
import fcntl
import getpass
import json
import logging
import os
from pathlib import Path
import re
import resource
import shutil
import signal
import sys
import threading
import time

from capture import SCENES, capture, playlist
from manager import Manager
from spool import MIB, Spool, read_json, write_json


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True, help="dedicated private directory")
    subs = parser.add_subparsers(dest="action", required=True)
    pair = subs.add_parser("pair", help="read a one-time claim code from stdin")
    pair.add_argument("--manager", default="http://127.0.0.1:8787")
    pair.add_argument("--replace", action="store_true", help="rotate credentials for the same site")
    add = subs.add_parser("add", help="read an RTSP URL from stdin")
    add.add_argument("camera")
    synthetic = add.add_mutually_exclusive_group()
    synthetic.add_argument("--scene", choices=SCENES, help="encode a synthetic campus still")
    synthetic.add_argument("--demo", action="store_true", help="generate a local H.264 test pattern")
    run = subs.add_parser("run", help="capture, spool and upload until SIGINT or SIGTERM")
    run.add_argument("--segment-seconds", default=3, type=int, choices=range(1, 61), metavar="1..60")
    run.add_argument("--spool-mib", default=512, type=int)
    run.add_argument("--heartbeat-seconds", default=5, type=int)
    subs.add_parser("status", help="print a JSON snapshot")
    args = parser.parse_args()
    if args.action == "run" and (args.spool_mib < 1 or not 1 <= args.heartbeat_seconds <= 3600):
        parser.error("Use a positive spool size and a heartbeat interval of 1..3600 seconds")
    return args


def secret(description):
    if sys.stdin.isatty():
        value = getpass.getpass(description + " (hidden): ")
    else:
        value = sys.stdin.readline(8194).rstrip("\r\n")
    if not value or len(value) > 8192:
        raise SystemExit("Missing or oversized input")
    return value


def pair(args, identity):
    if identity and not args.replace:
        raise SystemExit("Already paired. Use --replace with a fresh code for this site.")
    try:
        manager = Manager(args.manager)
    except ValueError:
        raise SystemExit("Invalid Manager origin. Use HTTPS or loopback HTTP.") from None
    site, token = manager.claim(secret("Claim code"))
    if identity and identity["site_id"] != site:
        raise SystemExit("Different site claimed. Credentials discarded. Revoke that claim and use fresh state.")
    write_json(args.state / "identity.json", dict(manager=args.manager, site_id=site, token=token))
    print(json.dumps({"site_id": site}))


def add(args, cameras):
    if not re.fullmatch("[a-z][a-z0-9_-]{0,62}", args.camera):
        raise SystemExit("Invalid camera ID")
    if args.camera in cameras:
        raise SystemExit("Camera already configured")
    source = None
    if args.scene:
        source = {"scene": args.scene}
    elif not args.demo:
        source = secret("RTSP URL")
        try:
            playlist(source)
        except ValueError:
            raise SystemExit("Expected an RTSP URL with percent-encoded special characters") from None
    cameras[args.camera] = source
    write_json(args.state / "cameras.json", cameras)
    print(json.dumps({"id": args.camera}))


def status(root, identity, cameras, running):
    health = read_json(root / "health.json", {})
    rows = []
    for name in cameras:
        row = health.get(name, dict(id=name, state="starting", last_capture_ms=None,
                                    queued_bytes=0, queued_clips=0, dropped_clips=0))
        if not running:
            row["state"] = "paused"
        rows.append(row)
    print(json.dumps({"site_id": identity.get("site_id"), "running": running, "cameras": rows}))


def run(args, identity, cameras):
    if not identity or not cameras:
        raise SystemExit("Pair and add at least one camera before running")
    if not all(shutil.which(name) for name in ("ffmpeg", "ffprobe")):
        raise SystemExit("Install ffmpeg and ffprobe")
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    manager = Manager(identity["manager"], identity["token"])
    spool = Spool(args.state, cameras, args.spool_mib * MIB, stop)
    workers = []
    failed = threading.Event()

    def supervise(target, params):
        try:
            target(*params)
        except Exception:
            # Exception text may contain a request, header or URL.
            logging.error("%s worker failed. Check state storage and dependencies.", target.__name__)
            failed.set()
            stop.set()

    def launch(target, *params):
        thread = threading.Thread(target=supervise, args=(target, params), daemon=True)
        workers.append(thread)
        thread.start()

    for camera, source in cameras.items():
        launch(capture, camera, source, args.segment_seconds, spool, stop)
    launch(manager.deliver, spool, stop)
    launch(manager.heartbeat, spool, stop, args.heartbeat_seconds)
    while not stop.is_set():
        time.sleep(0.1)
    # A blocked DNS lookup or unfinished PUT must not hold the site open.
    deadline = time.monotonic() + 11
    for worker in workers:
        worker.join(max(0, deadline - time.monotonic()))
    if any(worker.is_alive() for worker in workers):
        logging.warning("Shutdown deadline reached. Pending files recover on restart.")
    return int(failed.is_set())


def lock(handle, mode=fcntl.LOCK_EX):
    try:
        fcntl.flock(handle, mode | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def main():
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.environ.pop("FFREPORT", None)
    logging.basicConfig(format="%(levelname)s %(message)s")
    args = arguments()
    root = args.state
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise SystemExit("Use a dedicated state directory owned by this user with mode 0700")
    with (root / "agent.lock").open("a") as agent:
        if args.action == "status":
            running = not lock(agent, fcntl.LOCK_SH)
            return status(root, read_json(root / "identity.json", {}),
                          read_json(root / "cameras.json", {}), running)
        with (root / "config.lock").open("a") as config:
            if not lock(config):
                raise SystemExit("State is busy. Stop the connector before configuring it.")
            identity = read_json(root / "identity.json", {})
            cameras = read_json(root / "cameras.json", {})
            if args.action == "pair":
                return pair(args, identity)
            if args.action == "add":
                return add(args, cameras)
            fcntl.flock(agent, fcntl.LOCK_EX)
            return run(args, identity, cameras)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (EOFError, OSError, ValueError, KeyError, TypeError):
        sys.exit("Check private state, available disk space and input format")
