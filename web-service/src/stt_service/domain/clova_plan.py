from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .clova import CLOVA_UNIT_MS, ClovaTarget, ClovaWindow, clova_target_range
from .models import ErrorInfo, estimated_budget_units
from .results import PipelineResult, ResidentProvenance
from .selection import SelectionConfig, WordScore, select_segments


class ClovaPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    baseline: PipelineResult
    connection_version: UUID
    allowed_units: int = Field(ge=0, strict=True)
    targets: list[ClovaTarget]

    @model_validator(mode="after")
    def validate_selection(self):
        if self.targets != choose_targets(self.baseline, self.allowed_units):
            raise ValueError("CLOVA targets differ from the saved baseline")
        return self

    def validate_settings(self, settings):
        if (
            not settings.clova_connection_version
            or str(self.connection_version) != settings.clova_connection_version
            or self.allowed_units
            != estimated_budget_units(
                self.baseline.duration_ms, settings.budget_ratio, CLOVA_UNIT_MS
            )
            or (self.allowed_units > 0 and not settings.clova_audio_confirmed)
        ):
            raise ValueError("CLOVA selection differs from the accepted job")


def choose_targets(baseline: PipelineResult, units: int) -> list[ClovaTarget]:
    transcript = baseline.transcription_v2
    if isinstance(baseline.local_engine, ResidentProvenance):
        transcript = baseline.local_engine.transcript
    if transcript is None or baseline.clova or baseline.warnings:
        raise ValueError("Single-segment CLOVA requires a completed persistent baseline")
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
        bounds = clova_target_range(segment.start_ms, segment.end_ms, raw_start, raw_end)
        if bounds is not None:
            eligible.append(
                segment.model_copy(update={"start_ms": bounds[0], "end_ms": bounds[1]})
            )
    policy = SelectionConfig(scorer="nll_word_llm" if baseline.llm else "nll_word")
    return [
        ClovaTarget(
            window_id=f"w{index:04d}",
            segment_id=item.segment_id,
            start_ms=item.start_ms,
            end_ms=item.end_ms,
        )
        for index, item in enumerate(select_segments(eligible, units, policy, words), 1)
    ]


def unconfirmed_window(attempt):
    return ClovaWindow(
        target=attempt.target,
        state="unconfirmed",
        attempt=attempt,
        error=ErrorInfo(
            code="CLOVA_UNCONFIRMED",
            message="CLOVA 응답을 확인하지 못했습니다. 같은 구간은 다시 전송하지 않습니다.",
            retryable=False,
        ),
    )
