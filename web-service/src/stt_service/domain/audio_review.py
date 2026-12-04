"""Contract for v2 audio review. Credentials and audio never enter the job snapshot."""

from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .long90_guards import SegmentSlot, insert_gap_slots
from .transcript_v2 import V2Document

AudioReviewProvider = Literal["none", "vertex_gemini", "vertex_gemini_live"]
AudioReviewMode = Literal["recorded_response", "vertex_audio"]


class AudioReviewProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    connection_revision: str = Field(min_length=1)
    mode: AudioReviewMode = "recorded_response"
    model: str = "gemini-3.8-flash"
    location: str = "global"
    engine_revision: Literal["ad48368"] = "ad48368"
    target_chunk_seconds: Literal[90] = 90
    max_chunk_seconds: Literal[105] = 105
    max_hedge_calls: int = Field(default=0, ge=0, le=10000, strict=True)
    workers: Literal[6] = 6
    timeout_seconds: Literal[45] = 45
    billing_policy: Literal["simulated-no-charge", "vertex-audio-tokens"] = "simulated-no-charge"
    max_external_requests: int = Field(default=0, ge=0, le=10000, strict=True)

    @model_validator(mode="after")
    def check_billing(self):
        live = self.mode == "vertex_audio"
        if self.max_hedge_calls > self.max_external_requests:
            raise ValueError("Audio hedge limit exceeds total request limit")
        if live != (self.max_external_requests > 0) or live != (
            self.billing_policy == "vertex-audio-tokens"
        ):
            raise ValueError("Audio review mode, billing and request limit must agree")
        return self


class ReviewedSlot(BaseModel):
    """Half-open word indices refer to the original Whisper row; gaps have no parent."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    chunk: int = Field(ge=0)
    slot_in_chunk: int = Field(ge=0)
    half: Literal[0, 1] | None = None
    response_id: int = Field(ge=0)
    segment_id: str | None
    word_start: int | None = Field(ge=0)
    word_end: int | None = Field(gt=0)
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    local_text: str
    text: str
    fallback_reason: str | None
    boundary_note: (
        Literal["boundary_realigned", "boundary_review", "boundary_realigned_and_review"] | None
    )

    @model_validator(mode="after")
    def check_slot(self):
        if self.end_ms <= self.start_ms or (self.fallback_reason and self.text != self.local_text):
            raise ValueError("Invalid review interval or fallback")
        if self.segment_id is None:
            if self.local_text or self.word_start is not None or self.word_end is not None:
                raise ValueError("A gap cannot refer to Whisper words")
        elif (
            self.word_start is None
            or self.word_end is None
            or self.word_end <= self.word_start
            or not self.text.strip()
        ):
            raise ValueError("Speech slot must retain its words and final text")
        return self

    @property
    def review_id(self) -> str:
        return f"slot-{self.chunk}-{self.slot_in_chunk}"


class SlotReview(BaseModel):
    slots: list[ReviewedSlot]

    def row_texts(self) -> dict[str, str]:
        rows: dict[str, list[str]] = {}
        for slot in self.slots:
            if slot.segment_id is not None:
                rows.setdefault(slot.segment_id, []).append(slot.text)
        return {key: " ".join(parts) for key, parts in rows.items()}

    def validate_mapping(self, raw: V2Document, duration_ms: int, gaps: bool) -> None:
        originals = {str(s.segment_id): s.words for s in raw.segments}
        offsets = {sid: 0 for sid in originals}
        previous_end = 0
        chunk, position, half, response_id = -1, 0, None, 0
        for slot in self.slots:
            if slot.chunk != chunk:
                if slot.chunk != chunk + 1 or half == 0:
                    raise ValueError("Missing review chunk or second half")
                chunk, position, half, response_id = slot.chunk, 0, slot.half, 0
                if half == 1:
                    raise ValueError("Missing first review half")
            if slot.half != half:
                if (half, slot.half) != (0, 1):
                    raise ValueError("Invalid review half order")
                half, response_id = 1, 0
            if (slot.slot_in_chunk, slot.response_id) != (position, response_id):
                raise ValueError("Invalid review response index")
            position += 1
            response_id += 1
            if not previous_end <= slot.start_ms < slot.end_ms <= duration_ms:
                raise ValueError("Review slot outside the recording or out of order")
            previous_end = slot.end_ms
            sid = slot.segment_id
            if sid is None:
                if not gaps:
                    raise ValueError("Unexpected gap in speech-only review")
                continue
            if (
                sid not in originals
                or slot.word_start != offsets[sid]
                or slot.word_end > len(originals[sid])
            ):
                raise ValueError("Invalid original word mapping")
            words = originals[sid][slot.word_start : slot.word_end]
            if (slot.start_ms, slot.end_ms, slot.local_text) != (
                round(words[0].start_sec * 1000),
                round(words[-1].end_sec * 1000),
                " ".join(w.text for w in words),
            ):
                raise ValueError("Review slot differs from original Whisper words")
            offsets[sid] = slot.word_end
        if any(offsets[sid] != len(words) for sid, words in originals.items()):
            raise ValueError("Unmapped Whisper words")
        if half == 0:
            raise ValueError("Missing second review half")
        if gaps:
            speech = [
                SegmentSlot(s.start_ms, s.end_ms, s.local_text)
                for s in self.slots
                if s.segment_id is not None
            ]
            expected = [
                (s.start_ms, s.end_ms) for s in insert_gap_slots(speech, duration_ms) if s.is_gap
            ]
            if expected != [(s.start_ms, s.end_ms) for s in self.slots if s.segment_id is None]:
                raise ValueError("Gap ranges differ from the uncovered Long90 intervals")


class AudioReviewer(Protocol):
    profile: AudioReviewProfile

    def review(
        self, wav: Path, transcript: V2Document, *, enable_gap_slots: bool
    ) -> dict[str, str] | SlotReview:
        """Return the legacy per-row recording or the aligned Long90 slot results."""
        ...
