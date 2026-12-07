"""Worker-owned, bounded NDJSON session for speech2text-v2.

No torch/transformers imports in the web environment. Unacknowledged output is
retained for diagnosis and is never automatically accepted, deleted or retried.
"""

import hashlib
import io
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from queue import Empty, Full, Queue

from stt_service.domain.local_engine import V2EngineConfig
from stt_service.domain.models import ServiceError
from stt_service.domain.timing import report_progress
from stt_service.domain.transcript_v2 import V2Document

from .process import ProcessGroup
from .v1 import unique_object

MAX_RESPONSE_BYTES = 1024 * 1024
PROGRESS_LINE = re.compile(
    rb"STTP_PROGRESS ([0-9a-f]{64}) (vad|whisper|recheck) ([0-9]{1,9}) ([0-9]{1,9})\r?\n"
)
FATAL_CODES = {
    "WORKER_FATAL",
    "CANCELLED",
    "REQUEST_TOO_LARGE",
    "INCOMPLETE_REQUEST",
    "PIPE_READ_FAILED",
}


class V2Transcriber:
    def __init__(self, profile: V2EngineConfig):
        self.profile = profile
        self.process = self.group = None
        self.threads = []
        self.responses = Queue(maxsize=2)
        self.broken = threading.Event()
        self.latest_progress = None

    def _start(self):
        if self.process is not None:
            if self.process.poll() is None and not self.broken.is_set():
                return
            self.close(force=True)
        environment = os.environ.copy()
        for name in ("PYTHONPATH", "PYTHONHOME", "CAPSTONE_STT_MODEL", "CAPSTONE_NLL_THRESHOLD"):
            environment.pop(name, None)
        environment.update(self.profile.environment)
        environment.update(
            STTP_WEB_PROGRESS="1",
            PYTHONUTF8="1",
            PYTHONDONTWRITEBYTECODE="1",
            HF_HUB_OFFLINE="1",
            TRANSFORMERS_OFFLINE="1",
            HF_HUB_DISABLE_TELEMETRY="1",
        )
        self.responses = Queue(maxsize=2)
        self.latest_progress = None
        self.broken.clear()
        try:
            self.process = subprocess.Popen(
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
            self.group = ProcessGroup(self.process)
        except Exception as exc:
            self.close()
            raise ServiceError("ENGINE_UNAVAILABLE", "v2 전사 워커를 시작하지 못했습니다.") from exc

        def responses():
            try:
                while True:
                    limit = min(MAX_RESPONSE_BYTES, self.profile.max_stdout_bytes)
                    line = self.process.stdout.readline(limit + 1)
                    if not line or len(line) > limit or not line.endswith(b"\n"):
                        self.broken.set()
                        return
                    try:
                        self.responses.put_nowait(line)
                    except Full:
                        self.broken.set()
                        return
            except (OSError, ValueError):
                self.broken.set()

        def drain_errors():
            try:
                # Read complete lines without retaining long/private model diagnostics.
                # Only the request key, fixed phase and two numeric counters leave this reader.
                with io.BufferedReader(self.process.stderr) as stream:
                    truncated = False
                    while part := stream.readline(65536):
                        if not part.endswith(b"\n"):
                            truncated = True
                            continue
                        match = None if truncated else PROGRESS_LINE.fullmatch(part)
                        truncated = False
                        if match:
                            key, phase, done, total = match.groups()
                            if int(done) <= int(total):
                                self.latest_progress = (
                                    key,
                                    phase.decode("ascii"),
                                    int(done),
                                    int(total),
                                )
            except (OSError, ValueError):
                pass

        self.threads = [
            threading.Thread(target=responses, daemon=True),
            threading.Thread(target=drain_errors, daemon=True),
        ]
        for thread in self.threads:
            thread.start()

    def close(self, *, force=False):
        process = self.process
        if process is None:
            return
        try:
            if force and self.group:
                self.group.close()
            if process.stdin and not process.stdin.closed:
                process.stdin.close()
            try:
                process.wait(timeout=self.profile.shutdown_timeout_seconds if not force else 5)
            except subprocess.TimeoutExpired:
                pass
        finally:
            if self.group:
                self.group.close()
            elif process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            for thread in self.threads:
                thread.join(timeout=5)
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream and not stream.closed:
                    stream.close()
            self.process = self.group = None
            self.threads = []

    def transcribe(self, audio: Path, output: Path, duration_ms: int) -> V2Document:
        if output.exists():
            raise ServiceError("ENGINE_OUTPUT_EXISTS", "v2 출력 경로가 이미 존재합니다.")
        request = (
            json.dumps(
                {"audio_path": str(audio.resolve()), "output_path": str(output.resolve())},
                ensure_ascii=False,
            )
            + "\n"
        ).encode("utf-8")
        if len(request) > 256 * 1024:
            raise ServiceError("ENGINE_CONTRACT_INVALID", "v2 요청 경로가 너무 깁니다.")
        self._start()
        if not self.responses.empty():
            self.close()
            raise ServiceError(
                "ENGINE_CONTRACT_INVALID", "v2 워커가 요청 밖의 응답을 반환했습니다."
            )

        def write():
            try:
                view = memoryview(request)
                while view:
                    count = self.process.stdin.write(view)
                    if not count:
                        raise OSError("Worker input pipe closed")
                    view = view[count:]
                self.process.stdin.flush()
            except (OSError, ValueError):
                self.broken.set()

        writer = threading.Thread(target=write, daemon=True)
        self.threads = [thread for thread in self.threads if thread.is_alive()]
        self.threads.append(writer)
        writer.start()
        progress_key = hashlib.sha256(str(output.resolve()).encode("utf-8")).hexdigest().encode()
        previous_progress = None
        deadline = time.monotonic() + self.profile.timeout_seconds
        try:
            while True:
                progress = self.latest_progress
                if progress and progress != previous_progress and progress[0] == progress_key:
                    report_progress(*progress[1:])
                    previous_progress = progress
                if output.exists() and output.stat().st_size > self.profile.max_result_bytes:
                    raise ServiceError(
                        "ENGINE_OUTPUT_LIMIT", "v2 결과 파일 크기 제한을 넘었습니다."
                    )
                try:
                    line = self.responses.get(timeout=0.02)
                    break
                except Empty:
                    if self.broken.is_set():
                        raise ServiceError(
                            "ENGINE_RESULT_UNCONFIRMED",
                            "v2 응답을 확인하지 못했습니다. 기존 출력은 보존하며 자동 재시도하지 않습니다.",
                        )
                    if time.monotonic() >= deadline:
                        raise ServiceError(
                            "ENGINE_TIMEOUT", "v2 응답 제한 시간을 넘었습니다. 결과는 미확정입니다."
                        )
            response = json.loads(line.decode("utf-8"), object_pairs_hook=unique_object)
            if not isinstance(response, dict) or type(response.get("ok")) is not bool:
                raise ValueError("Invalid acknowledgement")
            if response["ok"]:
                if set(response) != {"ok"}:
                    raise ValueError("Unexpected success fields")
            else:
                if set(response) != {"ok", "code", "message"} or any(
                    not isinstance(response[k], str) for k in ("code", "message")
                ):
                    raise ValueError("Invalid failure fields")
                code = response["code"]
                if code in FATAL_CODES:
                    self.close()
                # The engine's raw message is private; preserve only its diagnostic code.
                public = (
                    code if code in {"STT_OOM", "MODEL_UNAVAILABLE"} else "TRANSCRIPTION_FAILED"
                )
                raise ServiceError(public, "v2 전사 워커가 파일 처리 실패를 반환했습니다.")
            with output.open("rb") as source:
                body = source.read(self.profile.max_result_bytes + 1)
            if len(body) > self.profile.max_result_bytes:
                raise ServiceError("ENGINE_OUTPUT_LIMIT", "v2 결과 파일 크기 제한을 넘었습니다.")
            document = V2Document.model_validate(
                json.loads(body.decode("utf-8"), object_pairs_hook=unique_object)
            )
            document.validate_duration(duration_ms)
            # stdout and stderr arrive independently. A validated success also
            # confirms completion of the last reported set of chunks/candidates.
            final = self.latest_progress
            if final and final[0] == progress_key and final[1] in {"whisper", "recheck"}:
                report_progress(final[1], final[3], final[3])
            return document
        except ServiceError as exc:
            if exc.info.code not in {"TRANSCRIPTION_FAILED", "STT_OOM", "MODEL_UNAVAILABLE"}:
                self.close(force=True)
            raise
        except (ValueError, OSError) as exc:
            self.close(force=True)
            raise ServiceError(
                "ENGINE_CONTRACT_INVALID", "v2 응답 또는 결과 파일이 출력 계약과 다릅니다."
            ) from exc
