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
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import httpx

from stt_service.domain.clova_batch import BatchClip
from stt_service.domain.clova_mapping import Recognition, TimedText
from stt_service.domain.models import ErrorInfo, ServiceError

SAMPLE_RATE = 16_000
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
QUOTA_WORDS = ("초과", "한도", "exceed", "quota", "limit")


def _clip_text(body: dict) -> str:
    """Text of one clip. Only "result" and text are needed; segment times are not used here.

    The strict normalize_clova (start/end checks) stopped real runs on harmless
    timing quirks, so a clip only fails when CLOVA itself did not complete.
    The command-line adapter keeps the provider status for local diagnosis.
    """
    result = body.get("result")
    if result != "COMPLETED":
        message = str(body.get("message", ""))[:80]
        raise ValueError(f"CLOVA 인식 미완료 (result={result!r}, message={message!r})")
    pieces = body.get("segments") or []
    if not isinstance(pieces, list):
        raise ValueError("CLOVA segments가 목록이 아닙니다.")
    full_text = body.get("text")
    if isinstance(full_text, str) and full_text.strip():
        return full_text.strip()
    return " ".join(
        p["text"].strip() for p in pieces if isinstance(p, dict) and isinstance(p.get("text"), str)
    ).strip()


def parse_recognition(body: dict, *, strict_text: bool = True) -> Recognition:
    if strict_text and (
        ("text" not in body and "segments" not in body)
        or ("text" in body and not isinstance(body["text"], str))
        or ("segments" in body and not isinstance(body["segments"], list))
        or any(
            not isinstance(item, dict) or not isinstance(item.get("text"), str)
            for item in body.get("segments", [])
        )
    ):
        raise ValueError("Invalid CLOVA text fields")
    text = _clip_text(body)
    segments = []
    for item in body.get("segments") or []:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            return Recognition(text)
        start, end = item.get("start"), item.get("end")
        if type(start) is not int or type(end) is not int or start >= end:
            return Recognition(text)
        words = item.get("words")
        timed_words = []
        if isinstance(words, list):
            for w in words:
                if not (
                    isinstance(w, list)
                    and len(w) == 3
                    and type(w[0]) is int
                    and type(w[1]) is int
                    and isinstance(w[2], str)
                    and w[2].strip()
                ):
                    timed_words.clear()
                    break
                timed_words.append(TimedText(w[0], w[1], w[2].strip()))
        segments.append(TimedText(start, end, item["text"].strip(), tuple(timed_words)))
    full_text = body.get("text")
    if isinstance(full_text, str) and full_text.strip():
        timed_text = "".join("".join(seg.text.split()) for seg in segments)
        if timed_text != "".join(full_text.split()):
            # Text-only recognition remains usable for the legacy single-segment request.
            return Recognition(text)
    return Recognition(text, tuple(segments))


class ClovaStopped(Exception):
    """Credential problem: do not send any more clips."""

    def __init__(self, error: ErrorInfo, http_status: int | None = None):
        super().__init__(error.message)
        self.error = error
        self.http_status = http_status


@dataclass(frozen=True)
class ClipResult:
    text: str | None  # None = failed
    error: ErrorInfo | None
    attempts: int
    http_status: int | None
    segments: tuple[TimedText, ...] = ()


def cut_wav(path: Path, start_ms: int, end_ms: int, *, strict_bounds=False) -> bytes:
    """Cut [start_ms, end_ms) from a 16 kHz mono 16-bit WAV and return a new WAV file."""
    return _cut_ranges(path, [(start_ms, end_ms)], strict_bounds=strict_bounds)


def render_batch_wav(path: Path, clip: BatchClip) -> bytes:
    return _cut_ranges(path, ((p.start_ms, p.end_ms) for p in clip.pieces), strict_bounds=True)


