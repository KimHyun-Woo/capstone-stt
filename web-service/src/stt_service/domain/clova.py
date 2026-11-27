"""Single selected segment per CLOVA request, with auditable budget estimates."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .models import ErrorInfo

CLOVA_UNIT_MS = 15_000
CLOVA_RAW_DURATION_TOLERANCE_SEC = 1e-6
ClovaWindowState = Literal[
    "replaced", "empty", "failed", "mapping_failed", "not_sent", "unconfirmed"
]


def clova_target_range(
    start_ms: int,
    end_ms: int,
    raw_start_sec: float | None = None,
    raw_end_sec: float | None = None,
) -> tuple[int, int] | None:
    """Return the single-unit (<=15s) CLOVA clip bounds for a segment, or None if too long.

    V2 outward-rounds sample-precise word timestamps (floor start, ceil end), which turns
    an exact 15.0s window with sub-millisecond offset into 15,001ms. Trim that 1ms rounding
    overshoot back inside [start_ms, end_ms] so the sent clip stays within one 15s unit.
    """
    if 0 < end_ms - start_ms <= CLOVA_UNIT_MS:
        return start_ms, end_ms
    if (
        end_ms - start_ms == CLOVA_UNIT_MS + 1
        and raw_start_sec is not None
        and raw_end_sec is not None
        and 0 < raw_end_sec - raw_start_sec <= CLOVA_UNIT_MS / 1000 + CLOVA_RAW_DURATION_TOLERANCE_SEC
    ):
        start = max(start_ms, min(round(raw_start_sec * 1000), end_ms - 1))
        end = min(end_ms, start + CLOVA_UNIT_MS)
        if 0 < end - start <= CLOVA_UNIT_MS:
            return start, end
    return None


class ClovaTarget(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    window_id: str = Field(pattern=r"^w[0-9]{4}$")
    segment_id: str = Field(min_length=1)
    start_ms: int = Field(ge=0, strict=True)
    end_ms: int = Field(gt=0, strict=True)

    @property
    def duration_ms(self) -> int:
        return self.end_ms - self.start_ms

    @model_validator(mode="after")
    def valid_range(self):
        if not 0 < self.duration_ms <= CLOVA_UNIT_MS:
            raise ValueError("Invalid single-segment CLOVA window")
        return self


class ClovaAttempt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: ClovaTarget
    audio_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ClovaWindow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: ClovaTarget
    state: ClovaWindowState
    attempt: ClovaAttempt | None = None
    http_status: int | None = Field(default=None, ge=100, le=599, strict=True)
    retranscribed_text: str | None = None
    error: ErrorInfo | None = None
    reused: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def consistent_result(self):
        sent = self.state in {"replaced", "empty", "failed", "unconfirmed"}
        if sent != (self.attempt is not None):
            raise ValueError("CLOVA attempt does not match result")
        if self.attempt and self.attempt.target != self.target:
            raise ValueError("CLOVA attempt targets a different window")
        if (self.http_status is not None) != (sent and self.state != "unconfirmed"):
            raise ValueError("Missing or unexpected CLOVA HTTP status")
        if self.state in {"replaced", "empty"}:
            if not 200 <= self.http_status < 300 or self.error is not None:
                raise ValueError("Invalid successful CLOVA response")
        elif self.error is None:
            raise ValueError("Missing CLOVA outcome reason")
        if self.state == "replaced":
            if (
                not self.retranscribed_text
                or self.retranscribed_text != self.retranscribed_text.strip()
            ):
                raise ValueError("Invalid replacement text")
        elif self.retranscribed_text is not None:
            raise ValueError("Unexpected replacement text")
        return self


class ClovaRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    connection_version: UUID
    selection_policy: Literal["clova-word-nll-single-v1"] = "clova-word-nll-single-v1"
    budget_policy: Literal["clova-estimated-15s-v1"] = "clova-estimated-15s-v1"
    allowed_units: int = Field(ge=0, strict=True)
    previous_attempts: int = Field(default=0, ge=0, strict=True)
    windows: list[ClovaWindow]

    @property
    def new_attempts(self) -> int:
        return sum(window.attempt is not None and not window.reused for window in self.windows)

    @model_validator(mode="after")
    def validate_windows(self):
        if (
            len(self.windows) > self.allowed_units
            or self.previous_attempts + self.new_attempts > self.allowed_units
        ):
            raise ValueError("CLOVA estimate exceeds budget")
        if len({w.target.segment_id for w in self.windows}) != len(self.windows):
            raise ValueError("Duplicate CLOVA segment")
        for i, window in enumerate(self.windows, 1):
            if window.target.window_id != f"w{i:04d}":
                raise ValueError("Invalid CLOVA window order")
        if sum(w.reused and w.attempt is not None for w in self.windows) > self.previous_attempts:
            raise ValueError("Invalid reused CLOVA attempt count")
        return self
