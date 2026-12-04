import json
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from stt_service.adapters.db.models import JobRow
from stt_service.application.comparison import CostComparison
from stt_service.config import RuntimeConfig
from stt_service.domain.audio_review import (
    AudioReviewMode,
    AudioReviewProfile,
    AudioReviewProvider,
    ReviewedSlot,
)
from stt_service.domain.clova import ClovaRun, ClovaTarget, ClovaWindowState
from stt_service.domain.llm import RiskRun
from stt_service.domain.local_engine import engine_provider
from stt_service.domain.models import (
    SUPPORTED_EXTENSIONS,
    ErrorInfo,
    ExecutionSettings,
    JobStatus,
    Outcome,
)
from stt_service.domain.quality import QualityReport
from stt_service.domain.results import Cost, Metrics, Segment, StageWarning
from stt_service.domain.resume import PendingAudioUnit
from stt_service.domain.timing import JobTimings, public_timings
from stt_service.domain.transcript_v2 import V2Document


class JobAccepted(BaseModel):
    job_id: UUID
    status: JobStatus
    outcome: Outcome | None
    pipeline_mode: Literal["mock", "local"] = "mock"
    status_url: str
    error: ErrorInfo | None = None
    parent_job_id: UUID | None = None
    root_job_id: UUID | None = None


class ResumeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_plan_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirm_external_requests: bool = Field(default=False, strict=True)


class ResumeUnit(BaseModel):
    stage: str
    unit_id: str
    source_job_id: UUID | None = None


class ResumePreview(BaseModel):
    available: bool
    reason: str | None = None
    code: str | None = None
    existing_job_id: UUID | None = None
    parent_job_id: UUID | None = None
    root_job_id: UUID | None = None
    plan_revision: str | None = None
    from_stage: str | None = None
    reused_units: list[ResumeUnit] = Field(default_factory=list)
    execute_units: list[ResumeUnit] = Field(default_factory=list)
    llm_provider: str | None = None
    external_requests_required: bool = False
    max_external_requests: int = 0
    external_history_count: int = 0
    external_segment_ids: list[str] = Field(default_factory=list)
    external_text_chars: int | None = None
    external_audio_ms: int | None = None
    enable_gap_slots: bool | None = None
    pending_audio: list[PendingAudioUnit] | None = None
    unknown_audio_attempts: int | None = None
    clova_after_requests: int | None = None
    external_scope: str | None = None
    estimated_extra_cost: float | None = None


class Job(BaseModel):
    job_id: UUID
    original_filename: str
    duration_ms: int | None
    status: JobStatus
    outcome: Outcome | None
    progress_percent: float | None = Field(ge=0, le=100)
    pipeline_mode: Literal["mock", "local"]
    local_stt_provider: Literal["mock", "v1", "resident", "v2"] = "mock"
    llm_provider: Literal["none", "ollama", "vertex_gemini"] = "none"
    audio_review_provider: AudioReviewProvider = "none"
    audio_review_mode: AudioReviewMode | None = Field(default=None, exclude_if=lambda v: v is None)
    enable_gap_slots: bool = False
    cloud_stt_provider: Literal["mock", "none", "clova"] = "mock"
    budget_ratio: float | None = None
    settings_revision: int
    created_at: str
    started_at: str | None
    completed_at: str | None
    metrics: Metrics = Field(default_factory=Metrics)
    cost: Cost = Field(default_factory=Cost)
    estimated_cost: CostComparison | None = None
    error: ErrorInfo | None
    timings: JobTimings | None = None
    warnings: list[StageWarning] = Field(default_factory=list)
    parent_job_id: UUID | None = None
    root_job_id: UUID | None = None
    queue_sequence: int | None = None
    queue_position: int | None = Field(default=None, ge=1)

    @classmethod
    def from_row(cls, row: JobRow, queue_position=None, *, estimated_cost=None) -> "Job":
        public_fields = cls.model_fields.keys() - {
            "metrics",
            "cost",
            "estimated_cost",
            "error",
            "llm_provider",
            "audio_review_provider",
            "audio_review_mode",
            "enable_gap_slots",
            "local_stt_provider",
            "cloud_stt_provider",
            "budget_ratio",
            "timings",
            "warnings",
            "root_job_id",
            "queue_position",
        }
        settings = ExecutionSettings.model_validate_json(row.settings_snapshot_json)
        return cls(
            **{name: getattr(row, name) for name in public_fields},
            root_job_id=row.root_job_id or row.job_id,
            queue_position=queue_position if row.status == "queued" else None,
            llm_provider=settings.llm_provider,
            audio_review_provider=settings.audio_review_provider,
            audio_review_mode=settings.audio_review_profile.mode
            if settings.audio_review_profile
            else None,
            enable_gap_slots=settings.enable_gap_slots,
            local_stt_provider=settings.local_stt_provider,
            cloud_stt_provider=settings.cloud_stt_provider,
            budget_ratio=settings.budget_ratio,
            error=ErrorInfo.model_validate_json(row.error_json) if row.error_json else None,
            metrics=Metrics.model_validate_json(row.metrics_json)
            if row.metrics_json
            else Metrics(),
            cost=Cost.model_validate_json(row.cost_json) if row.cost_json else Cost(),
            estimated_cost=estimated_cost,
            warnings=[StageWarning.model_validate(item) for item in json.loads(row.warnings_json)]
            if row.warnings_json
            else [],
            timings=public_timings(
                row.timings_json,
                created_at=row.created_at,
                started_at=row.started_at,
                completed_at=row.completed_at,
                status=row.status,
            ),
        )