def _cut_ranges(path: Path, ranges: Iterable[tuple[int, int]], *, strict_bounds: bool) -> bytes:
    output = io.BytesIO()
    with wave.open(str(path), "rb") as source, wave.open(output, "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(SAMPLE_RATE)
        if (source.getframerate(), source.getnchannels(), source.getsampwidth()) != (
            SAMPLE_RATE,
            1,
            2,
        ):
            raise ServiceError(
                "AUDIO_NORMALIZATION_FAILED", "구간 자르기는 16kHz·mono·16bit WAV만 지원합니다."
            )
        total = source.getnframes()
        for start_ms, end_ms in ranges:
            first, last = start_ms * SAMPLE_RATE // 1000, end_ms * SAMPLE_RATE // 1000
            # Normalization stores round(frame_count / 16) milliseconds. Its
            # published EOF may exceed the physical end by at most half a ms.
            if last > total and end_ms == round(total * 1000 / SAMPLE_RATE):
                last = total
            if strict_bounds and not 0 <= first < last <= total:
                raise ServiceError(
                    "CLOVA_MAPPING_FAILED", "전송 구간이 원본 음성 범위를 벗어났습니다."
                )
            first, last = min(total, first), min(total, last)
            if last <= first:
                raise ServiceError("SELECTION_FAILED", "자를 구간이 비어 있습니다.")
            source.setpos(first)
            frames = source.readframes(last - first)
            if strict_bounds and len(frames) != (last - first) * 2:
                raise ServiceError(
                    "CLOVA_MAPPING_FAILED", "전송 구간의 음성을 모두 읽지 못했습니다."
                )
            clip.writeframesraw(frames)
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
        max_response_bytes: int = MAX_RESPONSE_BYTES,
        transport: httpx.BaseTransport | None = None,
    ):
        if type(max_response_bytes) is not int or max_response_bytes < 1024:
            raise ValueError("max_response_bytes must be an integer >= 1024")
        self.endpoint = invoke_url.rstrip("/") + "/recognizer/upload"
        self.key, self.language = key, language
        self.timeout, self.retry_delay = timeout_seconds, retry_delay_seconds
        self.max_response_bytes = max_response_bytes
        self.transport = transport

    def _once(
        self, client: httpx.Client, clip: bytes, *, strict_text=False, word_alignment=False
    ) -> tuple[Recognition | None, ErrorInfo | None, int | None]:
        """One request. Returns (text, error, status). Raises ClovaStopped on auth errors."""
        params = {
            "language": self.language,
            "completion": "sync",
            "fullText": True,
            "wordAlignment": word_alignment,
            "diarization": {"enable": False},
        }
        status = None
        try:
            with client.stream(
                "POST",
                self.endpoint,
                headers={"X-CLOVASPEECH-API-KEY": self.key},
                files={"media": ("clip.wav", clip, "audio/wav")},
                data={"params": json.dumps(params)},
            ) as response:
                status = response.status_code
                if 200 <= status < 300:
                    payload = bytearray()
                    for chunk in response.iter_bytes():
                        if len(payload) + len(chunk) > self.max_response_bytes:
                            return (
                                None,
                                _error(
                                    "PROVIDER_RESPONSE_INVALID",
                                    "CLOVA 응답이 상한을 넘었습니다.",
                                    False,
                                ),
                                status,
                            )
                        payload.extend(chunk)
        except httpx.TimeoutException:
            return None, _error("PROVIDER_TIMEOUT", "CLOVA 응답 시간이 초과됐습니다.", True), status
        except httpx.TransportError:
            return None, _error("PROVIDER_NETWORK", "CLOVA에 연결하지 못했습니다.", True), status
        if status in {401, 403}:
            raise ClovaStopped(
                _error(
                    "PROVIDER_AUTH_FAILED", "CLOVA 인증에 실패해 남은 호출을 중단했습니다.", False
                ),
                status,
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
        try:
            body = json.loads(payload)
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return (
                None,
                _error("PROVIDER_RESPONSE_INVALID", "CLOVA 응답이 JSON이 아닙니다.", False),
                status,
            )
        message = str(body.get("message", ""))
        message_lower = message.lower()
        if body.get("result") == "FAILED" and any(w in message_lower for w in QUOTA_WORDS):
            # Every later clip would fail the same way (e.g. free recognition time used up).
            raise ClovaStopped(
                _error("PROVIDER_QUOTA_EXCEEDED", "CLOVA 사용 한도를 초과했습니다.", False),
                status,
            )
        try:
            return parse_recognition(body, strict_text=strict_text), None, status
        except ValueError as reason:
            return None, _error("PROVIDER_RESPONSE_INVALID", str(reason), False), status

    def transcribe_once(self, clip: bytes, *, word_alignment: bool = False) -> ClipResult:
        """The web worker records the attempt before making one request."""
        with httpx.Client(
            trust_env=False, follow_redirects=False, transport=self.transport, timeout=self.timeout
        ) as client:
            try:
                recognized, error, status = self._once(
                    client, clip, strict_text=True, word_alignment=word_alignment
                )
            except ClovaStopped as stop:
                return ClipResult(None, stop.error, 1, stop.http_status)
            if error and error.code == "PROVIDER_RESPONSE_INVALID":
                error = _error(error.code, "CLOVA 인식 결과를 확인할 수 없습니다.", False)
            return ClipResult(
                recognized.text if recognized else None,
                error,
                1,
                status,
                recognized.segments if recognized else (),
            )

    def transcribe(self, clip: bytes, *, word_alignment: bool = False) -> ClipResult:
        """Send one clip; retry once on a temporary error."""
        with httpx.Client(
            trust_env=False, follow_redirects=False, transport=self.transport, timeout=self.timeout
        ) as client:
            attempts = 0
            while True:
                attempts += 1
                recognized, error, status = self._once(client, clip, word_alignment=word_alignment)
                if error is None or not error.retryable or attempts >= 2:
                    return ClipResult(
                        recognized.text if recognized else None,
                        error,
                        attempts,
                        status,
                        recognized.segments if recognized else (),
                    )
                time.sleep(self.retry_delay)
