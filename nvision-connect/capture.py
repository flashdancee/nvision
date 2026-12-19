"""One supervised segment muxer per camera. Only closed files enter the queue."""
import logging
import os
from pathlib import Path
import secrets
import selectors
import subprocess
import sys
import time
from urllib.parse import urlsplit

from spool import MAX_MEDIA


def playlist(url):
    if (not url.isascii() or len(url) > 4096
            or any(ord(ch) <= 32 or ord(ch) >= 127 or ch in "'\\" for ch in url)):
        raise ValueError
    parsed = urlsplit(url)
    if (parsed.scheme != "rtsp" or not url.startswith("rtsp://")
            or not parsed.hostname or parsed.port == 0 or "#" in url):
        raise ValueError
    return (f"ffconcat version 1.0\nfile '{url}'\n"
            "option rtsp_transport tcp\noption timeout 7000000\n"
            "option analyzeduration 1000000\n").encode()


def command(demo, seconds, prefix, limit):
    args = [sys.executable, str(Path(__file__).with_name("encoder.py").resolve()),
            str(os.getpid()), str(min(limit, MAX_MEDIA)), "-nostdin", "-loglevel", "quiet"]
    if demo:
        args += ["-re", "-f", "lavfi", "-i", "testsrc2=size=704x480:rate=3",
                 "-c:v", "libx264", "-preset", "veryfast", "-tune", "zerolatency",
                 "-threads", "2", "-g", "6", "-sc_threshold", "0", "-b:v", "238k",
                 "-pix_fmt", "yuv420p"]
    else:
        # Limit startup buffering in both demuxers to preserve the first clip's timing.
        args += ["-protocol_whitelist", "pipe,rtsp,rtp,tcp", "-analyzeduration", "1000000",
                 "-f", "concat", "-safe", "0", "-i", "pipe:0", "-c:v", "copy"]
    return args + ["-map", "0:v:0", "-map_metadata", "-1", "-an", "-sn", "-dn",
                   "-f", "segment", "-segment_time", str(seconds),
                   "-segment_format", "mp4", "-segment_format_options", "movflags=+faststart",
                   "-reset_timestamps", "1", "-segment_list_type", "csv",
                   "-segment_list", "pipe:1", prefix + "%d.part"]


def session(camera, source, seconds, spool, stop):
    prefix = f"{camera}.{secrets.token_hex(8)}."
    args = command(source is None, seconds, prefix, spool.limit)
    data = playlist(source) if source is not None else b""
    origin = None
    last = None
    directory = spool.directory
    with subprocess.Popen(args, cwd=directory, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, start_new_session=True) as process:
        try:
            try:
                process.stdin.write(data)
                process.stdin.close()
            except BrokenPipeError:
                pass
            buffer = b""
            deadline = time.monotonic() + 2 * seconds + 15
            restart = False
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while not restart and not stop.is_set():
                    if time.monotonic() > deadline:
                        logging.warning("%s stalled", camera)
                        break
                    if not selector.select(0.2):
                        continue
                    chunk = os.read(process.stdout.fileno(), 8192)
                    if not chunk:
                        break
                    buffer += chunk
                    while b"\n" in buffer and not stop.is_set():
                        line, buffer = buffer.split(b"\n", 1)
                        name, pts, _ = line.decode("ascii").split(",")
                        if not name.startswith(prefix) or "/" in name or not name.endswith(".part"):
                            raise ValueError
                        # Use actual keyframe timestamps. The MP4 muxer estimates
                        # each last frame's duration, which can drift on VFR video.
                        offset = round(float(pts) * 1000)
                        start = origin + offset if origin is not None else None
                        last = spool.finish(directory / name, start)
                        if last is None:
                            restart = True
                            break
                        origin = last.start - offset
                        spool.state(camera, "recording")
                        deadline = time.monotonic() + 2 * seconds + 8
                        # If decoding can't keep pace, drain this session before
                        # retrying instead of letting unvalidated files accumulate.
                        index = int(name[len(prefix):-5])
                        if (directory / f"{prefix}{index + 3}.part").exists():
                            logging.warning("%s validation falling behind", camera)
                            restart = True
                            break
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
    # FFmpeg flushes a final, often shorter, MP4 on SIGTERM.
    for path in sorted(directory.glob(prefix + "*.part"), key=lambda p: p.stat().st_mtime_ns):
        last = spool.finish(path, last.start + last.duration if last else None)
    return last is not None


def capture(camera, source, seconds, spool, stop):
    delay = 1
    while not stop.is_set():
        recorded = session(camera, source, seconds, spool, stop)
        if stop.is_set():
            return
        if recorded:
            delay = 1
        spool.state(camera, "offline")
        logging.warning("%s capture stopped, retrying in %ss", camera, delay)
        stop.wait(delay)
        delay = min(30, delay * 2)
