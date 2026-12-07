"""Replay the standalone Long90 requests and guards using local recorded responses.

The standalone source is long90_engine.py at ad48368. This adapter carries the
original word indices, binds responses to the full request, and has no transport.
"""

import argparse
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from stt_service.domain.audio_review import AudioReviewProfile, ReviewedSlot, SlotReview
from stt_service.domain.long90_core import (
    SEGMENTS_SCHEMA,
    SYSTEM_PROMPT_V2,
    SYSTEM_PROMPT_V3_GAP,
    EngineOptions,
    _clip_windows,
    _make_seg_payloads,
    _max_frames,
    _realign_empty_neighbors,
    _resolve_response,
    _split_words_smart,
    group_segments_into_chunks,
    slice_wav_bytes,
    wav_duration_ms,
)
from stt_service.domain.long90_guards import SegmentSlot, insert_gap_slots
from stt_service.domain.models import ServiceError
from stt_service.domain.timing import report_progress
from stt_service.domain.transcript_v2 import V2Document

FORMAT = "long90-recorded-v1"


@dataclass(frozen=True, kw_only=True)
class SpeechSlot(SegmentSlot):
    segment_id: str
    word_start: int
    word_end: int


@dataclass(frozen=True)
class Chunk:
    index: int
    slots: list[SegmentSlot]
    start_ms: float
    end_ms: float
    before: str
    after: str
    half: int | None = None

    def halves(self, opts: EngineOptions) -> list["Chunk"]:
        # Split on the legal slot boundary nearest the primary clip's audio midpoint.
        latest_end = self.slots[0].end_ms
        distances = []
        for left, right in zip(self.slots, self.slots[1:]):
            latest_end = max(latest_end, left.end_ms)
            distances.append(abs(latest_end + right.start_ms - self.start_ms - self.end_ms))
        mid = 1 + distances.index(min(distances))
        groups = [self.slots[:mid], self.slots[mid:]]
        windows = _clip_windows(groups, self.start_ms, self.end_ms, opts)
        return [
            Chunk(self.index, groups[0], *windows[0], self.before, groups[1][0].local_text, 0),
            Chunk(self.index, groups[1], *windows[1], groups[0][-1].local_text, self.after, 1),
        ]

    def request(self, wav: Path, profile: AudioReviewProfile, opts: EngineOptions) -> dict:
        digest = hashlib.sha256(slice_wav_bytes(wav, self.start_ms, self.end_ms)).hexdigest()
        return self.metadata(profile, opts) | {"audio_sha256": digest}

    @property
    def unit(self):
        suffix = "" if self.half is None else f"-half-{self.half}"
        return f"chunk-{self.index:06d}{suffix}"

    def metadata(self, profile: AudioReviewProfile, opts: EngineOptions) -> dict:
        duration = self.end_ms - self.start_ms
        payload = {
            "clip_duration_sec": duration / 1000,
            "context_before": self.before,
            "segments": _make_seg_payloads(self.slots, self.start_ms, duration),
            "context_after": self.after,
        }
        generation = {
            "temperature": 0.0,
            "candidateCount": 1,
            "maxOutputTokens": opts.max_output_tokens
            if self.half is None
            else opts.half_max_output_tokens,
            "responseMimeType": "application/json",
            "responseSchema": SEGMENTS_SCHEMA,
            "thinkingConfig": {"thinkingBudget": 0},
        }
        return {
            "model": profile.model,
            "location": profile.location,
            "start_frame": int(self.start_ms * 16),
            "end_frame": int(self.end_ms * 16),
            "system": SYSTEM_PROMPT_V3_GAP
            if any(s.is_gap for s in self.slots)
            else SYSTEM_PROMPT_V2,
            "payload": payload,
            "generation": generation,
        }


