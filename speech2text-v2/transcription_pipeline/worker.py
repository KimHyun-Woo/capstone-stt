"""Sequential UTF-8 NDJSON worker over stdin/stdout; logs go to stderr."""

from contextlib import contextmanager, redirect_stdout
import json
import os
from queue import Empty, Full, Queue
import signal
import sys
from threading import Event, Thread

from .cli import Parser
from .progress import progress_request
from .errors import Cancelled, FatalWorkerError, PipelineError
from .runner import PipelineSession
from .runtime import Cancellation

MAX_REQUEST_BYTES = 256 * 1024  # Includes the terminating LF.


class ProtocolError(PipelineError):
    pass


def log(message):
    try:
        print(message, file=sys.stderr, flush=True)
    except (OSError, ValueError):
        # Diagnostic delivery does not decide a file's success.
        pass


class InputPump:
    """Interruptible consumer, with one buffered chunk and no buffered-I/O lock.

    The daemon uses os.read, never sys.stdin.buffer.read: a blocked buffered
    daemon must not hold stdin's Python lock during interpreter shutdown.
    """

    def __init__(self, fd, cancellation):
        if os.isatty(fd):
            raise ProtocolError("INVALID_TRANSPORT", "Start the worker with a stdin pipe or redirected request file.")
        self.fd, self.cancellation = fd, cancellation
        self.queue = Queue(maxsize=1)
        self.stopped = Event()
        self.peek = None
        if os.name == "nt":
            # Initialize DLL bindings BEFORE starting a reader thread. A
            # blocking CRT _read(stdin) holds a descriptor lock that can stall
            # NumPy/OpenBLAS DLL initialization in the processing thread.
            import ctypes
            from ctypes import wintypes
            import msvcrt
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.GetFileType.argtypes = [wintypes.HANDLE]
            kernel.GetFileType.restype = wintypes.DWORD
            self.handle = msvcrt.get_osfhandle(fd)
            if kernel.GetFileType(self.handle) == 3:  # FILE_TYPE_PIPE
                self.peek = kernel.PeekNamedPipe
                self.peek.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                      ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
                self.peek.restype = wintypes.BOOL
                self.available = wintypes.DWORD()
                self.ctypes = ctypes
        self.thread = Thread(target=self._pump, name="worker-input", daemon=True)
        self.thread.start()

    def _put(self, item):
        while not self.stopped.is_set():
            try:
                self.queue.put(item, timeout=0.1)
                return
            except Full:
                continue

    def _pump(self):
        try:
            while not self.stopped.is_set():
                size = 4096
                if self.peek is not None:
                    if not self.peek(self.handle, None, 0, None, self.ctypes.byref(self.available), None):
                        error = self.ctypes.get_last_error()
                        if error in (109, 233):  # Broken/disconnected pipe = EOF.
                            self._put(b"")
                            return
                        raise self.ctypes.WinError(error)
                    if not self.available.value:
                        self.stopped.wait(0.02)
                        continue
                    size = min(size, self.available.value)
                chunk = os.read(self.fd, size)
                self._put(chunk)
                if not chunk:
                    return
        except OSError as error:
            self._put(error)

    def read(self, _size):
        while True:
            self.cancellation.check()
            try:
                item = self.queue.get(timeout=0.1)
            except Empty:
                continue
            if isinstance(item, OSError):
                raise ProtocolError("PIPE_READ_FAILED", str(item)) from item
            return item

    def close(self):
        self.stopped.set()
        self.thread.join(timeout=0.2)


class FrameReader:
    """LF frames independent of OS read boundaries, including split UTF-8."""

    def __init__(self, read, limit=MAX_REQUEST_BYTES):
        self.read, self.limit = read, limit
        self.buffer = bytearray()

    def read_frame(self):
        while True:
            newline = self.buffer.find(b"\n")
            if newline >= 0:
                if newline + 1 > self.limit:
                    raise ProtocolError("REQUEST_TOO_LARGE", "Request exceeds the byte limit.")
                frame = bytes(self.buffer[:newline + 1])
                del self.buffer[:newline + 1]
                return frame
            if len(self.buffer) >= self.limit:
                raise ProtocolError("REQUEST_TOO_LARGE", "Request exceeds the byte limit.")
            chunk = self.read(min(4096, self.limit - len(self.buffer)))
            if not chunk:
                if self.buffer:
                    raise ProtocolError("INCOMPLETE_REQUEST", "EOF arrived before the request's terminating LF.")
                return None
            self.buffer.extend(chunk)


