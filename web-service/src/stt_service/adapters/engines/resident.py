"""Serial NDJSON transport for transcription_pipeline; no request is auto-retried."""

import json
import os
import subprocess
import threading
import time
from pathlib import Path

from stt_service.domain.local_engine import ResidentEngineConfig
from stt_service.domain.models import ServiceError
from stt_service.domain.transcription import Transcript, strict_json

from .process import ProcessGroup

FATAL_CODES = {"WORKER_FATAL", "REQUEST_TOO_LARGE", "INCOMPLETE_REQUEST", "CANCELLED"}
FILE_CODES = {
    "OUTPUT_EXISTS",
    "INVALID_REQUEST",
    "STT_OOM",
    "STT_FAILED",
    "STT_TRUNCATED",
    "INVALID_INPUT",
    "INVALID_PATH",
    "INVALID_AUDIO",
    "EMPTY_AUDIO",
    "INPUT_NOT_FOUND",
    "UNSUPPORTED_FORMAT",
    "DECODE_FAILED",
    "AUDIO_DECODE_FAILED",
    "AUDIO_READ_FAILED",
    "OUTPUT_FAILED",
    "OUTPUT_PARENT_MISSING",
    "OUTPUT_SAVE_FAILED",
    "NLL_FAILED",
    "MODEL_UNAVAILABLE",
    "MODEL_MISSING",
    "MODEL_MISMATCH",
    "RUNTIME_MISMATCH",
    "TOOL_MISSING",
    "VAD_LOAD_FAILED",
}


