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


# 로컬 전사 품질 판정 (기능 정의서 STT_FC_ENG_05). 출발값이며 실측 후 조정한다.
SPEECH_MIN_RATIO = 0.05  # 말소리가 파일의 5% 미만이면 "발화 없음"
TRANSCRIBED_OK_RATIO = 0.80  # 80% 이상 정상
TRANSCRIBED_WARN_RATIO = 0.50  # 50~80% 경고, 50% 미만 실패


def _merged(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    merged: list[tuple[float, float]] = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _overlap(a: list[tuple[float, float]], b: list[tuple[float, float]]) -> float:
    total, i, j = 0.0, 0, 0
    while i < len(a) and j < len(b):
        start, end = max(a[i][0], b[j][0]), min(a[i][1], b[j][1])
        if start < end:
            total += end - start
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return total


def _percent(value: float) -> float:
    return round(value * 100, 1)


def speech_quality_report(
    speech: list[tuple[float, float]],
    words: list[tuple[float, float]],
    duration_sec: float,
) -> QualityReport:
    """말소리 비율(VAD 말소리 ÷ 파일 길이)과 전사 비율(말소리 중 단어가 덮은 시간 ÷ 말소리).

    전사 비율은 단어 구간을 말소리 구간과 겹친 시간만 세어 100%를 넘지 않는다.
    판정은 결과에 표시만 하고 작업 성공·실패를 바꾸지 않는다(팀 합의 전).
    """
    if duration_sec <= 0:
        raise ValueError("Audio duration must be positive")
    speech_parts = _merged([(max(0.0, s), min(duration_sec, e)) for s, e in speech if e > s])
    speech_sec = sum(e - s for s, e in speech_parts)
    speech_ratio = min(1.0, speech_sec / duration_sec)
    no_speech = speech_ratio < SPEECH_MIN_RATIO
    metrics = [
        QualityMetric(
            key="speech_ratio",
            label="말소리 비율",
            unit="%",
            status="measured",
            value=_percent(speech_ratio),
            judgment="발화 없음" if no_speech else "정상",
        )
    ]
    if no_speech:
        metrics.append(
            QualityMetric(
                key="transcribed_ratio",
                label="전사 비율",
                unit="%",
                status="unavailable",
                reason="말소리가 파일의 5% 미만이라 판정하지 않음",
            )
        )
    else:
        covered = _overlap(speech_parts, _merged([(s, e) for s, e in words if e > s]))
        ratio = min(1.0, covered / speech_sec)
        judgment = (
            "정상"
            if ratio >= TRANSCRIBED_OK_RATIO
            else "경고"
            if ratio >= TRANSCRIBED_WARN_RATIO
            else "실패"
        )
        metrics.append(
            QualityMetric(
                key="transcribed_ratio",
                label="전사 비율",
                unit="%",
                status="measured",
                value=_percent(ratio),
                judgment=judgment,
            )
        )
    return QualityReport(file_metrics=metrics)
