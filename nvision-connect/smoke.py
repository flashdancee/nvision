"""Opt-in outage exercise with the sibling Manager, using temporary local state."""
import argparse
import hashlib
import json
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, closing

from spool import Clip, inspect_media

HERE = Path(__file__).resolve().parent


def wait_for(check, seconds=15):
    deadline = time.monotonic() + seconds
    while not check():
        if time.monotonic() >= deadline:
            raise RuntimeError("Timed out waiting for " + check.__name__)
        time.sleep(.25)


def stop(proc):
    proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise


def trial(root, outage):
    state = root / "state"
    archive = root / "archive"
    manager = [sys.executable, "-B", str(HERE.parent / "nvision-manager" / "manager.py"),
               "--data", str(archive)]
    agent = [sys.executable, "-B", str(HERE / "connect.py"), "--state", str(state)]

    def serve(port):
        process = subprocess.Popen(manager + ["serve", "--port", port], stdout=subprocess.PIPE)
        cleanup.callback(stop, process)
        url = process.stdout.readline().decode().strip().split()[-1].rstrip("/")
        return process, url

    def start():
        process = subprocess.Popen(agent + ["run", "--heartbeat-seconds", "1"])
        cleanup.callback(stop, process)
        return process

    def health():
        return json.loads(subprocess.check_output(agent + ["status"]))["cameras"]

    def index():
        with closing(sqlite3.connect(archive / "manager.sqlite")) as db:
            rows = db.execute("SELECT camera,start_ms,duration_ms,sha256 FROM segments")
            return set(rows)

    def queued():
        return {(c.camera, c.start, c.duration, c.digest)
                for c in map(Clip.load, (state / "media").glob("*.mp4"))}

    with ExitStack() as cleanup:
        code = root / "claim"
        subprocess.check_output(manager + ["create", "Synthetic site", "--code-file", str(code)])
        server, url = serve("0")
        with code.open("rb") as handle:
            subprocess.check_output(agent + ["pair", "--manager", url], stdin=handle)
        for camera in ("front", "yard"):
            subprocess.check_output(agent + ["add", camera, "--demo"])
        connector = start()
        wait_for(lambda: len(index()) >= 2)
        stop(server)
        before = index()
        print(f"Manager stopped after {len(before)} clips", flush=True)
        offline = time.monotonic()
        time.sleep(outage / 2)
        stop(connector)
        assert connector.returncode == 0
        first = queued()
        assert first and all(row["queued_clips"] for row in health())
        print(f"Restarting offline with {len(first)} clips", flush=True)
        connector = start()
        time.sleep(max(0, outage - (time.monotonic() - offline)))
        pending = queued()
        assert first < pending
        print(f"Restoring Manager with {len(pending)} clips queued", flush=True)
        server, _ = serve(url.rsplit(":", 1)[1])
        wait_for(lambda: pending <= index() and all(not row["queued_clips"] for row in health()), 65)
        remote = json.loads(subprocess.check_output(manager + ["status"]))["sites"][0]
        assert remote["state"] == "online" and len(remote["cameras"]) == 2
        stop(connector)
        assert connector.returncode == 0
        assert not any(row["dropped_clips"] for row in health())
        assert before | pending <= index()
        with closing(sqlite3.connect(archive / "manager.sqlite")) as db:
            rows = db.execute("SELECT camera,start_ms,duration_ms,sha256,media FROM segments")
            unique = set()
            for camera, start_ms, duration, digest, data in rows:
                assert (camera, start_ms) not in unique
                unique.add((camera, start_ms))
                assert hashlib.sha256(data).hexdigest() == digest
                sample = root / "verify.mp4"
                sample.write_bytes(data)
                assert inspect_media(sample) == duration
        print(f"Verified {len(unique)} unique archived clips, including all {len(pending)} queued. "
              f"{len(queued())} final shutdown clips remain local.", flush=True)


if __name__ == "__main__":
    def terminate(*_):
        raise SystemExit(143)

    signal.signal(signal.SIGTERM, terminate)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--outage", type=int, default=12)
    args = parser.parse_args()
    if args.outage < 10:
        parser.error("Use at least 10 seconds")
    with tempfile.TemporaryDirectory(dir=HERE) as temp:
        trial(Path(temp), args.outage)
