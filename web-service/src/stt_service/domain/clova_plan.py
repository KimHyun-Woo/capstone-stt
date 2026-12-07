import statistics
from collections.abc import Mapping, Sequence
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .clova import CLOVA_UNIT_MS, ClovaTarget, clova_target_range
from .clova_batch import BatchClip, plan_clips
from .models import (
    CURRENT_CLOVA_SELECTION,
    LEGACY_CLOVA_SELECTION,
    ClovaSelectionPolicy,
    estimated_budget_units,
)
from .results import PipelineResult, ResidentProvenance, Segment
from .selection import SCORERS, ScoredSegment, SelectionConfig, WordScore, select_segments
from .transcript_v2 import V2Region

MIN_DENSITY_SPEECH_SEC = 3.0
MIN_DENSITY_SEGMENTS = 3
LOW_DENSITY_RATIO = 0.85
LOW_DENSITY_WEIGHT = 0.50
UNTRANSCRIBED_GAP_VAD_SEC = 2.0
GAP_ADJACENCY_BONUS = 20.0


class ClovaPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    baseline: PipelineResult
    connection_version: UUID
    allowed_units: int = Field(ge=0, strict=True)
    targets: list[ClovaTarget]
    selection_policy: ClovaSelectionPolicy = LEGACY_CLOVA_SELECTION
    transfer_mode: Literal["individual", "concatenated"] = "individual"
    # Stored in the selection checkpoint before the first upload.
    clips: list[BatchClip] | None = None

    def requests(self):
        clips = self.clips if self.clips is not None else self.expected_clips()
        by_id = {target.segment_id: target for target in self.targets}
        for clip in clips:
            members = [by_id[p.segment_id] for p in clip.pieces]
            yield members[0].window_id, clip, members

    def expected_clips(self):
        return plan_clips(
            self.transfer_mode, [s.segment_id for s in self.baseline.segments], self.targets, ()
        )

    @model_validator(mode="after")
    def validate_selection(self):
        if self.targets != choose_targets(self.baseline, self.allowed_units, self.selection_policy):
            raise ValueError("CLOVA targets differ from the saved baseline")
        if self.clips is not None or self.transfer_mode != "individual":
            if self.clips != self.expected_clips():
                raise ValueError("CLOVA clip timeline differs from selection")
        return self

    def validate_settings(self, settings):
        if (
            settings.clova_selection_policy != self.selection_policy
            or settings.clova_transfer_mode != self.transfer_mode
            or not settings.clova_connection_version
            or str(self.connection_version) != settings.clova_connection_version
            or self.allowed_units
            != estimated_budget_units(
                self.baseline.duration_ms, settings.budget_ratio, CLOVA_UNIT_MS
            )
            or (self.allowed_units > 0 and not settings.clova_audio_confirmed)
        ):
            raise ValueError("CLOVA selection differs from the accepted job")


def _speech_overlap_sec(
    vad_regions: Sequence[V2Region], start_ms: int, end_ms: int
) -> float:
    if end_ms <= start_ms or not vad_regions:
        return 0.0
    start_sec, end_sec = start_ms / 1000.0, end_ms / 1000.0
    total = 0.0
    for region in vad_regions:
        if region.end_sec > start_sec and region.start_sec < end_sec:
            total += min(region.end_sec, end_sec) - max(region.start_sec, start_sec)
    return total


