from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from stt_service.adapters.db.models import JobRow
from stt_service.config import RuntimeConfig
from stt_service.domain.llm import RiskRun
from stt_service.domain.models import (
    SUPPORTED_EXTENSIONS,
    ErrorInfo,
    ExecutionSettings,
    JobStatus,
    Outcome,
)
from stt_service.domain.results import Cost, Metrics, Segment
from stt_service.domain.timing import JobTimings, public_timings


class JobAccepted(BaseModel):
    job_id: UUID
    status: JobStatus
    outcome: Outcome | None
    pipeline_mode: Literal["mock", "local"] = "mock"
    status_url: str
    error: ErrorInfo | None = None


class Job(BaseModel):
    job_id: UUID
    original_filename: str
    duration_ms: int | None
    status: JobStatus
    outcome: Outcome | None
    progress_percent: float | None = Field(ge=0, le=100)
    pipeline_mode: Literal["mock", "local"]
    llm_provider: Literal["none", "ollama", "vertex_gemini"] = "none"
    settings_revision: int
    created_at: str
    started_at: str | None
    completed_at: str | None
    metrics: Metrics = Field(default_factory=Metrics)
    cost: Cost = Field(default_factory=Cost)
    error: ErrorInfo | None
    timings: JobTimings | None = None

    @classmethod
    def from_row(cls, row: JobRow) -> "Job":
        public_fields = cls.model_fields.keys() - {
            "metrics",
            "cost",
            "error",
            "llm_provider",
            "timings",
        }
        return cls(
            **{name: getattr(row, name) for name in public_fields},
            llm_provider=ExecutionSettings.model_validate_json(
                row.settings_snapshot_json
            ).llm_provider,
            error=ErrorInfo.model_validate_json(row.error_json) if row.error_json else None,
            metrics=Metrics.model_validate_json(row.metrics_json)
            if row.metrics_json
            else Metrics(),
            cost=Cost.model_validate_json(row.cost_json) if row.cost_json else Cost(),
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


class Transcript(BaseModel):
    job_id: UUID
    pipeline_mode: Literal["mock", "local"]
    outcome: Outcome
    text: str


class SegmentCollection(BaseModel):
    job_id: UUID
    pipeline_mode: Literal["mock", "local"]
    segments: list[Segment]
    llm: RiskRun | None = None


class Limits(BaseModel):
    supported_extensions: list[str]
    max_file_bytes: int
    max_duration_ms: int


class LlmOption(BaseModel):
    provider: Literal["none", "ollama", "vertex_gemini"]
    label: str
    model: str | None = None
    selectable: bool
    reason: str


class Settings(ExecutionSettings):
    revision: int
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
            **value.model_dump(),
            revision=revision,
            supported_providers={
                "local_stt": ["mock", "v1"] if config.local_engine else ["mock"],
                "llm": ["none", *config.llm_profiles] if config.local_engine else ["none"],
                "cloud_stt": ["mock", "none"] if config.local_engine else ["mock"],
            },
            local_engine_configured=config.local_engine is not None,
            credentials_configured={},
            llm_models={name: profile.model for name, profile in config.llm_profiles.items()},
            llm_options=options,
            limits=Limits(
                supported_extensions=list(SUPPORTED_EXTENSIONS),
                max_file_bytes=config.max_file_bytes,
                max_duration_ms=min(config.max_duration_ms, config.local_engine.max_duration_ms)
                if value.pipeline_mode == "local" and config.local_engine
                else config.max_duration_ms,
            ),
        )


class Health(BaseModel):
    service: Literal["ok"] = "ok"
    pipeline_mode: Literal["mock", "local"] = "mock"
    worker_available: bool = False
    worker_last_seen_at: str | None = None
