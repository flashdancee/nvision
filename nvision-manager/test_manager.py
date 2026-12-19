"""Loopback acceptance tests. Uses only synthetic video and disposable directories."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import http.client
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from manager import Archive, Server
from store import CLAIM_MS, OFFLINE_MS, STALE_MS, now_ms

ROOT = Path(__file__).resolve().parent
CONNECT = ROOT.parent / "nvision-connect"


def sample(file, codec="libx264"):
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=704x480:rate=3", "-t", "4", "-g", "6", "-c:v", codec,
                    "-threads", "2", "-b:v", "238k", "-movflags", "+faststart", str(file)],
                   check=True)
    return file.read_bytes()


def camera(name="front", state="recording"):
    return dict(id=name, state=state, last_capture_ms=now_ms(), queued_clips=3,
                queued_bytes=1400000, dropped_clips=1)


class ManagerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(dir=ROOT)
        cls.video = Path(cls.temp.name) / "demo.mp4"
        cls.body = sample(cls.video)
        cls.other = sample(cls.video.with_name("other.mp4"), "mpeg4")
        cls.addClassCleanup(cls.temp.cleanup)

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = Archive(self.root)
        self.server = Server(self.db, 0)
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(self.server.shutdown)
        self.operator = self.server.key
        self.port = self.server.server_port
        self.site, self.token = self.enroll("Lab")
        self.start = now_ms() - 4000

    def api(self, method, path, token=None, body=None, headers=None):
        h = dict(headers or {})
        if token:
            h["Authorization"] = "Bearer " + token
        if isinstance(body, dict):
            h["Content-Type"] = "application/json"
            body = json.dumps(body)
        client = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            client.request(method, path, body, h)
            response = client.getresponse()
            content = response.read()
            if response.headers.get_content_type() == "application/json":
                content = json.loads(content)
            return response.status, content
        finally:
            client.close()

    def enroll(self, name):
        code = self.db.issue(name=name)["code"]
        status, data = self.api("POST", "/v1/claim", body={"code": code})
        self.assertEqual(status, 200)
        return data["site_id"], data["token"]

    def push(self, token=None, *, camera="front", start=None, data=None, duration=4000,
             sha=None, **headers):
        body = self.body if data is None else data
        start = self.start if start is None else start
        sha = sha or hashlib.sha256(body).hexdigest()
        h = {"Content-Type": "video/mp4", "X-Duration-Ms": str(duration), **headers}
        return self.api("PUT", f"/v1/segments/{camera}/{start}/{sha}",
                        token or self.token, body, h)[0]

    def beat(self, *cameras):
        return self.api("POST", "/v1/heartbeat", self.token, {"cameras": cameras})[0]

    def get(self, suffix="", site=None, **headers):
        return self.api("GET", f"/api/sites/{site or self.site}/segments{suffix}",
                        self.operator, headers=headers)

    def cli(self, *args):
        return subprocess.run([sys.executable, str(ROOT / "manager.py"), "--data",
                               str(self.root), *args], capture_output=True, text=True)

    @unittest.skipUnless((CONNECT / "manager.py").exists(), "Sibling connector client unavailable")
    def test_real_connector_client(self):
        # Import from Connect in its own interpreter (both projects have a manager.py).
        info = self.db.issue(name="Connect")
        script = """
from manager import Manager
from spool import Clip, inspect_media
import sys, time, hashlib
from pathlib import Path
p = Path(sys.argv[2])
m = Manager(sys.argv[1])
site, m.token = m.claim(input())
clip = Clip(p, 'front', time.time_ns()//1000000 - 4000, inspect_media(p),
            hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_size)
assert m.upload(clip) == 201
assert m.upload(clip) == 200
assert m.request('/v1/heartbeat', {'cameras':[dict(id='front',state='recording',
    queued_bytes=0,queued_clips=0,dropped_clips=0,last_capture_ms=clip.start+clip.duration)]})[0] in (200,204)