def _select_density_targets(
    segments: Sequence[Segment],
    budget_units: int,
    config: SelectionConfig,
    words: Mapping[str, Sequence[WordScore]],
    vad_regions: Sequence[V2Region],
    duration_ms: int,
) -> list[ScoredSegment]:
    if budget_units <= 0 or not segments:
        return []
    scorer = SCORERS[config.scorer]
    scored = [scorer(segment, config, words.get(segment.segment_id)) for segment in segments]

    density_bonus: dict[str, float] = {}
    gap_touched: set[str] = set()
    if vad_regions:
        speech_stats = [
            (
                segment.segment_id,
                _speech_overlap_sec(vad_regions, segment.start_ms, segment.end_ms),
                sum(1 for ch in segment.local_text if ch.isalnum()),
            )
            for segment in segments
        ]
        densities = [
            chars / vad_sec
            for _, vad_sec, chars in speech_stats
            if vad_sec >= MIN_DENSITY_SPEECH_SEC
        ]
        if len(densities) >= MIN_DENSITY_SEGMENTS:
            median_density = statistics.median(densities)
            if median_density > 0:
                for segment_id, vad_sec, chars in speech_stats:
                    if (
                        vad_sec >= MIN_DENSITY_SPEECH_SEC
                        and (chars / vad_sec) < LOW_DENSITY_RATIO * median_density
                    ):
                        deficit = max(0.0, median_density * vad_sec - chars)
                        density_bonus[segment_id] = LOW_DENSITY_WEIGHT * deficit

        previous_end = 0
        previous_id: str | None = None
        for segment in segments:
            if segment.start_ms > previous_end and (
                _speech_overlap_sec(vad_regions, previous_end, segment.start_ms)
                >= UNTRANSCRIBED_GAP_VAD_SEC
            ):
                gap_touched.add(segment.segment_id)
                if previous_id is not None:
                    gap_touched.add(previous_id)
            if segment.end_ms >= previous_end:
                previous_end = segment.end_ms
                previous_id = segment.segment_id
        if (
            previous_id is not None
            and duration_ms > previous_end
            and _speech_overlap_sec(vad_regions, previous_end, duration_ms)
            >= UNTRANSCRIBED_GAP_VAD_SEC
        ):
            gap_touched.add(previous_id)

    ranked = []
    for item in scored:
        total_risk = item.score + density_bonus.get(item.segment_id, 0.0)
        priority = (total_risk / item.units) + (
            GAP_ADJACENCY_BONUS if item.segment_id in gap_touched else 0.0
        )
        ranked.append((priority, item))

    chosen: list[ScoredSegment] = []
    used = 0
    for priority, item in sorted(ranked, key=lambda pair: (-pair[0], pair[1].start_ms)):
        if priority <= 0:
            break
        if used + item.units <= budget_units:
            chosen.append(item)
            used += item.units
    return sorted(chosen, key=lambda item: item.start_ms)


def choose_targets(
    baseline: PipelineResult,
    units: int,
    selection_policy: ClovaSelectionPolicy = CURRENT_CLOVA_SELECTION,
) -> list[ClovaTarget]:
    transcript = baseline.transcription_v2
    if isinstance(baseline.local_engine, ResidentProvenance):
        transcript = baseline.local_engine.transcript
    if transcript is None or baseline.clova or baseline.warnings:
        raise ValueError("CLOVA selection requires a completed persistent baseline")
    if not units:
        return []
    words = {
        str(segment.segment_id): [WordScore(word.text, word.nll) for word in segment.words]
        for segment in transcript.segments
    }
    raw_by_id = {str(segment.segment_id): segment for segment in transcript.segments}
    eligible = []
    for segment in baseline.segments:
        raw = raw_by_id.get(segment.segment_id)
        raw_start = raw.words[0].start_sec if raw and raw.words else None
        raw_end = raw.words[-1].end_sec if raw and raw.words else None
        bounds = clova_target_range(
            segment.start_ms,
            segment.end_ms,
            raw_start,
            raw_end,
            policy=selection_policy,
            duration_ms=baseline.duration_ms,
        )
        if bounds is not None:
            eligible.append(segment.model_copy(update={"start_ms": bounds[0], "end_ms": bounds[1]}))
    policy = SelectionConfig(scorer="nll_word_llm" if baseline.llm else "nll_word")
    if selection_policy == CURRENT_CLOVA_SELECTION:
        vad_regions = baseline.transcription_v2.vad_regions if baseline.transcription_v2 else ()
        selected = _select_density_targets(
            eligible, units, policy, words, vad_regions, baseline.duration_ms
        )
    else:
        selected = select_segments(eligible, units, policy, words)
    return [
        ClovaTarget(
            window_id=f"w{index:04d}",
            segment_id=item.segment_id,
            start_ms=item.start_ms,
            end_ms=item.end_ms,
        )
        for index, item in enumerate(selected, 1)
    ]
