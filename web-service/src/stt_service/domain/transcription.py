"""Received 2026-11-22 segments/tokens/words contract. No engine metadata added."""

import json
import math

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def strict_json(raw: bytes):
    # utf-8 deliberately rejects a BOM; reject nonstandard JSON numeric constants.
    def invalid_constant(_value):
        raise ValueError("Non-finite JSON number")

    return json.loads(
        raw.decode("utf-8"), object_pairs_hook=unique_object, parse_constant=invalid_constant
    )


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class TranscriptToken(ContractModel):
    token_id: int = Field(ge=0)
    nll: float = Field(ge=0, allow_inf_nan=False)


class TranscriptWord(ContractModel):
    start_sec: float = Field(ge=0, allow_inf_nan=False)
    end_sec: float = Field(gt=0, allow_inf_nan=False)
    text: str = Field(min_length=1)
    token_indices: list[int] = Field(min_length=1)
    nll: float = Field(ge=0, allow_inf_nan=False)

    @field_validator("text")
    @classmethod
    def valid_text(cls, value):
        value.encode("utf-8")  # Reject unpaired Unicode surrogate escapes.
        if value != value.strip() or not value:
            raise ValueError("Untrimmed/empty word text")
        return value

    @model_validator(mode="after")
    def validate_word(self):
        if self.start_sec >= self.end_sec:
            raise ValueError("Invalid word interval")
        if self.token_indices != sorted(set(self.token_indices)) or self.token_indices[0] < 0:
            raise ValueError("Invalid token references")
        return self


class TranscriptSegment(ContractModel):
    segment_id: int = Field(gt=0)
    tokens: list[TranscriptToken] = Field(min_length=1)
    words: list[TranscriptWord] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_references(self):
        for word in self.words:
            if word.token_indices[-1] >= len(self.tokens):
                raise ValueError("Token reference outside segment")
            # Divide first so a finite mean does not overflow during summation.
            mean = math.fsum(
                self.tokens[i].nll / len(word.token_indices) for i in word.token_indices
            )
            if not math.isclose(mean, word.nll, rel_tol=1e-6, abs_tol=1e-7):
                raise ValueError("Word NLL differs from referenced tokens")
        return self

    @property
    def text(self) -> str:
        return " ".join(word.text for word in self.words)

    @property
    def mean_token_nll(self) -> float:
        indices = {i for word in self.words for i in word.token_indices}
        return math.fsum(self.tokens[i].nll / len(indices) for i in indices)


class Transcript(ContractModel):
    segments: list[TranscriptSegment]

    @model_validator(mode="after")
    def validate_order(self):
        previous_id, previous_end = 0, 0
        for segment in self.segments:
            if segment.segment_id <= previous_id:
                raise ValueError("Segment IDs must increase; gaps are allowed")
            previous_id = segment.segment_id
            for word in segment.words:
                if word.start_sec < previous_end:
                    raise ValueError("Words must be globally ordered and non-overlapping")
                previous_end = word.end_sec
        return self

    def validate_duration(self, duration_sec: float):
        if self.segments and self.segments[-1].words[-1].end_sec > duration_sec:
            raise ValueError("Word outside decoded audio duration")
