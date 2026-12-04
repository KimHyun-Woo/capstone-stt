"""Replay operator-supplied text against the matching v2 projection, entirely offline."""

import hashlib
import json
import wave
from pathlib import Path

from pydantic import BaseModel, Field

from stt_service.adapters.engines.long90_replay import FORMAT, Long90RecordedReviewer
from stt_service.domain.audio_review import AudioReviewProfile
from stt_service.domain.models import ServiceError
from stt_service.domain.transcript_v2 import V2Document


class RecordedSegment(BaseModel):
    segment_id: str
    start_ms: int = Field(ge=0, strict=True)
    end_ms: int = Field(gt=0, strict=True)
    local_text: str
    text: str = Field(min_length=1)


class RecordedResponse(BaseModel):
    segments: list[RecordedSegment]


class RecordedAudioReviewer:
    def __init__(self, response: RecordedResponse, revision: str):
        self.segments = {s.segment_id: s for s in response.segments}
        if len(self.segments) != len(response.segments):
            raise ValueError("모의 검수 응답의 구간 ID가 중복되었습니다.")
        self.profile = AudioReviewProfile(connection_revision=revision)

    def review(
        self, wav: Path, transcript: V2Document, *, enable_gap_slots: bool
    ) -> dict[str, str]:
        with wave.open(str(wav), "rb") as audio:
            duration_ms = round(audio.getnframes() * 1000 / audio.getframerate())
        projected = transcript.web_segments(duration_ms)
        if len(projected) == len(self.segments) and all(
            (record := self.segments.get(s["segment_id"])) is not None
            and (record.start_ms, record.end_ms, record.local_text)
            == (s["start_ms"], s["end_ms"], s["local_text"])
            for s in projected
        ):
            return {sid: record.text for sid, record in self.segments.items()}
        raise ServiceError(
            "ENGINE_CONTRACT_INVALID", "모의 검수 응답이 이 녹음의 v2 구간과 다릅니다."
        )


def load_recorded_reviewer(path: Path):
    data = path.read_bytes()
    document = json.loads(data)
    revision = hashlib.sha256(data).hexdigest()
    if "format" in document:
        if document["format"] != FORMAT:
            raise ValueError("지원하지 않는 모의 음성 검수 파일 형식입니다.")
        return Long90RecordedReviewer(document, revision)
    return RecordedAudioReviewer(RecordedResponse.model_validate(document), revision)