class ResidentTranscriber:
    def __init__(self, profile: ResidentEngineConfig):
        self.profile = profile
        self._serial = threading.Lock()
        self._condition = threading.Condition()
        self._process = None
        self._group = None
        self._threads = []
        self._response = None
        self._pending = False
        self._broken = False
        self._eof = False

    def _start(self):
        environment = os.environ.copy()
        # Do not leak the web package path or Desktop engine overrides into inference.
        for name in (
            "PYTHONPATH",
            "PYTHONHOME",
            "CAPSTONE_STT_MODEL",
            "CAPSTONE_NLL_THRESHOLD",
            "STT_DTYPE",
            "STT_THREADS",
            "STTP_ASSET_ROOT",
            "STTP_FFMPEG_DIR",
        ):
            environment.pop(name, None)
        environment.update(self.profile.environment)
        environment.update(
            PYTHONUTF8="1",
            PYTHONDONTWRITEBYTECODE="1",
            HF_HUB_OFFLINE="1",
            TRANSFORMERS_OFFLINE="1",
            HF_HUB_DISABLE_TELEMETRY="1",
        )
        process = subprocess.Popen(
            self.profile.command,
            cwd=self.profile.working_directory,
            env=environment,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            start_new_session=os.name != "nt",
        )
        self._process = process
        self._group = ProcessGroup(process)
        self._response, self._pending, self._broken, self._eof = None, False, False, False

        def stdout():
            buffer = bytearray()
            try:
                while chunk := process.stdout.read(4096):
                    with self._condition:
                        buffer.extend(chunk)
                        while b"\n" in buffer:
                            line, _, remainder = buffer.partition(b"\n")
                            buffer = bytearray(remainder)
                            if (
                                len(line) + 1 > self.profile.max_response_bytes
                                or not self._pending
                                or self._response is not None
                            ):
                                self._broken = True
                                break
                            try:
                                response = strict_json(bytes(line))
                                if (
                                    not isinstance(response, dict)
                                    or type(response.get("ok")) is not bool
                                ):
                                    raise ValueError("Invalid response")
                                if response["ok"]:
                                    if set(response) != {"ok"}:
                                        raise ValueError("Invalid success fields")
                                elif (
                                    set(response) != {"ok", "code", "message"}
                                    or not isinstance(response["code"], str)
                                    or not response["code"]
                                    or not isinstance(response["message"], str)
                                ):
                                    raise ValueError("Invalid failure fields")
                                self._response = response
                            except (ValueError, UnicodeError, RecursionError):
                                self._broken = True
                        if buffer and (
                            len(buffer) >= self.profile.max_response_bytes
                            or not self._pending
                            or self._response is not None
                        ):
                            self._broken = True
                        self._condition.notify_all()
                        if self._broken:
                            return
            except (OSError, ValueError):
                pass
            finally:
                with self._condition:
                    if buffer:
                        self._broken = True
                    self._eof = True
                    self._condition.notify_all()

        def stderr():
            try:
                while process.stderr.read(65536):
                    pass  # Private diagnostic text is never parsed, stored or published.
            except (OSError, ValueError):
                pass

        self._threads = [
            threading.Thread(target=stdout, daemon=True),
            threading.Thread(target=stderr, daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    def _dispose(self, *, graceful=False):
        process = self._process
        if process is None:
            return
        try:
            if graceful:
                try:
                    process.stdin.close()
                    process.wait(timeout=self.profile.shutdown_timeout_seconds)
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    pass
        finally:
            if self._group:
                self._group.close()
            elif process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            for thread in self._threads:
                thread.join(timeout=5)
            for stream in (process.stdin, process.stdout, process.stderr):
                stream.close()
            self._process, self._group, self._threads = None, None, []

    def close(self):
        with self._serial:
            self._dispose(graceful=True)

    def transcribe(self, audio: Path, output: Path) -> Transcript:
        body = (
            json.dumps(
                {"audio_path": str(audio.resolve()), "output_path": str(output.resolve())},
                ensure_ascii=False,
            )
            + "\n"
        ).encode("utf-8")
        if len(body) > 256 * 1024:
            raise ServiceError("ENGINE_REQUEST_LIMIT", "로컬 전사 요청 경로가 너무 깁니다.")
        if output.exists():
            raise ServiceError("OUTPUT_EXISTS", "기존 엔진 결과를 덮어쓰지 않습니다.")
        with self._serial:
            try:
                if self._process is not None and (
                    self._process.poll() is not None or self._eof or self._broken
                ):
                    self._dispose()
                if self._process is None:
                    self._start()
                process = self._process
                with self._condition:
                    if self._broken:
                        raise ServiceError(
                            "ENGINE_CONTRACT_INVALID", "상주 워커 응답 형식이 잘못됐습니다."
                        )
                    self._pending, self._response = True, None

                def write():
                    try:
                        view = memoryview(body)
                        while view:
                            count = process.stdin.write(view)
                            if not count:
                                raise OSError("Input closed")
                            view = view[count:]
                        process.stdin.flush()
                    except (OSError, ValueError):
                        with self._condition:
                            self._eof = True
                            self._condition.notify_all()

                writer = threading.Thread(target=write, daemon=True)
                self._threads.append(writer)
                writer.start()
                deadline = time.monotonic() + self.profile.timeout_seconds
                with self._condition:
                    while self._response is None and not self._broken and not self._eof:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        self._condition.wait(min(remaining, 0.1))
                    response = self._response
                    self._pending = False
                    if self._broken:
                        raise ServiceError(
                            "ENGINE_CONTRACT_INVALID", "상주 워커 응답 형식이 잘못됐습니다."
                        )
                    if response is None:
                        raise ServiceError(
                            "ENGINE_RESULT_UNCONFIRMED",
                            "로컬 전사 응답을 확인하지 못했습니다. 저장된 엔진 결과를 보존했습니다. 자동 재시도하지 않습니다.",
                        )
                writer.join(timeout=1)
                # A valid acknowledgement wins over a subsequent nonzero process exit.
                if not response["ok"]:
                    code = response["code"]
                    if code in FATAL_CODES:
                        self._dispose()
                    raise ServiceError(
                        code if code in FILE_CODES | FATAL_CODES else "ENGINE_REQUEST_FAILED",
                        "로컬 전사 실행체가 파일 처리 실패를 반환했습니다.",
                    )
            except ServiceError as exc:
                if exc.info.code in {"ENGINE_RESULT_UNCONFIRMED", "ENGINE_CONTRACT_INVALID"}:
                    self._dispose()
                raise
            except OSError as exc:
                self._dispose()
                raise ServiceError(
                    "ENGINE_UNAVAILABLE", "로컬 실행 파일·작업 폴더를 확인해 주세요."
                ) from exc
            finally:
                # Bound thread bookkeeping even across thousands of sequential files.
                self._threads = [thread for thread in self._threads if thread.is_alive()]
            try:
                with output.open("rb") as stream:
                    raw = stream.read(self.profile.max_stdout_bytes + 1)
                if len(raw) > self.profile.max_stdout_bytes:
                    raise ValueError("Result file limit")
                return Transcript.model_validate(strict_json(raw))
            except (OSError, ValueError, RecursionError) as exc:
                raise ServiceError(
                    "ENGINE_CONTRACT_INVALID", "저장된 로컬 전사 JSON이 계약과 일치하지 않습니다."
                ) from exc