"""
        subprocess.run([sys.executable, "-B", "-c", script, f"http://127.0.0.1:{self.port}",
                        str(self.video)], input=info["code"], cwd=CONNECT, text=True, check=True)
        site = info["site_id"]
        row = self.get("?camera=front", site)[1]["segments"][0]
        self.assertEqual(self.get(f"/{row['id']}", site), (200, self.body))
        self.assertEqual(self.db.status()["sites"][1]["cameras"][0]["state"], "recording")

    def test_cli(self):
        file = self.root / "pair.code"
        result = self.cli("create", "Roof", "--code-file", file)
        self.assertEqual(result.returncode, 0, result.stderr)
        new = json.loads(result.stdout)
        self.assertEqual(set(new), {"name", "site_id"})
        self.assertEqual(new["name"], "Roof")
        self.assertNotIn(file.read_text().strip(), result.stdout)
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.root / "operator.key").stat().st_mode & 0o777, 0o600)
        self.assertNotEqual(self.cli("create", "Should rollback", "--code-file", file).returncode, 0)
        self.assertEqual(len(json.loads(self.cli("status").stdout)["sites"]), 2)
        self.assertEqual(self.cli("revoke", new["site_id"]).returncode, 0)
        self.assertEqual(self.api("POST", "/v1/claim", body={"code": file.read_text().strip()})[0], 401)
        another = self.root / "new.code"
        self.assertEqual(self.cli("pair", new["site_id"], "--code-file", another).returncode, 0)
        self.assertEqual(self.db.claim(another.read_text().strip())["site_id"], new["site_id"])

    def test_one_use_and_expiry(self):
        def claim(code):
            return self.api("POST", "/v1/claim", body={"code": code})[0]
        code = self.db.issue(name="Race")["code"]
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(sorted(pool.map(claim, [code]*4)), [200, 401, 401, 401])
        info = self.db.issue(name="Expire")
        with patch("store.now_ms", return_value=now_ms() + CLAIM_MS):
            self.assertEqual(claim(info["code"]), 401)
            self.assertEqual(self.db.status()["sites"][-1]["state"], "expired")

    def test_auth_and_replacement(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.assertEqual(self.api("GET", "/health")[0], 200)
        self.assertEqual(self.api("GET", "/health", headers={"Host": "example.org"})[0], 403)
        self.assertEqual(self.api("GET", "/api/sites?key=" + self.operator)[0], 401)
        self.assertEqual(self.api("GET", "/api/sites", self.token)[0], 401)
        self.assertEqual(self.push(self.operator), 401)
        self.assertEqual(self.api("POST", "/api/sites", self.token, {"name":"Intruder"})[0], 401)
        self.assertEqual(self.push(), 201)
        self.assertEqual(self.api("GET", f"/api/sites/{self.site}/segments/1", self.token)[0], 401)
        url = f"/api/sites/{self.site}"
        info = self.api("POST", url + "/pair", self.operator)[1]
        self.assertEqual(self.beat(camera()), 401)
        self.assertEqual(self.push(), 401)
        self.token = self.db.claim(info["code"])["token"]
        with patch("store.now_ms", return_value=now_ms() + OFFLINE_MS + 1):
            self.assertEqual(self.db.status()["sites"][0]["state"], "offline")
        self.assertEqual(self.beat(camera()), 200)
        self.assertEqual(self.db.status()["sites"][0]["cameras"][0]["state"], "waiting")
        self.assertEqual(self.push(start=self.start+1), 201)
        self.assertEqual(self.db.status()["sites"][0]["cameras"][0]["state"], "recording")
        self.assertEqual(self.api("POST", url + "/revoke", self.operator)[0], 200)
        self.assertEqual(self.push(), 401)
        self.assertEqual(self.beat(camera()), 401)
        self.assertEqual(self.get("/1")[1], self.body)

    def test_site_and_camera_isolation(self):
        other, token = self.enroll("Lab")
        self.assertEqual(self.push(), 201)
        self.assertEqual(self.push(token), 201)
        self.assertEqual(self.push(camera="rear"), 201)
        for site, expected in [(self.site, 1), (other, 2)]:
            rows = self.get("?camera=front", site)[1]["segments"]
            self.assertEqual([row["id"] for row in rows], [expected])
            self.assertEqual(self.get(f"/{3-expected}", site)[0], 404)
        self.assertEqual(self.get("?camera=rear", other)[1]["segments"], [])
        self.assertEqual(self.beat(camera()), 200)
        self.assertEqual(self.db.status()["sites"][1]["cameras"][0]["queued_clips"], 0)
        self.assertEqual(self.get("/1", Range="bytes=44-200"), (206, self.body[44:201]))
        self.assertEqual(self.get("/1", Range="bytes=-50"), (206, self.body[-50:]))
        self.assertEqual(self.get("/1", Range="bytes=99999999-")[0], 416)

    def test_concurrent_retry_and_restart(self):
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(self.push, [None, None])), [200, 201])
        self.assertEqual(self.push(duration=3999), 409)
        self.assertEqual(self.push(data=self.other), 409)
        self.assertEqual(self.push(data=b"junk", sha=hashlib.sha256(self.body).hexdigest()), 400)
        db = Archive(self.root)
        self.assertEqual(db.operator_key(), self.operator)
        self.assertEqual(db.status()["used_bytes"], len(self.body))
        self.assertEqual(self.get("/1"), (200, self.body))
        self.assertEqual(self.push(start=100), 201)
        row = db.status()["sites"][0]["cameras"][0]
        self.assertEqual((row["clips"], row["last_clip_ms"]), (2, self.start + 4000))

    def test_concurrent_quota(self):
        self.db.quota = len(self.body)
        with ThreadPoolExecutor(2) as pool:
            result = list(pool.map(lambda i: self.push(start=i), [1, 2]))
        self.assertEqual(sorted(result), [201, 507])
        self.assertEqual(self.push(start=1+result.index(201)), 200)
        self.assertEqual(self.db.status()["used_bytes"], self.db.quota)

    def test_incomplete_put(self):
        client = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(client.close)
        sha = hashlib.sha256(self.body).hexdigest()
        client.request("PUT", f"/v1/segments/front/{self.start}/{sha}", self.body[:100],
                       {"Content-Length": str(len(self.body)), "Content-Type": "video/mp4",
                        "Authorization": "Bearer " + self.token, "X-Duration-Ms": "4000"})
        client.sock.shutdown(socket.SHUT_WR)
        self.assertEqual(client.getresponse().status, 400)
        self.assertEqual(self.db.status()["used_bytes"], 0)
        self.assertEqual(self.push(), 201)

    def test_process_loss_after_ack(self):
        site = self.db.issue(name="Recovery")
        self.token = self.db.claim(site["code"])["token"]
        args = [sys.executable, str(ROOT / "manager.py"), "--data", str(self.root),
                "serve", "--port", "0", "--quota-mib", "1"]
        for status in (201, 200):
            with subprocess.Popen(args, stdout=subprocess.PIPE, text=True) as proc:
                try:
                    self.port = int(proc.stdout.readline().rstrip("/\n").rsplit(":",1)[1])
                    self.assertEqual(self.push(), status)
                    self.assertEqual(self.get("/1", site["site_id"]), (200,self.body))
                finally:
                    proc.kill()
        self.assertEqual(self.db.status()["used_bytes"],len(self.body))

    def test_pagination(self):
        # Exercise the list query without generating a hundred additional videos.
        with self.db.connect(write=True) as db:
            db.executemany("""INSERT INTO segments
                               (site_id,camera,start_ms,duration_ms,sha256,bytes,media)
                               VALUES(?,'front',?,4000,'test',1,zeroblob(1))""",
                           ((self.site, i*4000) for i in range(101)))
        first = self.get("?camera=front")[1]
        self.assertEqual(len(first["segments"]), 100)
        last = self.get("?camera=front&before=" + str(first["before"]))[1]
        self.assertEqual([row["start_ms"] for row in last["segments"]], [0])
        self.assertNotIn("before",last)

    def test_revoke_during_validation(self):
        with patch("manager.validate_clip", side_effect=lambda *_: self.db.revoke(self.site)):
            self.assertEqual(self.push(), 401)
        self.assertEqual(self.db.status()["used_bytes"], 0)

    def test_hevc_and_scoped_browser_media(self):
        other, _ = self.enroll("Other")
        path = self.root / "hevc.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(self.video), "-c:v", "libx265",
                        "-x265-params", "pools=none:log-level=error", str(path)], check=True)
        body = path.read_bytes()
        self.assertEqual(self.push(data=body), 201)
        self.assertEqual(self.push(data=body), 200)
        self.assertEqual(self.push(start=self.start-4000), 201)
        cam = self.db.status()["sites"][0]["cameras"][0]
        self.assertEqual((cam["latest_id"], cam["latest_start_ms"]), (1, self.start))
        for variant in ("preview.jpg", "compat.mp4"):
            suffix = "/1/" + variant
            self.assertEqual(self.get(suffix, other)[0], 404)
            self.assertEqual(self.api("GET", f"/api/sites/{self.site}/segments" + suffix, self.token)[0], 401)
            status, content = self.get(suffix)
            self.assertEqual(status, 200)
            result = self.root / variant
            result.write_bytes(content)
            codec = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries",
                                             "stream=codec_name", "-of", "csv=p=0", str(result)])
            self.assertEqual(codec.strip(), b"mjpeg" if variant.endswith("jpg") else b"h264")
        self.assertEqual(self.get("/1"), (200, body))
        self.assertEqual(self.db.status()["used_bytes"], len(body) + len(self.body))

    def test_invalid_media_and_headers(self):
        for content in (b"garbage", self.other, self.body[:len(self.body)//2]):
            self.assertEqual(self.push(data=content), 422)
        self.assertEqual(self.push(sha="f"*64), 400)
        self.assertEqual(self.push(duration=0), 400)
        self.assertEqual(self.push(duration=120001), 400)
        self.assertEqual(self.push(duration=5000), 422)
        self.assertEqual(self.push(camera="../front"), 400)
        self.assertEqual(self.push(**{"Content-Type": "text/plain"}), 415)
        self.assertEqual(self.push(**{"Content-Length": str(64*1024*1024+1)}), 413)
        self.assertEqual(self.db.status()["used_bytes"], 0)

    def test_health_transitions(self):
        def status():
            return self.api("GET", "/api/sites", self.operator)[1]["sites"][0]
        self.assertEqual(self.beat(camera(), camera()), 400)
        self.assertEqual(self.beat(dict(camera(), queued_bytes=True)), 400)
        self.assertEqual(self.beat(dict(camera(), dropped_clips=-1)), 400)
        self.assertEqual(self.beat(dict(camera(), last_capture_ms=None)), 200)
        self.assertEqual(status()["cameras"][0]["state"], "waiting")
        self.assertEqual(self.push(), 201)
        row = status()["cameras"][0]
        self.assertEqual((row["state"], row["queued_clips"], row["dropped_clips"]),
                         ("recording", 3, 1))
        with patch("store.now_ms", return_value=now_ms() + OFFLINE_MS + 1):
            self.assertEqual(status()["state"], "offline")
            self.assertEqual(status()["cameras"][0]["state"], "offline")
        with patch("store.now_ms", return_value=now_ms() + STALE_MS + 1):
            self.assertEqual(self.beat(camera()), 200)
            self.assertEqual(status()["cameras"][0]["state"], "stale")
        self.assertEqual(self.beat(camera(state="paused")), 200)
        self.assertEqual(status()["cameras"][0]["state"], "paused")
        self.assertEqual(self.beat(), 200)
        self.assertEqual(status()["cameras"][0]["state"], "archive")


if __name__ == "__main__":
    unittest.main()
