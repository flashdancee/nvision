"""Run with python3 -B -m unittest -v from nvision-connect/."""
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from capture import playlist
from manager import Manager, endpoint
from smoke import wait_for
from spool import Clip, MIB, Spool, inspect_media
from synthetic_rtsp import SyntheticRTSP

HERE = Path(__file__).resolve().parent
TOKEN = "synthetic-token"
MARKER = "synthetic-password"


class Receiver(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def receive(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        item = (self.path, self.headers, body)
        if self.path == "/v1/claim":
            self.server.claims.append(item)
            self.send_response(201)
            self.end_headers()
            self.wfile.write(json.dumps({"site_id": self.server.site,
                                         "token": self.server.token}).encode())
            return
        if self.path == "/v1/heartbeat":
            self.server.beats.append(item)
            self.send_response(204)
        else:
            self.server.uploads.append(item)
            if self.server.reject:
                self.send_response(401)
                self.end_headers()
                return
            if self.server.first is None:
                # Commit succeeded but the first acknowledgment never arrived.
                self.server.first = item
                self.close_connection = True
                return
            self.send_response(200 if self.path == self.server.first[0] else 201)
        self.end_headers()

    do_POST = do_PUT = receive


class Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "site"
        self.args = [sys.executable, "-B", str(HERE / "connect.py"), "--state", str(self.state)]

    def cli(self, *args, data="", success=True):
        proc = subprocess.run(self.args + list(args), input=data, capture_output=True,
                              text=True, timeout=10)
        output = proc.stdout + proc.stderr
        for secret in (MARKER, TOKEN, "rtsp://", "synthetic-claim"):
            self.assertNotIn(secret, output)
        self.assertEqual(proc.returncode == 0, success, output)
        return json.loads(proc.stdout) if success else None

    def serve(self, server):
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def pair(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
        server.uploads, server.beats, server.claims = [], [], []
        server.reject, server.first = False, None
        server.site, server.token = "local", TOKEN
        url = f"http://127.0.0.1:{self.serve(server)}"
        self.cli("pair", "--manager", url, data="synthetic-claim\n")
        self.cli("pair", "--manager", url, data="synthetic-claim\n", success=False)
        self.assertEqual(len(server.claims), 1)
        path, headers, body = server.claims[0]
        self.assertEqual(json.loads(body), {"code": "synthetic-claim"})
        self.assertNotIn("Authorization", headers)
        return server

    def launch(self):
        log = (self.root / "log").open("ab")
        proc = subprocess.Popen(self.args + ["run", "--heartbeat-seconds", "1"],
                                stdout=log, stderr=log)
        log.close()

        def cleanup():
            if proc.poll() is None:
                proc.kill()
                proc.wait()

        self.addCleanup(cleanup)
        return proc

    def test_rtsp_tcp_timing_retry_and_private_state(self):
        server = self.pair()
        camera = SyntheticRTSP()
        url = f"rtsp://viewer:{MARKER}@127.0.0.1:{self.serve(camera)}/stream?test=1"
        self.cli("add", "front", data=url)
        self.cli("add", "yard", "--demo")
        for path in self.state.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o700)
        proc = self.launch()
        wait_for(lambda: camera.tcp and server.beats)
        self.cli("run", success=False)
        self.cli("add", "another", "--demo", success=False)
        # Inspect only this connector and its direct children.
        children = set()
        for task in Path(f"/proc/{proc.pid}/task").glob("*/children"):
            children.update(task.read_text().split())
        self.assertGreaterEqual(len(children), 2)
        for pid in [proc.pid, *children]:
            path = Path(f"/proc/{pid}/cmdline")
            if path.exists():
                argv = path.read_bytes()
                for secret in (MARKER, TOKEN, "rtsp://"):
                    self.assertNotIn(secret.encode(), argv)

        def recovered():
            uploads = list(server.uploads)
            return (len({p for p, _, _ in uploads if "/front/" in p}) >= 2
                    and sum(p == uploads[0][0] for p, _, _ in uploads) >= 2
                    and any("/yard/" in p for p, _, _ in uploads)
                    and all(c["state"] == "recording" and not c["queued_clips"]
                            for c in self.cli("status")["cameras"]))

        wait_for(recovered, 22)
        self.assertTrue(self.cli("status")["running"])
        proc.terminate()
        self.assertEqual(proc.wait(timeout=15), 0)
        self.assertFalse(self.cli("status")["running"])
        log = (self.root / "log").read_bytes()
        for secret in (MARKER, TOKEN, "rtsp://"):
            self.assertNotIn(secret.encode(), log)
        for _, headers, body in server.beats:
            self.assertEqual(headers["Authorization"], "Bearer " + TOKEN)
            self.assertEqual(set(json.loads(body)), {"cameras"})
            self.assertEqual({c["id"] for c in json.loads(body)["cameras"]}, {"front", "yard"})
            self.assertNotIn(MARKER.encode(), body)
        starts = {}
        for path, headers, body in server.uploads:
            _, v, segments, camera_id, start, digest = path.split("/")
            self.assertEqual((v, segments), ("v1", "segments"))
            self.assertEqual(headers["Authorization"], "Bearer " + TOKEN)
            self.assertEqual(headers["Content-Type"], "video/mp4")
            self.assertEqual(int(headers["Content-Length"]), len(body))
            self.assertEqual(hashlib.sha256(body).hexdigest(), digest)
            self.assertNotIn(MARKER.encode(), body)
            media = self.root / "test.mp4"
            media.write_bytes(body)
            duration = int(headers["X-Duration-Ms"])
            self.assertEqual(inspect_media(media), duration)
            if camera_id == "front":
                starts[int(start)] = duration
                times = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries",
                    "packet=pts_time", "-of", "csv=p=0", str(media)]).splitlines()
                for i, value in enumerate(times):
                    self.assertAlmostEqual(float(value), i / 3, places=3)
        first, second = sorted(starts)[:2]
        self.assertEqual(first + starts[first], second)
        self.assertEqual([starts[first], starts[second]], [4000, 2000])

    def test_hevc_rtsp(self):
        server = self.pair()
        camera = SyntheticRTSP(hevc=True)
        url = f"rtsp://127.0.0.1:{self.serve(camera)}/hevc"
        self.cli("add", "gate", data=url)
        proc = self.launch()
        wait_for(lambda: len({path for path, _, _ in server.uploads}) >= 2, 24)
        proc.terminate()
        self.assertEqual(proc.wait(timeout=15), 0)
        for _, headers, body in server.uploads:
            path = self.root / "gate.mp4"
            path.write_bytes(body)
            self.assertEqual(inspect_media(path), int(headers["X-Duration-Ms"]))
            self.assertEqual(subprocess.check_output([
                "ffprobe", "-v", "error", "-show_entries", "stream=codec_name",
                "-of", "csv=p=0", str(path)]).strip(), b"hevc")

    def test_invalid_input_and_origins(self):
        for url in ["http://example.com", "http://127.0.0.1.example.com", "http://user@localhost",
                    "http://192.168.1.1", "https://example.org/?token=a", "file:///tmp/path"]:
            with self.assertRaises(ValueError):
                endpoint(url)
        self.assertEqual(endpoint("https://example.org"), ("https", "example.org", None))
        self.assertEqual(endpoint("http://[::1]:8787"), ("http", "::1", 8787))
        for url in ["file:///tmp/movie", "rtsp://host/\nfile x", "rtsp://host/'", "rtsp://host/\\"]:
            with self.assertRaises(ValueError):
                playlist(url)
        self.cli("add", "../front", "--demo", success=False)
        self.cli("add", "front", data=f"rtsp://{MARKER}@host/'", success=False)
        self.assertEqual(self.cli("status"), {"running": False, "site_id": None, "cameras": []})

    def test_rotation_cannot_move_queue_to_another_site(self):
        server = self.pair()
        url = f"http://127.0.0.1:{server.server_port}"
        identity = self.state / "identity.json"
        original = identity.read_bytes()
        server.site, server.token = "other", TOKEN + "-rotated"
        self.cli("pair", "--replace", "--manager", url, data="synthetic-claim", success=False)
        self.assertEqual(identity.read_bytes(), original)
        server.site = "local"
        self.cli("pair", "--replace", "--manager", url, data="synthetic-claim")
        self.assertEqual(json.loads(identity.read_bytes())["token"], server.token)

    def test_crash_and_restart_with_rejected_credentials(self):
        server = self.pair()
        server.reject = True
        self.cli("add", "front", "--demo")
        proc = self.launch()
        wait_for(lambda: server.uploads)
        media = self.state / "media"
        pending = set(media.glob("*.mp4"))
        self.assertTrue(pending)
        proc.kill()
        proc.wait()
        self.assertFalse(self.cli("status")["running"])
        self.assertTrue(pending <= set(media.glob("*.mp4")))
        server.reject = False
        proc = self.launch()
        wait_for(lambda: not any(p.exists() for p in pending))
        proc.terminate()
        self.assertEqual(proc.wait(timeout=15), 0)
        self.assertFalse(list(media.glob("*.part")))
        self.assertEqual(server.first[0], server.uploads[0][0])
        self.assertEqual(server.first[2], server.uploads[0][2])

    def test_decodable_freeze_is_rejected(self):
        path = self.root / "gap.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi",
                        "-i", "testsrc2=s=160x100:r=3:d=3", "-vf",
                        "setpts='PTS+if(gte(N,4),4/TB,0)'", "-fps_mode", "vfr",
                        "-c:v", "libx264", "-bf", "0", "-threads", "1", str(path)], check=True)
        with self.assertRaises(ValueError):
            inspect_media(path)

    def test_restart_overflow_and_inflight_pin(self):
        self.state.mkdir()
        media = self.state / "media"
        media.mkdir()
        sample = subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi",
            "-i", "testsrc2=s=160x100:r=3", "-t", "2", "-c:v", "libx264", "-threads", "1",
            "-bf", "0", "-movflags", "frag_keyframe+empty_moov", "-f", "mp4", "pipe:1"])
        limit = 2 * len(sample)

        def part(i):
            path = media / f"cam.test.{i}.part"
            path.write_bytes(sample)
            os.utime(path, (1700000000 + i * 2,) * 2)
            return path

        part(1)
        part(2)
        (media / "cam.test.3.part").write_bytes(b"incomplete")
        with self.assertLogs(level="WARNING"):
            spool = Spool(self.state, ["cam"], limit)
        oldest = spool.take(False)
        with self.assertLogs(level="WARNING"):
            spool.finish(part(4))
        self.assertTrue(oldest.path.exists())
        self.assertEqual(spool.bytes, limit)
        self.assertEqual(spool.snapshot()[0]["dropped_clips"], 2)
        spool.release(False)
        recovered = Spool(self.state, ["cam"], limit)
        self.assertEqual(recovered.take(False), oldest)
        recovered.release(True)
        self.assertFalse(oldest.path.exists())
        self.assertEqual(recovered.snapshot()[0]["queued_clips"], 1)
        self.assertEqual(recovered.snapshot()[0]["dropped_clips"], 2)

    def test_only_positive_ack_removes(self):
        self.state.mkdir()
        spool = Spool(self.state, ["cam"], MIB)
        path = spool.directory / ("cam.1234.1000." + "0" * 64 + ".mp4")
        path.write_bytes(b"sample")
        spool._insert(Clip.load(path))
        manager = Manager("http://localhost", TOKEN)
        for status in [0, 204, 302, 401, 403, 409, 422, 507, 201]:
            stop = threading.Event()

            def upload(clip):
                stop.set()
                return status

            spool.retry_at.clear()
            with mock.patch.object(manager, "upload", upload), mock.patch("logging.warning"):
                manager.deliver(spool, stop)
            self.assertEqual(path.exists(), status != 201)
