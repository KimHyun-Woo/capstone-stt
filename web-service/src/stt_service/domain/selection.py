"""Choose which local segments to send to the cloud STT.

Two swappable parts, each picked by name in SelectionConfig:

- scorer:   segment -> risk score (higher = more likely wrong)
- selector: scored segments + budget -> segments to send

To try a new method, add a function to SCORERS or SELECTORS and change the
config name. Nothing else in the pipeline needs to change.
"""

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .results import Segment

UNIT_MS = 15_000  # CLOVA bills in 15-second units.

ScorerName = Literal["nll", "nll_llm"]
SelectorName = Literal["segment_top"]


class SelectionConfig(BaseModel):
    """Selection policy. Change these names/values to switch methods."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    scorer: ScorerName = "nll"
    selector: SelectorName = "segment_top"
    # Weight of the LLM risk relative to the NLL term (offline 5s AP: Gemini best near 3).
    llm_weight: float = Field(default=3.0, ge=0, allow_inf_nan=False)


@dataclass(frozen=True)
class ScoredSegment:
    segment_id: str
    start_ms: int
    end_ms: int
    score: float
    used_llm: bool

    @property
    def units(self) -> int:
        return billable_units(self.end_ms - self.start_ms)


def billable_units(duration_ms: int) -> int:
    return max(1, math.ceil(duration_ms / UNIT_MS))


# ---------- scorers ----------


def _char_count(text: str) -> int:
    return sum(1 for ch in text if not ch.isspace())


def _nll_term(segment: Segment) -> float:
    """Per-character uncertainty 1 - exp(-NLL). Missing NLL counts as 0 (not suspicious)."""
    c = segment.confidence
    if c is None or c.kind != "whisper_mean_token_nll":
        return 0.0
    return 1.0 - math.exp(-max(0.0, c.value))


def _llm_char_risk(segment: Segment) -> list[float] | None:
    """Risk per character of local_text (max of overlapping spans); None if no assessment."""
    assessment = segment.llm_assessment
    if assessment is None:
        return None
    text = segment.local_text
    risk = [0.0] * len(text)
    for span in assessment.spans:
        start, end = max(0, span.start_char), min(len(text), span.end_char)
        for i in range(start, end):
            risk[i] = max(risk[i], span.risk_score)
    return risk


def score_nll(segment: Segment, config: SelectionConfig) -> ScoredSegment:
    score = _char_count(segment.local_text) * _nll_term(segment)
    return ScoredSegment(segment.segment_id, segment.start_ms, segment.end_ms, score, False)


def score_nll_llm(segment: Segment, config: SelectionConfig) -> ScoredSegment:
    """Σ over non-space chars of (1 - exp(-NLL)) + λ × risk.

    Same shape as the experiment (Σ chars × (1-exp(-NLL) + λ × risk/3)), with the
    service's 0~1 risk standing in for risk/3. Falls back to NLL only when the
    segment has no LLM assessment (e.g. the LLM failed).
    """
    risk = _llm_char_risk(segment)
    if risk is None:
        return score_nll(segment, config)
    u = _nll_term(segment)
    score = sum(
        u + config.llm_weight * r
        for ch, r in zip(segment.local_text, risk)
        if not ch.isspace()
    )
    return ScoredSegment(segment.segment_id, segment.start_ms, segment.end_ms, score, True)


Scorer = Callable[[Segment, SelectionConfig], ScoredSegment]
SCORERS: dict[str, Scorer] = {"nll": score_nll, "nll_llm": score_nll_llm}


# ---------- selectors ----------


def select_segment_top(scored: Sequence[ScoredSegment], budget_units: int) -> list[ScoredSegment]:
    """Highest score first; skip a segment if it no longer fits the budget."""
    chosen, used = [], 0
    for item in sorted(scored, key=lambda s: (-s.score, s.start_ms)):
        if item.score <= 0:
            break
        if used + item.units <= budget_units:
            chosen.append(item)
            used += item.units
    return sorted(chosen, key=lambda s: s.start_ms)


Selector = Callable[[Sequence[ScoredSegment], int], list[ScoredSegment]]
SELECTORS: dict[str, Selector] = {"segment_top": select_segment_top}


# ---------- entry point ----------


def select_segments(
    segments: Sequence[Segment], budget_units: int, config: SelectionConfig | None = None
) -> list[ScoredSegment]:
    """Score every segment, then pick the ones to re-transcribe within budget_units."""
    config = config or SelectionConfig()
    if budget_units <= 0 or not segments:
        return []
    scorer, selector = SCORERS[config.scorer], SELECTORS[config.selector]
    return selector([scorer(s, config) for s in segments], budget_units)
