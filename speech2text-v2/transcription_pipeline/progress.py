"""Optional numeric progress for the web host; stdout remains the request/ack channel."""

from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
import os
import sys

_request = ContextVar("progress_request", default=None)


@contextmanager
def progress_request(output_path):
    key = None
    if os.environ.get("STTP_WEB_PROGRESS") == "1":
        key = sha256(output_path.encode("utf-8")).hexdigest()
    token = _request.set(key)
    try:
        yield
    finally:
        _request.reset(token)


def report(phase, completed, total):
    key = _request.get()
    if key is not None:
        try:
            print(f"STTP_PROGRESS {key} {phase} {completed} {total}", file=sys.stderr, flush=True)
        except (OSError, ValueError):
            pass
