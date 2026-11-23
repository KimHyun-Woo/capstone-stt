import math

import pytest

from stt_service.domain.llm import RiskAssessment, RiskSpan
from stt_service.domain.results import Confidence, Segment
from stt_service.domain.selection import (
    SCORERS,
    SELECTORS,
    SelectionConfig,
    billable_units,
    select_segments,
)


def seg(sid, start, end, text, nll=None, spans=None):
    return Segment(
        segment_id=sid,
        start_ms=start,
        end_ms=end,
        original_text=text,
        local_text=text,
        retranscribed_text=None,
        text=text,
        source="local",
        confidence=None
        if nll is None
        else Confidence(kind="whisper_mean_token_nll", value=nll, higher_is_better=False),
        error=None,
        llm_assessment=None
        if spans is None
        else RiskAssessment(
            segment_id=sid,
            spans=[
                RiskSpan(start_char=a, end_char=b, risk_score=r, reasons=["test"])
                for a, b, r in spans
            ],
        ),
    )


def test_names_are_registered():
    assert set(SCORERS) == {"nll", "nll_llm", "nll_word", "nll_word_llm"}
    assert set(SELECTORS) == {"segment_top"}
    with pytest.raises(ValueError):
        SelectionConfig(scorer="unknown")


@pytest.mark.parametrize("ms,units", [(1, 1), (15000, 1), (15001, 2), (30000, 2)])
def test_billable_units(ms, units):
    assert billable_units(ms) == units


def test_nll_score_counts_non_space_chars():
    s = seg("a", 0, 5000, "가 나다", nll=1.0)
    scored = SCORERS["nll"](s, SelectionConfig())
    assert scored.score == pytest.approx(3 * (1 - math.exp(-1.0)))
    assert not scored.used_llm


def test_missing_nll_is_zero():
    assert SCORERS["nll"](seg("a", 0, 5000, "가나"), SelectionConfig()).score == 0


def test_llm_adds_weighted_risk_on_covered_chars_only():
    # "가나 다라": spans cover "나" (risk 0.5) and "다라" (risk 1.0); space never counts.
    s = seg("a", 0, 5000, "가나 다라", nll=0.0, spans=[(1, 2, 0.5), (3, 5, 1.0)])
    scored = SCORERS["nll_llm"](s, SelectionConfig(scorer="nll_llm", llm_weight=3))
    assert scored.score == pytest.approx(3 * 0.5 + 3 * 1.0 * 2)
    assert scored.used_llm


def test_overlapping_spans_use_max_not_sum():
    s = seg("a", 0, 5000, "가나", nll=0.0, spans=[(0, 2, 0.2), (0, 1, 0.9)])
    scored = SCORERS["nll_llm"](s, SelectionConfig(scorer="nll_llm", llm_weight=1))
    assert scored.score == pytest.approx(0.9 + 0.2)


def test_llm_scorer_falls_back_to_nll_without_assessment():
    s = seg("a", 0, 5000, "가나", nll=1.0)
    config = SelectionConfig(scorer="nll_llm")
    assert SCORERS["nll_llm"](s, config) == SCORERS["nll"](s, config)


def test_empty_span_list_means_no_extra_risk():
    s = seg("a", 0, 5000, "가나", nll=1.0, spans=[])
    config = SelectionConfig(scorer="nll_llm")
    scored = SCORERS["nll_llm"](s, config)
    assert scored.used_llm
    assert scored.score == pytest.approx(SCORERS["nll"](s, config).score)


def test_top_selection_respects_budget_and_returns_time_order():
    segments = [
        seg("s1", 0, 10000, "가나다", nll=0.1),
        seg("s2", 10000, 20000, "가나다", nll=2.0),
        seg("s3", 20000, 30000, "가나다", nll=1.0),
        seg("s4", 30000, 40000, "가나다", nll=3.0),
    ]
    chosen = select_segments(segments, budget_units=2)
    assert [c.segment_id for c in chosen] == ["s2", "s4"]


def test_long_segment_skipped_when_it_no_longer_fits():
    segments = [
        seg("long", 0, 20000, "가" * 30, nll=2.0),  # 2 units, highest score
        seg("short", 20000, 30000, "가", nll=2.0),  # 1 unit
    ]
    assert [c.segment_id for c in select_segments(segments, 1)] == ["short"]
    assert [c.segment_id for c in select_segments(segments, 3)] == ["long", "short"]


def test_zero_budget_and_zero_scores_select_nothing():
    segments = [seg("s1", 0, 5000, "가", nll=1.0), seg("s2", 5000, 9000, "나")]
    assert select_segments(segments, 0) == []
    assert [c.segment_id for c in select_segments(segments, 5)] == ["s1"]


def test_llm_changes_the_choice():
    segments = [
        seg("calm", 0, 5000, "가나다라", nll=0.5),
        seg("flagged", 5000, 10000, "가나다라", nll=0.1, spans=[(0, 4, 0.8)]),
    ]
    assert [c.segment_id for c in select_segments(segments, 1)] == ["calm"]
    config = SelectionConfig(scorer="nll_llm")
    assert [c.segment_id for c in select_segments(segments, 1, config)] == ["flagged"]
