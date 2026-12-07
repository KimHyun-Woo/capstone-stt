"""Bounded stdin/stdout exchange. Raw stderr is drained and never published/logged."""

import os
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

from stt_service.domain.models import ServiceError


class ProcessGroup:
    def __init__(self, process: subprocess.Popen):
        self.process = process
        self.job = None
        if os.name == "nt":
            import win32api
            import win32con
            import win32job

            self.job = win32job.CreateJobObject(None, f"CapstoneSttEngine-{uuid4()}")
            try:
                info = win32job.QueryInformationJobObject(
                    self.job, win32job.JobObjectExtendedLimitInformation
                )
                info["BasicLimitInformation"]["LimitFlags"] |= (
                    win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                )
                win32job.SetInformationJobObject(
                    self.job, win32job.JobObjectExtendedLimitInformation, info
                )
                handle = win32api.OpenProcess(
                    win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, process.pid
                )
                try:
                    win32job.AssignProcessToJobObject(self.job, handle)
                finally:
                    handle.Close()
            except BaseException as exc:
                # A short normalizer may already have exited before OpenProcess/assign.
                # v1 inference waits for stdin, which is sent only after this step.
                if isinstance(exc, Exception) and process.poll() is not None:
                    return
                self.job.Close()
                self.job = None
                process.kill()
                process.wait(timeout=5)
                raise

    def close(self):
        if self.job is not None:
            import win32job

            try:
                win32job.TerminateJobObject(self.job, 1)
            finally:
                self.job.Close()
                self.job = None
        elif os.name != "nt":
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        elif self.process.poll() is None:
            self.process.kill()


def exchange(
    command: tuple[str, ...] | list[str],
    *,
    cwd: Path,
    environment: dict[str, str],
    body: bytes,
    timeout: float,
    max_stdout: int,
    cancelled: Callable[[], bool] | None = None,
) -> bytes:
    process = None
    group = None
    threads = []
    output = bytearray()
    exceeded, io_failed = threading.Event(), threading.Event()
    try:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            env=environment,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            start_new_session=os.name != "nt",
        )
        # Assign before sending stdin; the v1 engine starts inference after the request.
        group = ProcessGroup(process)

        def write():
            try:
                view = memoryview(body)
                while view:
                    count = process.stdin.write(view)
                    if not count:
                        raise OSError("Engine input pipe closed")
                    view = view[count:]
            except (OSError, ValueError):
                io_failed.set()
            finally:
                process.stdin.close()

        def read(stream, capture):
            try:
                while chunk := stream.read(64 * 1024):
                    if capture:
                        room = max_stdout - len(output)
                        output.extend(chunk[: max(room, 0)])
                        if len(chunk) > room:
                            exceeded.set()
            except (OSError, ValueError):
                io_failed.set()
            finally:
                stream.close()

        threads = [
            threading.Thread(target=write, daemon=True),
            threading.Thread(target=read, args=(process.stdout, True), daemon=True),
            threading.Thread(target=read, args=(process.stderr, False), daemon=True),
        ]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + timeout
        while process.poll() is None or any(thread.is_alive() for thread in threads):
            if cancelled and cancelled():
                raise ServiceError("ENGINE_CANCELLED", "실행을 중지했습니다.")
            if exceeded.is_set():
                raise ServiceError(
                    "ENGINE_OUTPUT_LIMIT", "로컬 전사 응답 크기가 제한을 넘었습니다."
                )
            if time.monotonic() >= deadline:
                raise ServiceError("ENGINE_TIMEOUT", "로컬 전사 실행 시간이 제한을 넘었습니다.")
            time.sleep(0.02)
        if exceeded.is_set():
            raise ServiceError("ENGINE_OUTPUT_LIMIT", "로컬 전사 응답 크기가 제한을 넘었습니다.")
        if process.returncode or io_failed.is_set():
            raise ServiceError(
                "ENGINE_PROCESS_FAILED", "로컬 전사 프로세스가 정상 종료되지 않았습니다."
            )
        return bytes(output)
    except OSError as exc:
        raise ServiceError(
            "ENGINE_UNAVAILABLE", "로컬 실행 파일·작업 폴더를 확인해 주세요."
        ) from exc
    finally:
        if group:
            group.close()
        elif process and process.poll() is None:
            process.kill()
        if process:
            process.wait(timeout=5)
        for thread in threads:
            thread.join(timeout=5)
        if process and not any(thread.is_alive() for thread in threads):
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream is not None and not stream.closed:
                    stream.close()
