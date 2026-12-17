"""Detect a host restriction independently of the skill's launch code."""
import subprocess
import sys


def breakaway_denied():
    # Run the same empty program with and without the single flag. Only an
    # isolated access denial for BREAKAWAY explains an unavailable capability.
    args = [sys.executable, "-I", "-c", "pass"]
    subprocess.run(args, check=True, timeout=10)
    try:
        subprocess.run(args, creationflags=subprocess.CREATE_BREAKAWAY_FROM_JOB,
                       check=True, timeout=10)
    except PermissionError as exc:
        if exc.winerror == 5:
            return True
        raise
    return False