class JobCollection(BaseModel):
    items: list[Job]
    limit: int
    offset: int
    total: int = Field(ge=0, description="파일명과 상태 조건에 맞는 전체 작업 수")
    overall_total: int = Field(ge=0, description="조건을 적용하기 전 전체 작업 수")


class Transcript(BaseModel):
    job_id: UUID
    pipeline_mode: Literal["mock", "local"]
    audio_review_mode: AudioReviewMode | None = Field(default=None, exclude_if=lambda v: v is None)
    outcome: Outcome
    text: str


class ClovaWindowView(BaseModel):
    request_id: str
    target: ClovaTarget
    state: ClovaWindowState
    attempted: bool
    reused: bool
    error: ErrorInfo | None


class ClovaRunView(BaseModel):
    transfer_mode: str
    new_audio_ms: int
    new_estimated_units: int
    previous_estimated_units: int
    allowed_units: int
    previous_attempts: int
    new_attempts: int
    windows: list[ClovaWindowView]

    @classmethod
    def from_run(cls, run: ClovaRun) -> "ClovaRunView":
        return cls(
            transfer_mode=run.transfer_mode,
            new_audio_ms=sum(run.request_durations(reused=False).values()),
            new_estimated_units=run.new_units,
            previous_estimated_units=run.prior_units,
            allowed_units=run.allowed_units,
            previous_attempts=run.previous_attempts,
            new_attempts=run.new_attempts,
            windows=[
                ClovaWindowView(
                    request_id=w.request_id or w.target.window_id,
                    target=w.target,
                    state=w.state,
                    attempted=w.attempt is not None,
                    reused=w.reused,
                    error=w.error,
                )
                for w in run.windows
            ],
        )


class V2Summary(BaseModel):
    vad_region_count: int = Field(ge=0)
    word_count: int = Field(ge=0)


class SegmentCollection(BaseModel):
    job_id: UUID
    pipeline_mode: Literal["mock", "local"]
    audio_review_mode: AudioReviewMode | None = Field(default=None, exclude_if=lambda v: v is None)
    segments: list[Segment]
    audio_review_error: ErrorInfo | None = None
    review_slots: list[ReviewedSlot] | None = Field(default=None, exclude_if=lambda v: v is None)
    llm: RiskRun | None = None
    clova: ClovaRunView | None = None
    quality: QualityReport | None = None
    v2_summary: V2Summary | None = None
    warnings: list[StageWarning] = Field(default_factory=list)


class V2Transcript(BaseModel):
    job_id: UUID
    producer: str
    transcription: V2Document


class Limits(BaseModel):
    supported_extensions: list[str]
    max_file_bytes: int
    max_duration_ms: int
    max_pending_jobs: int
    max_concurrent_uploads: int
    max_stored_bytes: int
    min_free_disk_bytes: int


