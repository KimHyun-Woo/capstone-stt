from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .audio_review import AudioReviewProfile, AudioReviewProvider

SUPPORTED_EXTENSIONS = (".wav", ".flac", ".mp3", ".aac", ".m4a")
JobStatus = Literal["queued", "running", "completed", "cancelled"]
Outcome = Literal["success", "partial_success", "failure"]
JobListStatus = Literal[JobStatus, Outcome]


ClovaSelectionPolicy = Literal[
    "clova-word-nll-single-v1",
    "clova-word-nll-duration-v2",
    "clova-word-nll-sample-v3",
    "clova-word-nll-density-v4",
]
LEGACY_CLOVA_SELECTION = "clova-word-nll-single-v1"
DURATION_CLOVA_SELECTION = "clova-word-nll-duration-v2"
SAMPLE_CLOVA_SELECTION = "clova-word-nll-sample-v3"
CURRENT_CLOVA_SELECTION = "clova-word-nll-density-v4"


def utc_timestamp(moment: datetime) -> str:
    if moment.utcoffset() is None:
        raise ValueError("시각에는 시간대가 필요합니다.")
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def utc_now() -> str:
    return utc_timestamp(datetime.now(timezone.utc))


class ErrorInfo(BaseModel):
    code: str
    message: str
    retryable: bool = Field(strict=True)


class ServiceError(Exception):
    def __init__(self, code: str, message: str, retryable: bool = False, *, existing_job_id=None):
        super().__init__(message)
        self.info = ErrorInfo(code=code, message=message, retryable=retryable)
        self.existing_job_id = existing_job_id


class ExecutionSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    pipeline_mode: Literal["mock", "local"] = "mock"
    local_stt_provider: Literal["mock", "v1", "resident", "v2"] = "mock"
    llm_provider: Literal["none", "ollama", "vertex_gemini"] = "none"
    llm_profile_revision: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    vertex_connection_version: str | None = Field(default=None, pattern=r"^[0-9a-f-]{36}$")
    cloud_stt_provider: Literal["mock", "none", "clova"] = "mock"
    clova_connection_version: str | None = Field(default=None, pattern=r"^[0-9a-f-]{36}$")
    clova_selection_policy: ClovaSelectionPolicy = LEGACY_CLOVA_SELECTION
    clova_transfer_mode: Literal["individual", "concatenated"] = "individual"
    clova_audio_confirmed: bool = Field(default=False, strict=True)
    budget_ratio: float = Field(default=0.5, ge=0, le=1, allow_inf_nan=False)
    budget_basis: Literal["cloud_stt_cost_ratio"] = "cloud_stt_cost_ratio"
    billing_policy_version: Literal[
        "mock-15s-v1",
        "no-external-v1",
        "vertex-llm-v1",
        "clova-estimated-15s-v1",
        "vertex-audio-v1",
    ] = "mock-15s-v1"
    local_engine_revision: str | None = None
    audio_review_provider: AudioReviewProvider = "none"
    audio_review_profile: AudioReviewProfile | None = None
    gemini_audio_confirmed: bool = Field(default=False, strict=True)
    enable_gap_slots: bool = Field(default=False, strict=True)

    def for_new_jobs(self):
        if self.cloud_stt_provider == "clova":
            return self.model_copy(update={"clova_selection_policy": CURRENT_CLOVA_SELECTION})
        return self

    @model_validator(mode="after")
    def consistent_mode(self):
        if self.audio_review_provider != "none":
            if self.audio_review_profile:
                live = self.audio_review_provider == "vertex_gemini_live"
                if live != (self.audio_review_profile.mode == "vertex_audio") or (
                    live
                    and self.vertex_connection_version
                    != self.audio_review_profile.connection_revision
                ):
                    raise ValueError("Audio review profile differs from provider or version")
            if (self.local_stt_provider, self.llm_provider, self.cloud_stt_provider) != (
                "v2",
                "none",
                "none",
            ):
                raise ValueError("Gemini audio review requires a v2-only baseline")
        elif self.audio_review_profile or self.gemini_audio_confirmed or self.enable_gap_slots:
            raise ValueError("Audio review metadata requires the Gemini audio mode")
        expected = (
            (
                "local",
                "clova"
                if self.cloud_stt_provider == "clova"
                and self.local_stt_provider in {"resident", "v2"}
                else "none",
                "clova-estimated-15s-v1"
                if self.cloud_stt_provider == "clova"
                else "vertex-audio-v1"
                if self.audio_review_provider == "vertex_gemini_live"
                else "vertex-llm-v1"
                if self.llm_provider == "vertex_gemini"
                else "no-external-v1",
            )
            if self.local_stt_provider in {"v1", "resident", "v2"}
            else ("mock", "mock", "mock-15s-v1")
        )
        if (self.pipeline_mode, self.cloud_stt_provider, self.billing_policy_version) != expected:
            raise ValueError("Inconsistent pipeline/provider/billing configuration")
        if self.pipeline_mode == "mock" and self.llm_provider != "none":
            raise ValueError("Mock jobs must not call an LLM")
        if self.llm_provider == "none" and self.llm_profile_revision is not None:
            raise ValueError("Disabled LLM must not pin a profile")
        if self.cloud_stt_provider != "clova" and (
            self.clova_audio_confirmed or self.clova_connection_version
        ):
            raise ValueError("CLOVA metadata requires CLOVA mode")
        return self


class SettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    audio_review_provider: AudioReviewProvider | None = None
    clova_transfer_mode: Literal["individual", "concatenated"] | None = None
    expected_revision: int = Field(ge=1, strict=True)
    budget_ratio: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False, strict=True)
    local_stt_provider: Literal["mock", "v1", "resident", "v2"] | None = None
    llm_provider: Literal["none", "ollama", "vertex_gemini"] | None = None
    cloud_stt_provider: Literal["mock", "none", "clova"] | None = None

    @model_validator(mode="after")
    def validate_changes(self) -> "SettingsPatch":
        changes = self.model_fields_set - {"expected_revision"}
        if not changes or any(getattr(self, name) is None for name in changes):
            raise ValueError("변경할 설정을 하나 이상 지정해야 하며 null은 허용하지 않습니다.")
        return self

    def changes(self) -> dict:
        return self.model_dump(exclude_unset=True, exclude={"expected_revision"})


class MediaInfo(BaseModel):
    format_name: str
    duration_ms: int | None = Field(ge=0)


class MediaInspection(BaseModel):
    media: MediaInfo | None = None
    error: ErrorInfo | None = None


def mock_allowed_units(duration_ms: int, budget_ratio: float) -> int:
    return estimated_budget_units(duration_ms, budget_ratio, 15_000)


def estimated_budget_units(duration_ms: int, budget_ratio: float, unit_ms: int) -> int:
    if duration_ms <= 0:
        return 0
    baseline_units = (duration_ms + unit_ms - 1) // unit_ms
    return int(Decimal(baseline_units) * Decimal(str(budget_ratio)))
