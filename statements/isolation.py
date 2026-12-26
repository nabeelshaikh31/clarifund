"""Read a statement in a separate process, with time and memory limits.

A hostile file can make the PDF and image libraries use minutes of processor
time or gigabytes of memory. Reading it in a child process (statements.worker)
means only that process is lost. The file goes to the child on stdin and the
result comes back as JSON, so nothing is written to disk here.
"""

import json
import logging
import os
import signal
import subprocess
import sys
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from pathlib import Path

from statements.parser import Check, Statement, Transaction
from statements.reader import StatementError

# Under gunicorn's 30 second limit, so the user sees a message and not a
# broken page.
READ_TIMEOUT_SECONDS = 25
# The child's exit code when it goes over its memory limit.
OUT_OF_MEMORY = 75
PROJECT_ROOT = Path(__file__).resolve().parent.parent

TOO_SLOW = (
    "Reading that file took too long. Upload a shorter statement, "
    "or crop the image to the transactions."
)
TOO_BIG = "That file needs too much memory to read. Upload a smaller one."
FAILED = "That file couldn't be read."

logger = logging.getLogger(__name__)


def to_json(statement):
    """Return the Statement as text for the parent process."""
    return json.dumps({"statement": asdict(statement)}, default=str)


def _from_dict(data):
    check = data["check"]
    return Statement(
        transactions=[
            Transaction(
                date=date.fromisoformat(t["date"]),
                payee=t["payee"],
                reference=t["reference"],
                amount=Decimal(t["amount"]),
                direction=t["direction"],
            )
            for t in data["transactions"]
        ],
        check=Check(
            check["status"],
            date.fromisoformat(check["date"]) if check["date"] else None,
        ),
        single_amount=data["single_amount"],
        column_count=data["column_count"],
    )


def _stop(process):
    """Kill the child and anything it started, such as Tesseract."""
    try:
        if hasattr(os, "killpg"):
            os.killpg(process.pid, signal.SIGKILL)
        else:  # Windows
            process.kill()
    except ProcessLookupError:
        pass
    process.wait()


def read_statement_isolated(data, today):
    """Return the Statement in these file bytes, or raise StatementError."""
    process = subprocess.Popen(
        [sys.executable, "-m", "statements.worker", today.isoformat()],
        cwd=PROJECT_ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        # A traceback could quote the statement, which must not be logged.
        stderr=subprocess.DEVNULL,
        start_new_session=True,  # its own process group, so _stop gets it all
    )
    try:
        output, _ = process.communicate(data, timeout=READ_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as error:
        raise StatementError(TOO_SLOW) from error
    finally:
        # Also covers the web server giving up on this request.
        if process.poll() is None:
            _stop(process)

    if process.returncode == OUT_OF_MEMORY:
        raise StatementError(TOO_BIG)
    if process.returncode != 0:
        logger.warning("Statement reader exited with code %s", process.returncode)
        raise StatementError(FAILED)

    reply = json.loads(output)
    if "error" in reply:
        raise StatementError(reply["error"])
    return _from_dict(reply["statement"])
