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
        if (len(info["streams"]) != 1 or info["streams"][0]["codec_name"] not in ("h264", "hevc")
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
        raise Problem(422, "Expected a decodable H.264 or HEVC video-only MP4 up to 120 seconds") from None
    except (OSError, subprocess.TimeoutExpired):
        raise Problem(503, "Media validator unavailable or timed out") from None


def render(stream, output, *, preview):
    """Derive one camera tile or browser-compatible playback without modifying the archive."""
    stream.flush()
    fd = stream.fileno()
    args = ["ffmpeg", "-nostdin", "-v", "error", "-threads", "2", "-filter_threads", "1",
            "-protocol_whitelist", "file", "-enable_drefs", "0", "-f", "mov",
            "-i", f"/proc/self/fd/{fd}", "-map", "0:v:0", "-map_metadata", "-1",
            "-vf", "scale=w='min(iw,1280)':h='min(ih,1080)':force_original_aspect_ratio=decrease:"
                   "force_divisible_by=2", "-threads", "2"]
    if preview:
        args += ["-frames:v", "1", "-c:v", "mjpeg", "-q:v", "3", "-f", "image2pipe"]
    else:
        args += ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                 "-maxrate", "3M", "-bufsize", "6M", "-crf", "22",
                 "-movflags", "frag_keyframe+empty_moov+default_base_moof", "-f", "mp4"]
    try:
        subprocess.run([*args, "pipe:1"], stdout=output, stdin=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, check=True, timeout=10 if preview else 45,
                       pass_fds=(fd,))
    except (OSError, subprocess.SubprocessError):
        raise Problem(503, "Could not prepare preview or H.264 playback") from None
    size = output.tell()
    if not size:
        raise Problem(422, "No frames decoded")
    output.seek(0)
    return size
