"""The child process that reads one statement. See statements.isolation.

Usage: python -m statements.worker YYYY-MM-DD < file
"""

import json
import os
import sys
import threading
import time
from datetime import date

from statements import StatementError, read_statement
from statements.isolation import OUT_OF_MEMORY, to_json

try:
    import resource
except ImportError:  # Windows has no resource module, so no memory limit
    resource = None

MAX_MEMORY_BYTES = 400 * 1024 * 1024


def _memory_in_use():
    """Return this process's memory in bytes."""
    try:
        # Linux: current use. Its peak figure would include the parent's.
        with open("/proc/self/statm") as statm:
            return int(statm.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except OSError:
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # macOS reports bytes, other systems kilobytes.
        return peak if sys.platform == "darwin" else peak * 1024


def _watch_memory():
    """Exit at once if this process grows past its limit."""

    def watch():
        while _memory_in_use() <= MAX_MEMORY_BYTES:
            time.sleep(0.02)
        os._exit(OUT_OF_MEMORY)

    if resource:
        threading.Thread(target=watch, daemon=True).start()


def main():
    _watch_memory()
    today = date.fromisoformat(sys.argv[1])
    data = sys.stdin.buffer.read()
    try:
        reply = to_json(read_statement(data, today))
    except StatementError as error:
        reply = json.dumps({"error": str(error)})
    sys.stdout.write(reply)


if __name__ == "__main__":
    main()
