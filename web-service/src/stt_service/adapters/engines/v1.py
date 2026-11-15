import json
import os
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from stt_service.domain.local_engine import V1EngineConfig
from stt_service.domain.models import ServiceError
from stt_service.domain.results import Confidence, Review, Segment
from stt_service.domain.timing import timed

from .process import exchange


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class V1Confidence(StrictModel):
    kind: str = Field(min_length=1)
    value: float = Field(allow_inf_nan=False)


class V1Segment(StrictModel):
    segment_id: str = Field(min_length=1)
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    original_text: str
    confidence: V1Confidence | None
    review: Review


class Producer(StrictModel):
    model_version: str = Field(min_length=1, pattern=r"\S")
    config_version: str = Field(min_length=1, pattern=r"\S")


class Payload(StrictModel):
    segments: list[V1Segment]


class V1Error(StrictModel):
    code: str = Field(min_length=1)
    message: str
    retryable: bool


class Response(StrictModel):
    schema_version: str
    request_id: str
    transcript_id: str
    operation: str
    status: str
    producer: Producer | None = None
    payload: Payload | None = None
    error: V1Error | None = None


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


class V1Transcriber:
    def __init__(self, profile: V1EngineConfig):
        self.profile = profile

    @timed("local_transcription")
    def transcribe(self, audio: Path, job_id: str, duration_ms: int):
        request_id = str(uuid4())
        request = {
            "schema_version": "1.0",
            "request_id": request_id,
            "transcript_id": job_id,
            "operation": "transcribe",
            "payload": {
                "audio_path": str(audio.resolve()),
                "audio_id": job_id,
                "language": self.profile.language,
            },
        }
        environment = os.environ.copy()
        for name in ("CAPSTONE_STT_MODEL", "CAPSTONE_NLL_THRESHOLD", "STT_DTYPE", "STT_THREADS"):
            environment.pop(name, None)
        environment.update(self.profile.environment)
        environment.update(
            PYTHONUTF8="1",
            PYTHONDONTWRITEBYTECODE="1",
            HF_HUB_OFFLINE="1",
            TRANSFORMERS_OFFLINE="1",
            HF_HUB_DISABLE_TELEMETRY="1",
        )
        raw = exchange(
            self.profile.command,
            cwd=self.profile.working_directory,
            environment=environment,
            body=json.dumps(request, ensure_ascii=False).encode("utf-8"),
            timeout=self.profile.timeout_seconds,
            max_stdout=self.profile.max_stdout_bytes,
        )
        try:
            response = Response.model_validate(
                json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
            )
            if (
                response.schema_version,
                response.request_id,
                response.transcript_id,
                response.operation,
            ) != ("1.0", request_id, job_id, "transcribe"):
                raise ValueError("Envelope mismatch")
            if response.status == "error":
                if response.error is None or {"payload", "producer"} & response.model_fields_set:
                    raise ValueError("Invalid structured failure")
                # Engine messages may contain local paths; do not publish raw stderr/message.
                code = (
                    response.error.code
                    if response.error.code
                    in {"MODEL_UNAVAILABLE", "AUDIO_UNREADABLE", "TRANSCRIBE_FAILED"}
                    else "TRANSCRIPTION_FAILED"
                )
                raise ServiceError(
                    code, "로컬 전사 실행체에서 오류를 반환했습니다.", response.error.retryable
                )
            if (
                response.status != "success"
                or response.payload is None
                or response.producer is None
                or response.error is not None
            ):
                raise ValueError("Invalid success payload")
            segments, seen, previous = [], set(), -1
            for segment in response.payload.segments:
                if (
                    segment.segment_id in seen
                    or not previous <= segment.start_ms < segment.end_ms <= duration_ms
                ):
                    raise ValueError("Invalid segment identity/time")
                seen.add(segment.segment_id)
                previous = segment.start_ms
                confidence = None
                if segment.confidence:
                    kind, value = segment.confidence.kind, segment.confidence.value
                    if kind == "whisper_mean_token_nll" and value < 0:
                        raise ValueError("Negative NLL")
                    direction = {"whisper_mean_token_nll": False}.get(kind)
                    confidence = Confidence(kind=kind, value=value, higher_is_better=direction)
                segments.append(
                    Segment(
                        segment_id=segment.segment_id,
                        start_ms=segment.start_ms,
                        end_ms=segment.end_ms,
                        original_text=segment.original_text,
                        local_text=segment.original_text,
                        retranscribed_text=None,
                        text=segment.original_text,
                        source="local",
                        confidence=confidence,
                        review=segment.review,
                        error=None,
                    )
                )
            return request_id, response.producer, segments
        except (ValidationError, ValueError, UnicodeError, TypeError) as exc:
            raise ServiceError(
                "ENGINE_CONTRACT_INVALID", "로컬 전사 응답의 ID·구간·형식을 확인할 수 없습니다."
            ) from exc
