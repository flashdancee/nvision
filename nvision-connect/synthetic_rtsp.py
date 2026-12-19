"""Tiny loopback RTSP fixture. Serve an FFmpeg-generated 3 fps H.264 or HEVC stream over TCP."""
import re
import socketserver
import struct
import subprocess
import time


def frames(hevc):
    args = [
        "ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i", "testsrc2=s=704x480:r=3",
        "-t", "6", "-c:v", "libx265" if hevc else "libx264", "-threads", "2", "-preset", "veryfast",
        "-tune", "zerolatency", "-g", "6", "-sc_threshold", "0", "-b:v", "160k" if hevc else "238k"]
    if hevc:
        args += ["-x265-params", "aud=1:repeat-headers=1:open-gop=0:bframes=0:pools=none:log-level=error",
                 "-f", "hevc"]
    else:
        args += ["-x264-params", "aud=1:slice-max-size=1200", "-f", "h264"]
    raw = subprocess.check_output([*args, "pipe:1"])
    video = []
    for nal in re.split(b"\x00\x00\x00?\x01", raw)[1:]:
        delimiter = ((nal[0] >> 1) & 63) == 35 if hevc else (nal[0] & 31) == 9
        if delimiter:
            video.append([])
        video[-1].append(nal)
    assert len(video) == 18
    return video


class Camera(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            self.respond()
        except OSError:
            pass

    def respond(self):
        while line := self.rfile.readline():
            method = line.split()[0]
            headers = {}
            while (line := self.rfile.readline().strip()):
                key, value = line.split(b":", 1)
                headers[key.lower()] = value.strip()
            body = b""
            reply = b"RTSP/1.0 200 OK\r\nCSeq: " + headers[b"cseq"] + b"\r\n"
            if method == b"OPTIONS":
                reply += b"Public: DESCRIBE, SETUP, PLAY, TEARDOWN\r\n"
            elif method == b"DESCRIBE":
                reply += b"Content-Type: application/sdp\r\n"
                codec = (b"H265/90000" if self.server.hevc else
                         b"H264/90000\r\na=fmtp:96 packetization-mode=1")
                body = (b"v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=pattern\r\nt=0 0\r\n"
                        b"m=video 0 RTP/AVP 96\r\nc=IN IP4 127.0.0.1\r\n"
                        b"a=rtpmap:96 " + codec + b"\r\n"
                        b"a=framerate:3\r\na=control:trackID=0\r\n")
            elif method == b"SETUP":
                if b"RTP/AVP/TCP" not in headers[b"transport"]:
                    return
                self.server.tcp = True
                reply += b"Transport: RTP/AVP/TCP;unicast;interleaved=0-1\r\nSession: 1234\r\n"
            elif method == b"PLAY":
                reply += b"Session: 1234\r\nRange: npt=0.000-\r\n"
            self.wfile.write(reply + b"Content-Length: %d\r\n\r\n" % len(body) + body)
            if method == b"PLAY":
                self.stream()
                return

    def stream(self):
        sequence = 0
        start = time.monotonic()
        video = self.server.video
        for frame in range(120):
            time.sleep(max(0, start + frame / 3 - time.monotonic()))
            group = video[frame % len(video)]
            for i, nal in enumerate(group):
                marker = 128 if i == len(group) - 1 else 0
                packet = struct.pack("!BBHII", 128, 96 | marker, sequence, 90000 + frame * 30000, 1)
                sequence += 1
                self.wfile.write(b"$\x00" + struct.pack("!H", len(packet) + len(nal)) + packet + nal)


class SyntheticRTSP(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, hevc=False):
        self.hevc = hevc
        self.video = frames(hevc)
        self.tcp = False
        super().__init__(("127.0.0.1", 0), Camera)
