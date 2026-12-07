"""Small synchronous parent-side client; drains both output pipes concurrently."""

import codecs
import json
import os
from pathlib import Path
from queue import Empty, Full, Queue
import subprocess
import sys
from threading import Event, Lock, Thread

from .runtime import ROOT
from .worker import MAX_REQUEST_BYTES, parse_request

MAX_RESPONSE_BYTES = 1024 * 1024


class WorkerConnectionError(RuntimeError):
    """No usable acknowledgement; an output file may already be committed."""


class WorkerClient:
    def __init__(self, *, command=None, cwd=None, log=None, shutdown_timeout=30):
        self.log = log or (lambda message: sys.stderr.write(message))
        self.shutdown_timeout = shutdown_timeout
        self.lock, self.stopped = Lock(), Event()
        self.responses = Queue(maxsize=1)
        self.closed = self.broken = False
        flags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
        self.process = subprocess.Popen(command or [sys.executable, "-u", "-m", "transcription_pipeline"],
            cwd=cwd or ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags)
        self.output_thread = Thread(target=self._read_output, name="worker-responses", daemon=True)
        self.error_thread = Thread(target=self._read_errors, name="worker-logs", daemon=True)
        self.output_thread.start()
        self.error_thread.start()

    def _queue(self, item):
        while not self.stopped.is_set():
            try:
                self.responses.put(item, timeout=0.1)
                return
            except Full:
                continue

    def _read_output(self):
        try:
            while True:
                frame = self.process.stdout.readline(MAX_RESPONSE_BYTES + 1)
                if not frame:
                    self._queue(None)
                    return
                if len(frame) > MAX_RESPONSE_BYTES or not frame.endswith(b"\n"):
                    self._queue(WorkerConnectionError("Invalid response framing."))
                    return
                self._queue(frame)
        except (OSError, ValueError) as error:
            self._queue(WorkerConnectionError(str(error)))

    def _read_errors(self):
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        try:
            while True:
                data = self.process.stderr.read1(4096)
                if not data:
                    tail = decoder.decode(b"", final=True)
                    if tail:
                        self._log(tail)
                    return
                self._log(decoder.decode(data))
        except (OSError, ValueError):
            return

    def _log(self, message):
        try:
            self.log(message)
        except Exception:
            # Keep draining even when the caller's log sink fails.
            pass

    def transcribe(self, audio_path, output_path, *, timeout=None):
        if timeout is not None and timeout <= 0:
            raise ValueError("timeout must be positive or None")
        # Resolve against the parent's current directory, then send absolute
        # paths so the worker can run in the package's installation directory.
        request = {"audio_path": os.path.abspath(os.fspath(audio_path)),
                   "output_path": os.path.abspath(os.fspath(output_path))}
        data = (json.dumps(request, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        if len(data) > MAX_REQUEST_BYTES:
            raise ValueError("Request exceeds the worker byte limit")
        parse_request(data)
        with self.lock:
            if self.closed or self.broken:
                raise WorkerConnectionError("Worker connection is closed; create a new client.")
            try:
                self.process.stdin.write(data)
                self.process.stdin.flush()
                frame = self.responses.get(timeout=timeout)
                if frame is None:
                    raise WorkerConnectionError("Worker exited without acknowledging the request.")
                if isinstance(frame, Exception):
                    raise frame
                response = json.loads(frame.decode("utf-8"))
                if type(response) is not dict or type(response.get("ok")) is not bool:
                    raise ValueError("Invalid worker response")
                expected = {"ok"} if response["ok"] else {"ok", "code", "message"}
                if set(response) != expected or (not response["ok"] and
                        (type(response["code"]) is not str or type(response["message"]) is not str)):
                    raise ValueError("Invalid worker response fields")
                if not response["ok"] and response["code"] in ("WORKER_FATAL", "CANCELLED", "REQUEST_TOO_LARGE", "INCOMPLETE_REQUEST", "PIPE_READ_FAILED"):
                    self._shutdown(force=False)
                return response
            except (OSError, ValueError, Empty, WorkerConnectionError) as error:
                self.broken = True
                self._shutdown(force=True)
                raise WorkerConnectionError("No usable worker response; the file outcome is unknown. "
                    "Preserve any existing output and do not automatically overwrite or retry it. "
                    f"Cause: {type(error).__name__}: {error}") from error

    def _shutdown(self, *, force):
        if force and self.process.poll() is None:
            self.process.kill()
        try:
            self.process.stdin.close()  # EOF = graceful shutdown after current work.
        except (OSError, ValueError):
            pass
        try:
            self.process.wait(timeout=self.shutdown_timeout)
        except subprocess.TimeoutExpired:
            self.broken = True
            self.process.kill()
            self.process.wait(timeout=5)
        self.stopped.set()
        self.output_thread.join(timeout=5)
        self.error_thread.join(timeout=5)
        self.process.stdout.close()
        self.process.stderr.close()
        self.closed = True

    def close(self):
        with self.lock:
            if not self.closed:
                self._shutdown(force=False)
        return self.process.returncode

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()
        return False
