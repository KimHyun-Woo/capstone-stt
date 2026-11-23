"""Choose which local segments to send to the cloud STT.

Two swappable parts, each picked by name in SelectionConfig:

- scorer:   segment -> risk score (higher = more likely wrong)
- selector: scored segments + budget -> segments to send

To try a new method, add a function to SCORERS or SELECTORS and change the
config name. Nothing else in the pipeline needs to change.
"""

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .results import Segment

UNIT_MS = 15_000  # CLOVA bills in 15-second units.

ScorerName = Literal["nll", "nll_llm", "nll_word", "nll_word_llm"]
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


@dataclass(frozen=True)
class WordScore:
    """One word-level unit from the local STT (서우 v2 output: words[].text, words[].nll)."""

    text: str
    nll: float


def _char_count(text: str) -> int:
    return sum(1 for ch in text if not ch.isspace())


def _uncertainty(nll: float) -> float:
    return 1.0 - math.exp(-max(0.0, nll))


def _nll_term(segment: Segment) -> float:
    """Per-character uncertainty 1 - exp(-NLL). Missing NLL counts as 0 (not suspicious)."""
    c = segment.confidence
    if c is None or c.kind != "whisper_mean_token_nll":
        return 0.0
    return _uncertainty(c.value)


def _char_uncertainty(segment: Segment, words: Sequence[WordScore] | None) -> list[float]:
    """Uncertainty per character of local_text.

    With words: each word's own NLL, matched to local_text in order (words are
    joined with spaces). Without words, or if they do not line up with the text:
    the segment's mean NLL for every character.
    """
    text = segment.local_text
    if words:
        values, cursor = [0.0] * len(text), 0
        for word in words:
            at = text.find(word.text, cursor)
            if at < 0:
                break
            u = _uncertainty(word.nll)
            for i in range(at, at + len(word.text)):
                values[i] = u
            cursor = at + len(word.text)
        else:
            return values
    return [_nll_term(segment)] * len(text)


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


def _score(segment, config, words, *, use_llm: bool) -> ScoredSegment:
    """Σ over non-space chars of (1 - exp(-NLL)) [+ λ × LLM risk].

    Same shape as the experiment (Σ chars × (1-exp(-NLL) + λ × risk/3)), with the
    service's 0~1 risk standing in for risk/3. Without an LLM assessment (e.g. the
    LLM failed) the LLM term is simply left out.
    """
    u = _char_uncertainty(segment, words)
    risk = _llm_char_risk(segment) if use_llm else None
    if risk is None:
        risk = [0.0] * len(u)
    score = sum(
        ui + config.llm_weight * ri
        for ch, ui, ri in zip(segment.local_text, u, risk)
        if not ch.isspace()
    )
    used = use_llm and segment.llm_assessment is not None
    return ScoredSegment(segment.segment_id, segment.start_ms, segment.end_ms, score, used)


def score_nll(segment: Segment, config: SelectionConfig, words=None) -> ScoredSegment:
    """Segment mean NLL only (web service v1 output has no word NLL)."""
    return _score(segment, config, None, use_llm=False)


def score_nll_llm(segment: Segment, config: SelectionConfig, words=None) -> ScoredSegment:
    return _score(segment, config, None, use_llm=True)


def score_nll_word(segment: Segment, config: SelectionConfig, words=None) -> ScoredSegment:
    """Each word's own NLL (서우 v2 output); falls back to segment mean without words."""
    return _score(segment, config, words, use_llm=False)


def score_nll_word_llm(segment: Segment, config: SelectionConfig, words=None) -> ScoredSegment:
    return _score(segment, config, words, use_llm=True)


Scorer = Callable[..., ScoredSegment]
SCORERS: dict[str, Scorer] = {
    "nll": score_nll,
    "nll_llm": score_nll_llm,
    "nll_word": score_nll_word,
    "nll_word_llm": score_nll_word_llm,
}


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
    segments: Sequence[Segment],
    budget_units: int,
    config: SelectionConfig | None = None,
    words: Mapping[str, Sequence[WordScore]] | None = None,
) -> list[ScoredSegment]:
    """Score every segment, then pick the ones to re-transcribe within budget_units.

    words: optional word-level NLL per segment_id (used by the nll_word scorers).
    """
    config = config or SelectionConfig()
    if budget_units <= 0 or not segments:
        return []
    scorer, selector = SCORERS[config.scorer], SELECTORS[config.selector]
    words = words or {}
    scored = [scorer(s, config, words.get(s.segment_id)) for s in segments]
    return selector(scored, budget_units)
