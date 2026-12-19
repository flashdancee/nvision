"""Exec FFmpeg as a Linux child bound to the lifetime of its capture thread."""
import ctypes
import os
import resource
import signal
import sys

if __name__ == "__main__":
    # Avoid preexec_fn in the threaded connector. Check for death during setup too.
    PR_SET_PDEATHSIG = 1
    if (ctypes.CDLL(None).prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)
            or os.getppid() != int(sys.argv[1])):
        sys.exit(1)
    limit = int(sys.argv[2])
    resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
    os.execvp("ffmpeg", ["ffmpeg", *sys.argv[3:]])
