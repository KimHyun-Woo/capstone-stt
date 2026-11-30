from uuid import uuid4

from stt_service.domain.clova_plan import choose_targets
from stt_service.domain.models import CURRENT_CLOVA_SELECTION, SAMPLE_CLOVA_SELECTION
from stt_service.domain.results import (
    V2_RESULT_VERSION,
    Cost,
    LocalProvenance,
    Metrics,
    PipelineResult,
    Segment,
)
from stt_service.domain.transcript_v2 import (
    V2Document,
    V2Region,
    V2Segment,
    V2Token,
    V2Word,
)


def _v2_baseline(specs, *, vad_regions=(), duration_ms=60_000) -> PipelineResult:
    """Build a minimal valid v2 PipelineResult from (sid, start_s, end_s, text, nll) tuples."""
    v2_segments = [
        V2Segment(
            segment_id=int(sid),
            tokens=[V2Token(token_id=1, nll=nll)],
            words=[
                V2Word(
                    text=text,
                    start_sec=start_s,
                    end_sec=end_s,
                    token_indices=[0],
                    nll=nll,
                )
            ],
        )
        for sid, start_s, end_s, text, nll in specs
    ]
    doc = V2Document(
        vad_regions=[V2Region(start_sec=a, end_sec=b) for a, b in vad_regions],
        segments=v2_segments,
    )
    segments = [Segment.model_validate(s) for s in doc.web_segments(duration_ms)]
    return PipelineResult(
        schema_version=V2_RESULT_VERSION,
        job_id=uuid4(),
        pipeline_mode="local",
        settings_revision=1,
        duration_ms=duration_ms,
        outcome="success",
        producer="v2-local-pipeline-v1",
        local_engine=LocalProvenance(
            request_id=uuid4(),
            model_version="whisper-large-v3-turbo",
            config_version="0.2.0rc2",
            engine_revision="a" * 64,
            source_duration_ms=duration_ms,
            normalized_duration_ms=duration_ms,
            package_version="0.2.0rc2",
            code_revision="b" * 64,
            assets_revision="c" * 64,
        ),
        transcription_v2=doc,
        segments=segments,
        windows=[],
        metrics=Metrics(retranscription_ratio=0, successful_retranscription_ratio=0),
        cost=Cost(kind="unavailable", estimated_billable_seconds=0),
    )


def test_density_v4_prefers_per_unit_efficiency_while_v3_keeps_raw_total():
    # Segment 1 is 16s (2 units) with 20 chars -> raw score > each 10s segment (1 unit, 14 chars),
    # but per-unit score of each 10s segment (14/1) beats the 16s segment (20/2 = 10).
    baseline = _v2_baseline(
        [
            ("1", 0.0, 16.0, "가" * 20, 1.0),
            ("2", 16.0, 26.0, "나" * 14, 1.0),
            ("3", 26.0, 36.0, "다" * 14, 1.0),
        ],
        duration_ms=40_000,
    )
    v3_ids = [t.segment_id for t in choose_targets(baseline, 2, SAMPLE_CLOVA_SELECTION)]
    v4_ids = [t.segment_id for t in choose_targets(baseline, 2, CURRENT_CLOVA_SELECTION)]
    assert v3_ids == ["1"]
    assert v4_ids == ["2", "3"]


def test_density_v4_promotes_low_density_omission_segment():
    # Four 10s segments with 10s VAD speech each:
    # Segments 1, 2, 4 have 60 chars (6.0 chars/s); segment 3 only has 18 chars (1.8 chars/s,
    # heavy omission!) despite very low NLL.
    baseline = _v2_baseline(
        [
            ("1", 0.0, 10.0, "가" * 60, 0.25),
            ("2", 10.0, 20.0, "나" * 60, 0.10),
            ("3", 20.0, 30.0, "다" * 18, 0.05),
            ("4", 30.0, 40.0, "라" * 60, 0.10),
        ],
        vad_regions=[(0.0, 40.0)],
        duration_ms=40_000,
    )
    v3_ids = [t.segment_id for t in choose_targets(baseline, 1, SAMPLE_CLOVA_SELECTION)]
    v4_ids = [t.segment_id for t in choose_targets(baseline, 1, CURRENT_CLOVA_SELECTION)]
    assert v3_ids == ["1"]
    assert v4_ids == ["3"]


def test_density_v4_boosts_segments_touching_untranscribed_vad_gap():
    # Untranscribed 7s VAD speech gap between seg 1 (0-10s) and seg 2 (19-29s).
    # Seg 3 (29-39s) has higher NLL but is not adjacent to the untranscribed gap.
    baseline = _v2_baseline(
        [
            ("1", 0.0, 10.0, "가" * 50, 0.05),
            ("2", 19.0, 29.0, "나" * 50, 0.05),
            ("3", 29.0, 39.0, "다" * 50, 0.40),
        ],
        vad_regions=[(0.0, 10.0), (11.0, 18.0), (19.0, 39.0)],
        duration_ms=40_000,
    )
    v4_ids = [t.segment_id for t in choose_targets(baseline, 2, CURRENT_CLOVA_SELECTION)]
    assert v4_ids == ["1", "2"]

    # If the gap has < 2.0s of VAD speech, no gap adjacency bonus is applied.
    small_gap = _v2_baseline(
        [
            ("1", 0.0, 10.0, "가" * 50, 0.05),
            ("2", 19.0, 29.0, "나" * 50, 0.05),
            ("3", 29.0, 39.0, "다" * 50, 0.40),
        ],
        vad_regions=[(0.0, 10.0), (12.0, 13.5), (19.0, 39.0)],
        duration_ms=40_000,
    )
    small_gap_ids = [t.segment_id for t in choose_targets(small_gap, 1, CURRENT_CLOVA_SELECTION)]
    assert small_gap_ids == ["3"]


def test_density_v4_skips_zero_risk_segments_and_handles_empty_vad():
    baseline = _v2_baseline(
        [
            ("1", 0.0, 5.0, "가나다", 0.0),
            ("2", 5.0, 10.0, "라마바", 0.5),
        ],
        vad_regions=[],
        duration_ms=15_000,
    )
    assert [t.segment_id for t in choose_targets(baseline, 2, CURRENT_CLOVA_SELECTION)] == ["2"]
