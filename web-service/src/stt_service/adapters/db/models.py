from sqlalchemy import CheckConstraint, Index, UniqueConstraint
from sqlmodel import Field, SQLModel


class JobRow(SQLModel, table=True):
    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint("status IN ('queued','running','completed')"),
        CheckConstraint(
            "(status IN ('queued','running') AND outcome IS NULL) OR "
            "(status='completed' AND outcome IS NOT NULL AND "
            "outcome IN ('success','partial_success','failure'))"
        ),
        Index("ix_jobs_queue", "status", "created_at", "job_id"),
        Index("ix_jobs_listing", "created_at", "job_id"),
    )
    job_id: str = Field(primary_key=True)
    creator_principal: str = "local"
    original_filename: str
    size_bytes: int
    sha256: str
    format_name: str | None = None
    duration_ms: int | None = None
    status: str = "queued"
    outcome: str | None = None
    progress_percent: float | None = None
    pipeline_mode: str = "mock"
    settings_revision: int
    settings_snapshot_json: str
    created_at: str
    started_at: str | None = None
    completed_at: str | None = None
    error_json: str | None = None
    metrics_json: str | None = None
    cost_json: str | None = None
    worker_id: str | None = None
    timings_json: str | None = None


class JobFileRow(SQLModel, table=True):
    __tablename__ = "job_files"
    job_id: str = Field(foreign_key="jobs.job_id", primary_key=True)
    role: str = Field(primary_key=True)
    relative_path: str
    sha256: str
    size_bytes: int


class SettingsRow(SQLModel, table=True):
    __tablename__ = "settings"
    __table_args__ = (CheckConstraint("id=1"), CheckConstraint("revision>=1"))
    id: int = Field(default=1, primary_key=True)
    revision: int = 1
    settings_json: str


class SegmentRow(SQLModel, table=True):
    __tablename__ = "segments"
    __table_args__ = (UniqueConstraint("job_id", "ordinal"),)
    job_id: str = Field(foreign_key="jobs.job_id", primary_key=True)
    segment_id: str = Field(primary_key=True)
    ordinal: int
    start_ms: int
    end_ms: int
    payload_json: str


class WindowRow(SQLModel, table=True):
    __tablename__ = "retranscription_windows"
    job_id: str = Field(foreign_key="jobs.job_id", primary_key=True)
    window_id: str = Field(primary_key=True)
    payload_json: str


class WorkerRuntimeRow(SQLModel, table=True):
    __tablename__ = "worker_runtime"
    __table_args__ = (CheckConstraint("id=1"),)
    id: int = Field(default=1, primary_key=True)
    worker_id: str
    started_at: str
    last_seen_at: str
    online: bool = True
