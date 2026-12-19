"""Durable queue. A finalized filename is the entire immutable upload manifest."""
import hashlib
import json
import logging
import os
import statistics
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

MIB = 1024 * 1024
MAX_MEDIA = 64 * MIB


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_json(path, data):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w") as handle:
        json.dump(data, handle)
        handle.flush()
        os.fsync(handle.fileno())
    tmp.replace(path)
    sync_dir(path.parent)


def read_json(path, default=None):
    if not path.exists():
        return default
    return json.loads(path.read_text())


@dataclass(frozen=True)
class Clip:
    path: Path
    camera: str
    start: int
    duration: int
    digest: str
    size: int

    @classmethod
    def load(cls, path):
        camera, start, duration, digest, _ = path.name.split(".")
        return cls(path, camera, int(start), int(duration), digest, path.stat().st_size)


def inspect_media(path):
    result = subprocess.run([
        "ffprobe", "-v", "error", "-threads", "1", "-protocol_whitelist", "file", "-f", "mov",
        "-show_frames", "-show_entries",
        "stream=codec_name:format=duration:frame=key_frame,best_effort_timestamp_time",
        "-of", "json", str(path),
    ], capture_output=True, check=True, timeout=6)
    data = json.loads(result.stdout)
    duration = float(data["format"]["duration"])
    frames = data["frames"]
    if (result.stderr or len(data["streams"]) != 1 or data["streams"][0]["codec_name"] not in ("h264", "hevc")
            or not 0 < duration <= 120 or not frames[0]["key_frame"]):
        raise ValueError
    times = [float(frame["best_effort_timestamp_time"]) for frame in frames]
    steps = [b - a for a, b in zip(times, times[1:])]
    # A valid container can still span a camera stall. Reject long freezes.
    tolerance = min(2.0, max(1.0, 3 * statistics.median(steps or [0])))
    if (abs(times[0]) > 0.1 or (steps and min(steps) <= 0)
            or max([*steps, duration - times[-1]]) > tolerance):
        raise ValueError
    return max(1, round(duration * 1000))


class Spool:
    def __init__(self, root, cameras, limit, stop=None):
        self.directory = root / "media"
        self.directory.mkdir(mode=0o700, exist_ok=True)
        self.status_path = root / "health.json"
        self.limit = limit
        self.lock = threading.RLock()
        self.active = None
        self.queue = {}
        self.retry_at = {}
        self.bytes = 0
        old = read_json(self.status_path, {})
        self.health = {
            cam: dict(id=cam, state="starting", queued_bytes=0, queued_clips=0,
                      dropped_clips=old.get(cam, {}).get("dropped_clips", 0),
                      last_capture_ms=old.get(cam, {}).get("last_capture_ms"))
            for cam in cameras
        }
        for clip in sorted(map(Clip.load, self.directory.glob("*.mp4")), key=lambda c: c.start):
            self._insert(clip)
        self._save()
        for path in sorted(self.directory.glob("*.part"), key=lambda p: p.stat().st_mtime_ns):
            if stop is not None and stop.is_set():
                break
            self.finish(path)

    def _save(self):
        write_json(self.status_path, self.health)

    def snapshot(self):
        with self.lock:
            return [dict(info) for info in self.health.values()]

    def state(self, camera, status):
        with self.lock:
            if self.health[camera]["state"] != status:
                self.health[camera]["state"] = status
                self._save()

    def _drop(self, camera, reason):
        self.health[camera]["dropped_clips"] += 1
        logging.warning("%s lost a clip (%s)", camera, reason)

    def _remove(self, clip):
        clip.path.unlink()
        sync_dir(self.directory)
        del self.queue[clip.path]
        self.retry_at.pop(clip.path, None)
        self.bytes -= clip.size
        info = self.health[clip.camera]
        info["queued_clips"] -= 1
        info["queued_bytes"] -= clip.size

    def _insert(self, clip):
        info = self.health[clip.camera]
        info["last_capture_ms"] = max(info["last_capture_ms"] or 0, clip.start + clip.duration)
        self.queue[clip.path] = clip
        self.bytes += clip.size
        info["queued_clips"] += 1
        info["queued_bytes"] += clip.size
        while self.bytes > self.limit:
            oldest = next(c for c in self.queue.values() if c != self.active)
            self._remove(oldest)
            self._drop(oldest.camera, "spool full")

    def finish(self, path, expected_start=None):
        """Recover closed MP4s after a crash, or commit a newly closed segment."""
        camera = path.name.split(".")[0]
        stat = path.stat()
        try:
            if not 0 < stat.st_size <= min(self.limit, MAX_MEDIA):
                raise ValueError
            duration = inspect_media(path)
        except (KeyError, IndexError, ValueError, subprocess.SubprocessError):
            with self.lock:
                path.unlink()
                self._drop(camera, "invalid, oversized or unsupported media")
                self.health[camera]["state"] = "error"
                self._save()
            return None
        # Anchor each session to local UTC. Remove muxer jitter within a session,
        # but preserve larger discontinuities and never timestamp on upload.
        start = stat.st_mtime_ns // 1_000_000 - duration
        if expected_start is not None and abs(start - expected_start) <= 750:
            start = expected_start
        with path.open("rb") as handle:
            os.fsync(handle.fileno())
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        target = self.directory / f"{camera}.{start}.{duration}.{digest}.mp4"
        with self.lock:
            if target in self.queue:
                path.unlink()
                clip = self.queue[target]
            else:
                path.replace(target)
                sync_dir(self.directory)
                clip = Clip.load(target)
                self._insert(clip)
            self._save()
        return clip

    def take(self, newest):
        """One uploader. Pin its file during the request, without blocking capture."""
        now = time.monotonic()
        with self.lock:
            clips = self.queue.values()
            self.active = next((c for c in (reversed(clips) if newest else clips)
                                if self.retry_at.get(c.path, 0) <= now), None)
            return self.active

    def release(self, acknowledged, delay=0):
        with self.lock:
            clip = self.active
            self.active = None
            if acknowledged:
                self._remove(clip)
                self._save()
            else:
                self.retry_at[clip.path] = time.monotonic() + delay
