from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
ReasonText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]


class QualityMetric(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    label: ShortText
    unit: ShortText | None = None
    status: Literal["measured", "not_measured", "unavailable"]
    value: float | None = Field(default=None, strict=True, allow_inf_nan=False)
    judgment: ShortText | None = None
    reason: ReasonText | None = None

    @model_validator(mode="after")
    def validate_measurement(self):
        if (self.status == "measured") != (self.value is not None):
            raise ValueError("Quality value requires a measured status")
        if self.status == "measured" and self.reason is not None:
            raise ValueError("A measured metric cannot have a missing-value reason")
        if self.status != "measured" and self.judgment is not None:
            raise ValueError("A quality judgment requires a measured value")
        if self.status == "unavailable" and self.reason is None:
            raise ValueError("An unavailable quality metric requires a reason")
        return self


def require_distinct_keys(metrics: list[QualityMetric]) -> None:
    if len({metric.key for metric in metrics}) != len(metrics):
        raise ValueError("Duplicate quality metric keys in the same scope")


class SegmentQuality(BaseModel):
    model_config = ConfigDict(extra="forbid")

    segment_id: str = Field(min_length=1)
    metrics: list[QualityMetric] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_metrics(self):
        require_distinct_keys(self.metrics)
        return self


class QualityReport(BaseModel):
    """Service representation of measurements from the local transcription stage."""

    model_config = ConfigDict(extra="forbid")

    file_metrics: list[QualityMetric] = Field(default_factory=list)
    segment_metrics: list[SegmentQuality] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_scopes(self):
        if not self.file_metrics and not self.segment_metrics:
            raise ValueError("A quality report requires at least one metric")
        require_distinct_keys(self.file_metrics)
        if len({entry.segment_id for entry in self.segment_metrics}) != len(self.segment_metrics):
            raise ValueError("Duplicate segment quality entries")
        return self

    def validate_segments(self, segment_ids: set[str]) -> None:
        if any(entry.segment_id not in segment_ids for entry in self.segment_metrics):
            raise ValueError("Quality metric refers to an unknown segment")
