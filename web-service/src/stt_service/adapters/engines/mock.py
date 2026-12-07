from stt_service.domain.models import ErrorInfo, ServiceError, mock_allowed_units
from stt_service.domain.results import (
    Confidence,
    Cost,
    Metrics,
    PipelineContext,
    PipelineResult,
    Segment,
    TimelinePiece,
    Window,
)
from stt_service.domain.timing import timed


class MockPipeline:
    def __init__(
        self, *, failed_windows: frozenset[str] = frozenset(), fail_stage: str | None = None
    ):
        # Test injection only; no failure switches in the HTTP API or CLI.
        self.failed_windows = failed_windows
        self.fail_stage = fail_stage

    @timed("mock_pipeline")
    def process(self, context: PipelineContext) -> PipelineResult:
        if self.fail_stage == "transcribe":
            raise ServiceError("TRANSCRIPTION_FAILED", "모의 로컬 전사에 실패했습니다.")
        segments = []
        for i in range(min(4, (context.duration_ms + 14999) // 15000)):
            text = f"모의 전사 {i + 1}번 구간입니다."
            segments.append(
                Segment(
                    segment_id=f"s{i + 1:04d}",
                    start_ms=i * 15000,
                    end_ms=min(context.duration_ms, (i + 1) * 15000),
                    original_text=text,
                    local_text=text,
                    text=text,
                    retranscribed_text=None,
                    source="local",
                    confidence=Confidence(
                        kind="mock_uncertainty", value=0.5, higher_is_better=False
                    ),
                    error=None,
                )
            )
        if self.fail_stage == "selection":
            raise ServiceError("SELECTION_FAILED", "모의 구간 판별에 실패했습니다.")
        limit = mock_allowed_units(context.duration_ms, context.settings.budget_ratio)
        selected = [i for i in (1, 3, 0, 2) if i < len(segments)][:limit]
        windows = []
        failed = sent_ms = successful_ms = 0
        for number, index in enumerate(selected, 1):
            segment = segments[index]
            window_id = f"w{number:04d}"
            error = (
                ErrorInfo(
                    code="RETRANSCRIPTION_FAILED",
                    message="모의 재전사 실패로 로컬 결과를 유지했습니다.",
                    retryable=False,
                )
                if window_id in self.failed_windows
                else None
            )
            segment.error = error
            segment.source = "retranscription_failed" if error else "retranscribed"
            if not error:
                segment.retranscribed_text = f"모의 재전사 {index + 1}번 구간입니다."
                segment.text = segment.retranscribed_text
            duration = segment.end_ms - segment.start_ms
            windows.append(
                Window(
                    window_id=window_id,
                    target_segment_ids=[segment.segment_id],
                    clip_duration_ms=duration,
                    timeline=[
                        TimelinePiece(
                            clip_start_ms=0,
                            clip_end_ms=duration,
                            source_start_ms=segment.start_ms,
                            source_end_ms=segment.end_ms,
                        )
                    ],
                    status="failed" if error else "success",
                    error=error,
                )
            )
            sent_ms += duration
            successful_ms += 0 if error else duration
            failed += int(error is not None)
        if self.fail_stage == "merge":
            raise ServiceError("MERGE_FAILED", "모의 최종 병합에 실패했습니다.")
        return PipelineResult(
            job_id=context.job_id,
            settings_revision=context.settings_revision,
            duration_ms=context.duration_ms,
            outcome="partial_success" if failed else "success",
            segments=segments,
            windows=windows,
            metrics=Metrics(
                attempted_window_count=len(windows),
                failed_window_count=failed,
                retranscription_ratio=sent_ms / context.duration_ms,
                successful_retranscription_ratio=successful_ms / context.duration_ms,
            ),
            cost=Cost(estimated_billable_seconds=15 * len(windows)),
        )
