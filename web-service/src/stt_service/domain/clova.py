"""Per-segment CLOVA outcomes and per-request budget estimates."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .models import (
    CURRENT_CLOVA_SELECTION,
    DURATION_CLOVA_SELECTION,
    LEGACY_CLOVA_SELECTION,
    SAMPLE_CLOVA_SELECTION,
    ClovaSelectionPolicy,
    ErrorInfo,
)

CLOVA_UNIT_MS = 15_000
CLOVA_MAX_CLIP_MS = 300_000
CLOVA_RAW_DURATION_TOLERANCE_SEC = 1e-6
ClovaWindowState = Literal[
    "replaced", "empty", "failed", "mapping_failed", "not_sent", "unconfirmed"
]


def estimated_clova_units(duration_ms: int) -> int:
    return (duration_ms + CLOVA_UNIT_MS - 1) // CLOVA_UNIT_MS


def _sample_boundary_ms(seconds: float) -> int:
    # A normalized 16 kHz WAV has 16 frames/ms. Use a consistent tie rule
    # at frame 8, including on boundaries 240,000 frames (15 s) apart.
    return (round(seconds * 16_000) + 8) // 16


def clova_target_range(
    start_ms: int,
    end_ms: int,
    raw_start_sec: float | None = None,
    raw_end_sec: float | None = None,
    *,
    policy: ClovaSelectionPolicy = LEGACY_CLOVA_SELECTION,
    duration_ms: int | None = None,
) -> tuple[int, int] | None:
    """Use one common ms grid for word boundaries under the duration-based policy.

    Legacy jobs admit only single-unit clips (up to 15 seconds).

    V2 outward-rounds sample-precise word timestamps (floor start, ceil end), which turns
    an exact 15.0s window with sub-millisecond offset into 15,001ms. Trim that 1ms rounding
    overshoot back inside [start_ms, end_ms] so the sent clip stays within one 15s unit.
    """
    if policy in {SAMPLE_CLOVA_SELECTION, CURRENT_CLOVA_SELECTION}:
        if raw_start_sec is not None and raw_end_sec is not None:
            start_ms = _sample_boundary_ms(raw_start_sec)
            end_ms = _sample_boundary_ms(raw_end_sec)
        if duration_ms is not None:
            end_ms = min(end_ms, duration_ms)
        return (start_ms, end_ms) if 0 < end_ms - start_ms <= CLOVA_MAX_CLIP_MS else None

    if policy == DURATION_CLOVA_SELECTION:
        if raw_start_sec is not None and raw_end_sec is not None:
            # The same raw boundary must produce the same integer on both sides.
            start_ms = max(start_ms, round(raw_start_sec * 1000))
            end_ms = min(end_ms, round(raw_end_sec * 1000))
        return (start_ms, end_ms) if 0 < end_ms - start_ms <= CLOVA_MAX_CLIP_MS else None

    if 0 < end_ms - start_ms <= CLOVA_UNIT_MS:
        return start_ms, end_ms
    if (
        end_ms - start_ms == CLOVA_UNIT_MS + 1
        and raw_start_sec is not None
        and raw_end_sec is not None
        and 0
        < raw_end_sec - raw_start_sec
        <= CLOVA_UNIT_MS / 1000 + CLOVA_RAW_DURATION_TOLERANCE_SEC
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
        if not 0 < self.duration_ms <= CLOVA_MAX_CLIP_MS:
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
    request_id: str | None = Field(default=None, pattern=r"^w[0-9]{4}$")
    reused: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def consistent_result(self):
        sent = self.state in {"replaced", "empty", "failed", "unconfirmed"}
        if self.state == "mapping_failed" and self.attempt is not None:
            sent = True
        if sent != (self.attempt is not None):
            raise ValueError("CLOVA attempt does not match result")
        if self.attempt and self.attempt.target.window_id != (
            self.request_id or self.target.window_id
        ):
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
    selection_policy: ClovaSelectionPolicy = LEGACY_CLOVA_SELECTION
    budget_policy: Literal["clova-estimated-15s-v1"] = "clova-estimated-15s-v1"
    allowed_units: int = Field(ge=0, strict=True)
    previous_attempts: int = Field(default=0, ge=0, strict=True)
    transfer_mode: Literal["individual", "concatenated"] = "individual"
    previous_units: int | None = Field(default=None, ge=0, strict=True)
    windows: list[ClovaWindow]

    @property
    def prior_units(self) -> int:
        return self.previous_attempts if self.previous_units is None else self.previous_units

    def request_durations(self, *, reused: bool) -> dict[str, int]:
        durations = {}
        for w in self.windows:
            if w.attempt and w.reused == reused:
                key = w.request_id or w.target.window_id
                durations[key] = durations.get(key, 0) + w.target.duration_ms
        return durations

    @property
    def new_units(self) -> int:
        return sum(
            estimated_clova_units(ms) for ms in self.request_durations(reused=False).values()
        )

    @property
    def new_attempts(self) -> int:
        return len(self.request_durations(reused=False))

    @model_validator(mode="after")
    def validate_windows(self):
        if (
            sum(estimated_clova_units(w.target.duration_ms) for w in self.windows)
            > self.allowed_units
            or self.prior_units + self.new_units > self.allowed_units
            or self.previous_attempts > self.prior_units
        ):
            raise ValueError("CLOVA estimate exceeds budget")
        if len({w.target.segment_id for w in self.windows}) != len(self.windows):
            raise ValueError("Duplicate CLOVA segment")
        leader = None
        for i, w in enumerate(self.windows, 1):
            if w.target.window_id != f"w{i:04d}":
                raise ValueError("Invalid CLOVA window order")
            key = w.request_id or w.target.window_id
            if key == w.target.window_id:
                leader = w
            if (
                leader is None
                or leader.target.window_id != key
                or (self.transfer_mode == "individual" and key != w.target.window_id)
                or w.attempt != leader.attempt
                or w.reused != leader.reused
                or w.http_status != leader.http_status
                or (w.attempt and w.attempt.target != leader.target)
            ):
                raise ValueError("Inconsistent CLOVA request group")
        if len(self.request_durations(reused=True)) > self.previous_attempts:
            raise ValueError("Invalid reused CLOVA attempt count")
        return self
