"""Check a seekable anonymous staging file before allowing it into the archive."""
import json
import re
import subprocess

from store import Problem


def validate_clip(stream, duration):
    stream.flush()
    stream.seek(0)
    if stream.read(8)[4:] != b"ftyp":
        raise Problem(422, "Expected an MP4 file")
    fd = stream.fileno()
    source = ["-f", "mov", "-protocol_whitelist", "file", "-enable_drefs", "0",
              "-i", f"/proc/self/fd/{fd}"]

    def run(*args):
        return subprocess.run(args, check=True, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                              timeout=20, pass_fds=(fd,)).stdout

    try:
        info = json.loads(run("ffprobe", "-v", "error", *source, "-show_entries",
                              "stream=codec_type,codec_name:format=duration:format_tags=major_brand",
                              "-of", "json"))
        fmt = info["format"]
        seconds = float(fmt["duration"])
        if (len(info["streams"]) != 1 or info["streams"][0]["codec_name"] != "h264"
                or info["streams"][0]["codec_type"] != "video"
                or fmt["tags"]["major_brand"] == "qt  " or not 0 < seconds <= 120):
            raise ValueError
        if abs(round(seconds * 1000) - duration) > 1:
            raise Problem(422, "Duration disagrees with MP4")
        progress = run("ffmpeg", "-nostdin", "-v", "error", "-xerror", "-err_detect", "explode",
                       "-threads", "2", *source, "-map", "0:v:0", "-progress", "pipe:1",
                       "-nostats", "-f", "null", "-")
        if not re.search(rb"(?m)^frame=\s*[1-9]", progress):
            raise ValueError
    except (ValueError, KeyError, IndexError, subprocess.CalledProcessError):
        raise Problem(422, "Expected a decodable H.264 video-only MP4 up to 120 seconds") from None
    except (OSError, subprocess.TimeoutExpired):
        raise Problem(503, "Media validator unavailable or timed out") from None
