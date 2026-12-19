"""Run an isolated local nvision demo with synthetic cameras."""
import argparse
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent


def stop(child):
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=15)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def demo(root, patterns):
    manager = [sys.executable, "-B", ROOT / "nvision-manager/manager.py",
               "--data", root / "manager"]
    connect = [sys.executable, "-B", ROOT / "nvision-connect/connect.py",
               "--state", root / "connect"]
    code = root / "pair.code"
    key = root / "manager/operator.key"

    def setup(*args, stdin=None):
        subprocess.run(args, stdin=stdin, stdout=subprocess.DEVNULL, check=True)

    setup(*manager, "create", "Demo site" if patterns else "West Annex", "--code-file", code)
    server = subprocess.Popen([*manager, "serve", "--port", "0", "--quota-mib", "256"],
                              stdout=subprocess.PIPE, text=True, start_new_session=True)
    try:
        line = server.stdout.readline().strip()
        if not line.startswith("nvision Manager http://127.0.0.1:"):
            raise SystemExit("Manager failed to start. See the error above.")
        origin = line.split()[-1].rstrip("/")
        with code.open("rb") as source:
            setup(*connect, "pair", "--manager", origin, stdin=source)
        code.unlink()
        if patterns:
            for camera in ("front", "yard"):
                setup(*connect, "add", camera, "--demo")
        else:
            for camera in ("main_gate", "office_entry", "loading_bay", "parking", "warehouse", "perimeter"):
                setup(*connect, "add", camera, "--scene", camera)
        agent = subprocess.Popen([*connect, "run", "--spool-mib", "64"],
                                 start_new_session=True)
        try:
            print(f"Open {origin}/ on this machine.\n"
                  "Read the temporary operator key in a second terminal with\n"
                  f"  cat {shlex.quote(str(key))}\n"
                  "Allow a few seconds for clips. Ctrl+C stops the demo and removes its data.",
                  flush=True)
            while server.poll() is None and agent.poll() is None:
                time.sleep(0.4)
            raise SystemExit("A demo process stopped unexpectedly. See the error above.")
        finally:
            stop(agent)
    finally:
        stop(server)
        server.stdout.close()


if __name__ == "__main__":

    if sys.version_info < (3, 11) or not sys.platform.startswith("linux"):
        sys.exit("Use Linux with Python 3.11 or newer.")
    if not all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe")):
        sys.exit("Install FFmpeg with ffprobe, lavfi and libx264.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--patterns", action="store_true", help="Use two moving test patterns instead of six stills")
    args = parser.parse_args()
    os.umask(0o077)
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        with tempfile.TemporaryDirectory(prefix="nvision-demo-") as tmp:
            demo(Path(tmp), args.patterns)
    except KeyboardInterrupt:
        print("\nDemo stopped.")
    except subprocess.CalledProcessError:
        sys.exit("Demo setup failed. See the error above.")