def parse_request(frame):
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate field: {key}")
            result[key] = value
        return result

    def reject_constant(value):
        raise ValueError(f"Invalid JSON constant: {value}")

    try:
        request = json.loads(frame.decode("utf-8"), object_pairs_hook=unique_object, parse_constant=reject_constant)
        if type(request) is not dict or set(request) != {"audio_path", "output_path"}:
            raise ValueError("Expected exactly audio_path and output_path.")
        for key, value in request.items():
            if type(value) is not str or not value.strip() or "\x00" in value:
                raise ValueError(f"{key} must be a nonempty path string without NUL.")
            value.encode("utf-8")  # Reject unpaired surrogate escapes too.
        return request
    except (ValueError, UnicodeError, RecursionError) as error:
        raise PipelineError("INVALID_REQUEST", str(error)) from error


def write_response(output, response):
    data = (json.dumps(response, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n")
    output.write(data.encode("utf-8", errors="backslashreplace"))
    output.flush()


def failure(error):
    return {"ok": False, "code": error.code, "message": str(error)}


def dispatch(frame, session):
    # Exceptions and their large GPU traceback frames do not escape this
    # function. finish_job() runs only after these handlers have returned.
    try:
        request = parse_request(frame)
        with progress_request(request["output_path"]):
            session.run(request["audio_path"], request["output_path"])
        return {"ok": True}, False
    except FatalWorkerError as error:
        log(f"{error.code}: {error}")
        return failure(error), True
    except PipelineError as error:
        log(f"{error.code}: {error}")
        return failure(error), isinstance(error, Cancelled)
    except Exception as error:
        fatal = FatalWorkerError(f"{type(error).__name__}: {error}")
        log(f"{fatal.code}: {fatal}")
        return failure(fatal), True


def serve(reader, output, session, cancellation):
    """One response per complete request; return a worker-level exit code."""
    try:
        while True:
            cancellation.check()
            frame = reader.read_frame()
            if frame is None:
                return 0
            response, stop = dispatch(frame, session)
            session.finish_job()
            write_response(output, response)
            if stop or session.poisoned:
                return 1
    except ProtocolError as error:
        log(f"{error.code}: {error}")
        try:
            write_response(output, failure(error))
        except (OSError, ValueError):
            pass
        return 1
    except (Cancelled, KeyboardInterrupt):
        log("CANCELLED: Worker shutdown requested.")
        return 1
    except (OSError, ValueError) as error:
        # A failed response write leaves the job outcome unknown to the parent;
        # keep any committed output and stop instead of accepting more work.
        log(f"PIPE_FAILED: {error}")
        return 1
    finally:
        session.close()


@contextmanager
def protocol_stdout():
    """Reserve the actual stdout pipe, redirect Python AND native prints."""
    sys.stdout.flush()
    protocol = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
    set_handle = None
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        import msvcrt
        msvcrt.setmode(protocol.fileno(), os.O_BINARY)
        set_handle = ctypes.WinDLL("kernel32", use_last_error=True).SetStdHandle
        set_handle.argtypes = [wintypes.DWORD, wintypes.HANDLE]
        set_handle.restype = wintypes.BOOL
    try:
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        if set_handle is not None and not set_handle(wintypes.DWORD(-11).value, msvcrt.get_osfhandle(2)):
            raise ctypes.WinError(ctypes.get_last_error())
        with redirect_stdout(sys.stderr):
            yield protocol
    finally:
        # Restore only after all model shutdown code has finished.
        os.dup2(protocol.fileno(), 1)
        if set_handle is not None:
            set_handle(wintypes.DWORD(-11).value, msvcrt.get_osfhandle(1))
        protocol.close()


def main(argv=None, *, session_factory=PipelineSession):
    parser = Parser(description="Persistent Korean transcription worker: UTF-8 NDJSON on stdin/stdout.", allow_abbrev=False)
    cancellation, handlers, pump = Cancellation(), {}, None
    try:
        parser.parse_args(argv)
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
        if os.name == "nt":
            import msvcrt
            msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
        for signum in (signal.SIGINT, signal.SIGTERM):
            handlers[signum] = signal.signal(signum, lambda *_: cancellation.request())
        with protocol_stdout() as output:
            session = session_factory(cancellation=cancellation, log=log)
            pump = InputPump(sys.stdin.fileno(), cancellation)
            return serve(FrameReader(pump.read), output, session, cancellation)
    except PipelineError as error:
        log(f"{error.code}: {error}")
        return 1
    except Exception as error:
        log(f"WORKER_FATAL: {type(error).__name__}: {error}")
        return 1
    finally:
        if pump is not None:
            pump.close()
        for signum, previous in handlers.items():
            signal.signal(signum, previous)


if __name__ == "__main__":
    raise SystemExit(main())
