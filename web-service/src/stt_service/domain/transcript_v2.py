"""Web-side validation of STTP output contract v1.1; no inference dependencies."""

import math

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .quality import QualityReport, speech_quality_report


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class V2Region(StrictModel):
    start_sec: float = Field(ge=0, allow_inf_nan=False)
    end_sec: float = Field(gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def interval(self):
        if self.start_sec >= self.end_sec:
            raise ValueError("Invalid v2 interval")
        return self


class V2Token(StrictModel):
    token_id: int = Field(ge=0)
    nll: float = Field(ge=0, allow_inf_nan=False)


class V2Word(V2Region):
    text: str = Field(min_length=1)
    token_indices: list[int] = Field(min_length=1)
    nll: float = Field(ge=0, allow_inf_nan=False)


class V2Segment(StrictModel):
    segment_id: int = Field(ge=1)
    tokens: list[V2Token]
    words: list[V2Word] = Field(min_length=1)

    @model_validator(mode="after")
    def references(self):
        for word in self.words:
            refs = word.token_indices
            if (
                word.text != word.text.strip()
                or not word.text.strip()
                or refs != sorted(set(refs))
                or refs[0] < 0
                or refs[-1] >= len(self.tokens)
            ):
                raise ValueError("Invalid v2 word text/token references")
            mean = math.fsum(self.tokens[i].nll for i in refs) / len(refs)
            if not math.isclose(mean, word.nll, rel_tol=1e-7, abs_tol=1e-8):
                raise ValueError("V2 word NLL differs from referenced tokens")
        return self


class V2Document(StrictModel):
    vad_regions: list[V2Region]
    segments: list[V2Segment]

    @model_validator(mode="after")
    def ordered(self):
        ids = [s.segment_id for s in self.segments]
        if ids != sorted(set(ids)):
            raise ValueError("Invalid v2 segment identities/order")
        for intervals in (self.vad_regions, [w for s in self.segments for w in s.words]):
            previous = 0.0
            for interval in intervals:
                if interval.start_sec < previous:
                    raise ValueError("Overlapping/out-of-order v2 intervals")
                previous = interval.end_sec
        return self

    def validate_duration(self, duration_ms: int) -> None:
        # The web duration is rounded to ms; preserve the engine's sample-precise seconds.
        end = duration_ms / 1000 + 0.0005
        if any(r.end_sec > end for r in self.vad_regions) or any(
            w.end_sec > end for s in self.segments for w in s.words
        ):
            raise ValueError("V2 interval outside normalized audio")

    def quality_report(self, duration_ms: int) -> QualityReport:
        """VAD 말소리와 단어 시각으로 로컬 전사 품질을 판정한다 (STT_FC_ENG_05)."""
        self.validate_duration(duration_ms)
        return speech_quality_report(
            [(r.start_sec, r.end_sec) for r in self.vad_regions],
            [(w.start_sec, w.end_sec) for s in self.segments for w in s.words],
            duration_ms / 1000,
        )

    def web_segments(self, duration_ms: int) -> list[dict]:
        """Projection v1: stable IDs, space-joined text, outward-rounded ms.

        review=None deliberately means no v1 review policy was run. It does
        not claim that a segment is safe. LLM risk assessment is independent.
        """
        self.validate_duration(duration_ms)
        result = []
        for segment in self.segments:
            if not segment.words:
                continue
            text = " ".join(w.text for w in segment.words)
            refs = sorted({i for w in segment.words for i in w.token_indices})
            mean = math.fsum(segment.tokens[i].nll for i in refs) / len(refs)
            start = min(math.floor(segment.words[0].start_sec * 1000), duration_ms - 1)
            end = min(duration_ms, max(start + 1, math.ceil(segment.words[-1].end_sec * 1000)))
            result.append(
                dict(
                    segment_id=str(segment.segment_id),
                    start_ms=start,
                    end_ms=end,
                    original_text=text,
                    local_text=text,
                    text=text,
                    source="local",
                    retranscribed_text=None,
                    review=None,
                    error=None,
                    confidence=dict(
                        kind="whisper_mean_token_nll", value=mean, higher_is_better=False
                    ),
                )
            )
        return result
