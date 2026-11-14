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
    settings_revision: int
    created_at: str
    started_at: str | None
    completed_at: str | None
    metrics: Metrics = Field(default_factory=Metrics)
    cost: Cost = Field(default_factory=Cost)
    error: ErrorInfo | None

    @classmethod
    def from_row(cls, row: JobRow) -> "Job":
        public_fields = cls.model_fields.keys() - {"metrics", "cost", "error"}
        return cls(
            **{name: getattr(row, name) for name in public_fields},
            error=ErrorInfo.model_validate_json(row.error_json) if row.error_json else None,
            metrics=Metrics.model_validate_json(row.metrics_json)
            if row.metrics_json
            else Metrics(),
            cost=Cost.model_validate_json(row.cost_json) if row.cost_json else Cost(),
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


class Settings(ExecutionSettings):
    revision: int
    supported_providers: dict[str, list[str]]
    credentials_configured: dict[str, bool]
    limits: Limits
    local_engine_configured: bool = False
    llm_models: dict[str, str] = Field(default_factory=dict)

    @classmethod
    def build(cls, revision: int, value: ExecutionSettings, config: RuntimeConfig) -> "Settings":
        return cls(
            **value.model_dump(),
            revision=revision,
            supported_providers={
                "local_stt": ["mock", "v1"] if config.local_engine else ["mock"],
                "llm": ["none", "ollama"] if config.local_engine and config.local_llm else ["none"],
                "cloud_stt": ["mock", "none"] if config.local_engine else ["mock"],
            },
            local_engine_configured=config.local_engine is not None,
            credentials_configured={},
            llm_models={"ollama": config.local_llm.model} if config.local_llm else {},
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