class QueueLimits(BaseModel):
    max_pending_jobs: int
    max_concurrent_uploads: int
    max_stored_bytes: int
    min_free_disk_bytes: int


class QueueStatus(BaseModel):
    queued_count: int
    reserved_count: int
    running_count: int
    active_uploads: int
    stored_bytes: int
    reserved_bytes: int
    accounted_bytes: int
    free_disk_bytes: int
    accepting_jobs: bool
    reasons: list[str]
    limits: QueueLimits


class LlmOption(BaseModel):
    provider: Literal["none", "ollama", "vertex_gemini"]
    label: str
    model: str | None = None
    selectable: bool
    reason: str


class Settings(ExecutionSettings):
    revision: int
    live_audio_profile: AudioReviewProfile | None = None
    audio_review_ready: bool = False
    supported_providers: dict[str, list[str]]
    credentials_configured: dict[str, bool]
    limits: Limits
    local_engine_configured: bool = False
    llm_models: dict[str, str] = Field(default_factory=dict)
    llm_options: list[LlmOption] = Field(default_factory=list)

    @classmethod
    def build(cls, revision: int, value: ExecutionSettings, config: RuntimeConfig) -> "Settings":
        options = [
            LlmOption(
                provider="none",
                label="사용 안 함",
                selectable=True,
                reason="로컬 전사 원문만 저장합니다.",
            )
        ]
        for provider, label, profile in (
            ("ollama", "로컬 LLM · Ollama", config.local_llm),
            ("vertex_gemini", "외부 LLM · Vertex Gemini", config.vertex_llm),
        ):
            if profile is None:
                reason = "서버에 LLM 연결 설정이 필요합니다."
            elif provider == "vertex_gemini" and not profile.allow_text_export:
                reason = "전사 텍스트의 외부 전송 허용이 필요합니다."
            elif config.local_engine is None:
                reason = "로컬 STT 실행체 설정이 필요합니다."
            else:
                reason = "선택 가능 · 실제 모델 연결은 별도 확인하세요."
            options.append(
                LlmOption(
                    provider=provider,
                    label=label,
                    model=profile.model if profile else None,
                    selectable=config.local_engine is not None and provider in config.llm_profiles,
                    reason=reason,
                )
            )
        return cls(
            **value.for_new_jobs().model_dump(),
            revision=revision,
            live_audio_profile=config.live_audio_profile,
            audio_review_ready=config.audio_reviewer is not None
            and engine_provider(config.local_engine) == "v2",
            supported_providers={
                "local_stt": ["mock", engine_provider(config.local_engine)]
                if config.local_engine
                else ["mock"],
                "llm": ["none", *config.llm_profiles] if config.local_engine else ["none"],
                "cloud_stt": ["mock", "none", "clova"]
                if config.clova_job_ready
                else ["mock", "none"]
                if config.local_engine
                else ["mock"],
            },
            local_engine_configured=config.local_engine is not None,
            credentials_configured={},
            llm_models={name: profile.model for name, profile in config.llm_profiles.items()},
            llm_options=options,
            limits=Limits(
                max_pending_jobs=config.max_pending_jobs,
                max_concurrent_uploads=config.max_concurrent_uploads,
                max_stored_bytes=config.max_stored_bytes,
                min_free_disk_bytes=config.min_free_disk_bytes,
                supported_extensions=list(SUPPORTED_EXTENSIONS),
                max_file_bytes=config.max_file_bytes,
                max_duration_ms=min(config.max_duration_ms, config.local_engine.max_duration_ms)
                if value.pipeline_mode == "local" and config.local_engine
                else config.max_duration_ms,
            ),
        )


class Health(BaseModel):
    audio_review_provider: AudioReviewProvider = "none"
    service: Literal["ok"] = "ok"
    pipeline_mode: Literal["mock", "local"] = "mock"
    llm_provider: Literal["none", "ollama", "vertex_gemini"] = "none"
    cloud_stt_provider: Literal["mock", "none", "clova"] = "mock"
    budget_ratio: float | None = None
    worker_available: bool = False
    worker_last_seen_at: str | None = None
