"""Send selected clips to CLOVA Speech (long-form, local upload, sync) and read the text back.

Retry rule (5조 에러 처리 점검표, 11/17):
- temporary error (timeout, network, 429, 5xx): retry once, then that clip fails
- auth error (401/403): stop all remaining calls (ClovaStopped)
- empty result: keep the local text (handled by the caller)
"""

import io
import json
import time
import wave
from dataclasses import dataclass
from pathlib import Path

import httpx

from stt_service.domain.models import ErrorInfo, ServiceError

SAMPLE_RATE = 16_000
MAX_RESPONSE_BYTES = 1_048_576
QUOTA_WORDS = ("초과", "exceed", "quota", "limit")


def _clip_text(body: dict) -> str:
    """Text of one clip. Only "result" and text are needed; segment times are not used here.

    The strict normalize_clova (start/end checks) stopped real runs on harmless
    timing quirks, so a clip only fails when CLOVA itself did not complete.
    The error keeps CLOVA's own result/message status words, never transcript text.
    """
    result = body.get("result")
    if result != "COMPLETED":
        message = str(body.get("message", ""))[:80]
        raise ValueError(f"CLOVA 인식 미완료 (result={result!r}, message={message!r})")
    pieces = body.get("segments") or []
    if not isinstance(pieces, list):
        raise ValueError("CLOVA segments가 목록이 아닙니다.")
    text = " ".join(
        p["text"].strip() for p in pieces if isinstance(p, dict) and isinstance(p.get("text"), str)
    ).strip()
    if not text and isinstance(body.get("text"), str):
        text = body["text"].strip()
    return text


class ClovaStopped(Exception):
    """Credential problem: do not send any more clips."""

    def __init__(self, error: ErrorInfo):
        super().__init__(error.message)
        self.error = error


@dataclass(frozen=True)
class ClipResult:
    text: str | None  # None = failed
    error: ErrorInfo | None
    attempts: int
    http_status: int | None


def cut_wav(path: Path, start_ms: int, end_ms: int) -> bytes:
    """Cut [start_ms, end_ms) from a 16 kHz mono 16-bit WAV and return a new WAV file."""
    with wave.open(str(path), "rb") as source:
        if (source.getframerate(), source.getnchannels(), source.getsampwidth()) != (
            SAMPLE_RATE,
            1,
            2,
        ):
            raise ServiceError(
                "AUDIO_NORMALIZATION_FAILED", "구간 자르기는 16kHz·mono·16bit WAV만 지원합니다."
            )
        total = source.getnframes()
        first = min(total, start_ms * SAMPLE_RATE // 1000)
        last = min(total, end_ms * SAMPLE_RATE // 1000)
        if last <= first:
            raise ServiceError("SELECTION_FAILED", "자를 구간이 비어 있습니다.")
        source.setpos(first)
        frames = source.readframes(last - first)
    output = io.BytesIO()
    with wave.open(output, "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(SAMPLE_RATE)
        clip.writeframes(frames)
    return output.getvalue()


def _error(code: str, message: str, retryable: bool) -> ErrorInfo:
    return ErrorInfo(code=code, message=message, retryable=retryable)


class ClovaClient:
    def __init__(
        self,
        invoke_url: str,
        key: str,
        *,
        language: str = "ko-KR",
        timeout_seconds: float = 60,
        retry_delay_seconds: float = 1.0,
        transport: httpx.BaseTransport | None = None,
    ):
        self.endpoint = invoke_url.rstrip("/") + "/recognizer/upload"
        self.key, self.language = key, language
        self.timeout, self.retry_delay = timeout_seconds, retry_delay_seconds
        self.transport = transport

    def _once(
        self, client: httpx.Client, clip: bytes
    ) -> tuple[str | None, ErrorInfo | None, int | None]:
        """One request. Returns (text, error, status). Raises ClovaStopped on auth errors."""
        params = {
            "language": self.language,
            "completion": "sync",
            "fullText": True,
            "wordAlignment": False,
        }
        try:
            response = client.post(
                self.endpoint,
                headers={"X-CLOVASPEECH-API-KEY": self.key},
                files={"media": ("clip.wav", clip, "audio/wav")},
                data={"params": json.dumps(params)},
            )
        except httpx.TimeoutException:
            return None, _error("PROVIDER_TIMEOUT", "CLOVA 응답 시간이 초과됐습니다.", True), None
        except httpx.TransportError:
            return None, _error("PROVIDER_NETWORK", "CLOVA에 연결하지 못했습니다.", True), None
        status = response.status_code
        if status in {401, 403}:
            raise ClovaStopped(
                _error(
                    "PROVIDER_AUTH_FAILED", "CLOVA 인증에 실패해 남은 호출을 중단했습니다.", False
                )
            )
        if status == 429 or status >= 500:
            return (
                None,
                _error("PROVIDER_TEMPORARY", f"CLOVA 일시 오류({status})입니다.", True),
                status,
            )
        if not 200 <= status < 300:
            return (
                None,
                _error("PROVIDER_REQUEST_FAILED", f"CLOVA 요청이 거부됐습니다({status}).", False),
                status,
            )
        if len(response.content) > MAX_RESPONSE_BYTES:
            return (
                None,
                _error("PROVIDER_RESPONSE_INVALID", "CLOVA 응답이 상한을 넘었습니다.", False),
                status,
            )
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return (
                None,
                _error("PROVIDER_RESPONSE_INVALID", "CLOVA 응답이 JSON이 아닙니다.", False),
                status,
            )
        message = str(body.get("message", ""))
        if body.get("result") == "FAILED" and any(w in message for w in QUOTA_WORDS):
            # Every later clip would fail the same way (e.g. free recognition time used up).
            raise ClovaStopped(
                _error("PROVIDER_QUOTA_EXCEEDED", f"CLOVA 사용 한도: {message[:120]}", False)
            )
        try:
            return _clip_text(body), None, status
        except ValueError as reason:
            return None, _error("PROVIDER_RESPONSE_INVALID", str(reason), False), status

    def transcribe(self, clip: bytes) -> ClipResult:
        """Send one clip; retry once on a temporary error."""
        with httpx.Client(
            trust_env=False, follow_redirects=False, transport=self.transport, timeout=self.timeout
        ) as client:
            attempts = 0
            while True:
                attempts += 1
                text, error, status = self._once(client, clip)
                if error is None or not error.retryable or attempts >= 2:
                    return ClipResult(text, error, attempts, status)
                time.sleep(self.retry_delay)