def request_digest(request: dict) -> str:
    canonical = json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def plan(wav: Path, raw: V2Document, opts: EngineOptions, enable_gap_slots: bool) -> list[Chunk]:
    duration = wav_duration_ms(wav)
    raw.validate_duration(round(duration))
    vad = [r.model_dump() for r in raw.vad_regions]
    speech = []
    for row in raw.segments:
        words = [w.model_dump(include={"start_sec", "end_sec", "text"}) for w in row.words]
        offset = 0
        for group in _split_words_smart(words, vad):
            start, end = round(group[0]["start_sec"] * 1000), round(group[-1]["end_sec"] * 1000)
            if end <= start:
                raise ValueError("A Whisper word group has no representable Long90 interval")
            speech.append(
                SpeechSlot(
                    start_ms=start,
                    end_ms=end,
                    local_text=" ".join(w["text"] for w in group),
                    segment_id=str(row.segment_id),
                    word_start=offset,
                    word_end=offset + len(group),
                )
            )
            offset += len(group)
    slots = (
        insert_gap_slots(
            speech,
            round(duration),
            min_gap_ms=opts.min_gap_ms,
            max_slot_ms=max(1, min(opts.max_gap_slot_ms, _max_frames(opts.max_chunk_sec) // 16)),
        )
        if enable_gap_slots
        else speech
    )
    groups = group_segments_into_chunks(
        slots,
        target_sec=opts.target_chunk_sec,
        max_sec=opts.max_chunk_sec,
        gap_ms=opts.min_gap_ms,
        audio_end_ms=duration,
    )
    windows = _clip_windows(groups, 0, duration, opts)
    return [
        Chunk(
            i,
            group,
            *windows[i],
            groups[i - 1][-1].local_text if i else "",
            groups[i + 1][0].local_text if i + 1 < len(groups) else "",
        )
        for i, group in enumerate(groups)
    ]


class RecordedRequest(BaseModel):
    request_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    responses: list[dict[str, Any]] = Field(min_length=1, max_length=2)


class RecordedChunks(BaseModel):
    requests: list[RecordedRequest]


class Long90RecordedReviewer:
    def __init__(self, document: dict, revision: str):
        response = RecordedChunks.model_validate(document)
        self.records = {r.request_sha256: r.responses for r in response.requests}
        if len(self.records) != len(response.requests):
            raise ValueError("모의 응답의 요청 지문이 중복되었습니다.")
        self.profile = AudioReviewProfile(connection_revision=revision)
        self.opts = EngineOptions(
            target_chunk_sec=self.profile.target_chunk_seconds,
            max_chunk_sec=self.profile.max_chunk_seconds,
        )

    def resolve(self, wav: Path, chunk: Chunk):
        key = request_digest(chunk.request(wav, self.profile, self.opts))
        records = self.records.get(key, [])
        for attempt in range(1 if chunk.half is None else 2):
            rec = (
                records[attempt]
                if attempt < len(records)
                else {"parse_error": "recorded_response_missing"}
            )
            reason, texts, reasons = _resolve_response(chunk.slots, rec)
            if not reason.startswith("prompt_blocked:"):
                break
        return texts, reasons

    def review(self, wav: Path, transcript: V2Document, *, enable_gap_slots: bool) -> SlotReview:
        try:
            chunks = plan(wav, transcript, self.opts, enable_gap_slots)
        except ValueError as exc:
            raise ServiceError(
                "ENGINE_CONTRACT_INVALID", "v2 단어를 90초 검수 구간에 매핑할 수 없습니다."
            ) from exc
        groups = []
        report_progress("audio_review", 0, len(chunks))
        for chunk in chunks:
            primary_texts, primary_reasons = self.resolve(wav, chunk)
            if primary_texts is None and len(chunk.slots) >= 2:
                parts = [(half, *self.resolve(wav, half)) for half in chunk.halves(self.opts)]
            else:
                parts = [(chunk, primary_texts, primary_reasons)]
            groups.append(parts)
            report_progress("audio_review", len(groups), len(chunks))
        return assemble(groups, self.opts.min_gap_ms)


def assemble(groups, min_gap_ms):
    flat, texts, reasons, positions = [], [], [], []
    for parts in groups:
        slot_index = 0
        for part, final, fallback in parts:
            flat.extend(part.slots)
            texts.extend(final if final is not None else [slot.local_text for slot in part.slots])
            reasons.extend(fallback)
            for response_id in range(len(part.slots)):
                positions.append((part.index, slot_index, part.half, response_id))
                slot_index += 1
    notes = _realign_empty_neighbors(flat, texts, reasons, min_gap_ms)
    slots = []
    for slot, text, reason, note, (ci, i, half, rid) in zip(
        flat, texts, reasons, notes, positions, strict=True
    ):
        speech = slot if isinstance(slot, SpeechSlot) else None
        slots.append(
            ReviewedSlot(
                chunk=ci,
                slot_in_chunk=i,
                half=half,
                response_id=rid,
                segment_id=speech.segment_id if speech else None,
                word_start=speech.word_start if speech else None,
                word_end=speech.word_end if speech else None,
                start_ms=slot.start_ms,
                end_ms=slot.end_ms,
                local_text=slot.local_text,
                text=text,
                fallback_reason=reason,
                boundary_note=note,
            )
        )
    return SlotReview(slots=slots)


def template(wav: Path, raw: V2Document, enable_gap_slots: bool, include_halves: bool) -> dict:
    profile, opts = AudioReviewProfile(connection_revision="template"), EngineOptions()
    requests = []
    for primary in plan(wav, raw, opts, enable_gap_slots):
        parts = [primary]
        if include_halves and len(primary.slots) > 1:
            parts.extend(primary.halves(opts))
        for part in parts:
            request = part.request(wav, profile, opts)
            entries = [{"id": i, "text": s.local_text} for i, s in enumerate(part.slots)]
            requests.append(
                {
                    "chunk": part.index,
                    "half": part.half,
                    "request_sha256": request_digest(request),
                    "start_frame": request["start_frame"],
                    "end_frame": request["end_frame"],
                    "payload": request["payload"],
                    "responses": [{"finish_reason": "STOP", "segments": entries}],
                }
            )
    return {"format": FORMAT, "requests": requests}


def main():
    parser = argparse.ArgumentParser(
        description="정규화 WAV와 v2 원본으로 오프라인 90초 검수 응답 양식 생성"
    )
    parser.add_argument("wav", type=Path)
    parser.add_argument(
        "transcription", type=Path, help="v2 원본 또는 GET /transcription-v2 응답 JSON"
    )
    parser.add_argument("out", type=Path)
    parser.add_argument("--enable-gap-slots", action="store_true", help="원거리 녹음의 공백 검수")
    parser.add_argument("--include-halves", action="store_true", help="반분할 재시도용 응답도 포함")
    args = parser.parse_args()
    data = json.loads(args.transcription.read_bytes())
    raw = V2Document.model_validate(data.get("transcription", data))
    response = template(args.wav, raw, args.enable_gap_slots, args.include_halves)
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(response, stream, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
