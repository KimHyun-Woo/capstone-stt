from sqlalchemy import CheckConstraint, Index, UniqueConstraint
from sqlmodel import Field, SQLModel


class JobRow(SQLModel, table=True):
    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint("status IN ('queued','running','completed','cancelled')"),
        CheckConstraint(
            "(status IN ('queued','running','cancelled') AND outcome IS NULL) OR "
            "(status='completed' AND outcome IS NOT NULL AND "
            "outcome IN ('success','partial_success','failure'))"
        ),
        Index("ix_jobs_queue", "status", "queue_sequence"),
        Index("ix_jobs_queue_sequence", "queue_sequence", unique=True),
        Index("ix_jobs_listing", "created_at", "job_id"),
        Index("ix_jobs_resume_root", "root_job_id"),
        Index("ix_jobs_duplicate", "creator_principal", "sha256", "status"),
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
    warnings_json: str | None = None
    parent_job_id: str | None = Field(default=None, foreign_key="jobs.job_id")
    root_job_id: str | None = Field(default=None, foreign_key="jobs.job_id")
    resume_plan_json: str | None = None
    queue_sequence: int | None = None
    workspace_reserved_bytes: int = 0


class JobFileRow(SQLModel, table=True):
    __tablename__ = "job_files"
    job_id: str = Field(foreign_key="jobs.job_id", primary_key=True)
    role: str = Field(primary_key=True)
    relative_path: str
    sha256: str
    size_bytes: int
    source_job_id: str | None = Field(default=None, foreign_key="jobs.job_id")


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


class CheckpointRow(SQLModel, table=True):
    __tablename__ = "checkpoints"
    job_id: str = Field(foreign_key="jobs.job_id", primary_key=True)
    stage: str = Field(primary_key=True)
    unit_id: str = Field(primary_key=True)
    relative_path: str
    sha256: str
    size_bytes: int
    manifest_json: str
    created_at: str


class ResumeRequestRow(SQLModel, table=True):
    __tablename__ = "resume_requests"
    creator_principal: str = Field(primary_key=True)
    parent_job_id: str = Field(foreign_key="jobs.job_id", primary_key=True)
    request_key: str = Field(primary_key=True)
    fingerprint: str
    job_id: str = Field(foreign_key="jobs.job_id")


class QueueCounterRow(SQLModel, table=True):
    __tablename__ = "queue_counter"
    __table_args__ = (CheckConstraint("id=1"), CheckConstraint("next_sequence>=1"))
    id: int = Field(default=1, primary_key=True)
    next_sequence: int = 1


class IntakeReservationRow(SQLModel, table=True):
    __tablename__ = "intake_reservations"
    reservation_id: str = Field(primary_key=True)
    file_bound: int
    work_bytes: int
    reserved_bytes: int
    created_at: str
    staging_job_id: str | None = None
    registered: bool = False
    replaying: bool = False


class RequestKeyRow(SQLModel, table=True):
    __tablename__ = "request_keys"
    __table_args__ = (
        UniqueConstraint("reservation_id"),
        CheckConstraint(
            "(fingerprint IS NULL AND job_id IS NULL AND response_status IS NULL AND "
            "response_json IS NULL AND reservation_id IS NOT NULL) OR "
            "(fingerprint IS NOT NULL AND job_id IS NOT NULL AND response_status IS NOT NULL AND response_status IN (201,202) AND "
            "response_json IS NOT NULL)"
        ),
    )
    creator_principal: str = Field(primary_key=True)
    scope: str = Field(primary_key=True)
    request_key: str = Field(primary_key=True)
    reservation_id: str | None = Field(
        default=None, foreign_key="intake_reservations.reservation_id"
    )
    fingerprint: str | None = None
    job_id: str | None = Field(default=None, foreign_key="jobs.job_id")
    response_status: int | None = None
    response_json: str | None = None


class ConnectionHeadRow(SQLModel, table=True):
    __tablename__ = "connection_heads"
    provider: str = Field(primary_key=True)
    revision: int = 0
    active_version: str | None = None
    draft_version: str | None = None
    managed: bool = False


class ConnectionVersionRow(SQLModel, table=True):
    __tablename__ = "connection_versions"
    version_id: str = Field(primary_key=True)
    provider: str = Field(index=True)
    config_json: str
    secret_blob: bytes | None = Field(default=None, repr=False)
    created_at: str
    checked_at: str | None = None
    check_state: str = "registered"
    revoked: bool = False


class ConnectionProbeRow(SQLModel, table=True):
    __tablename__ = "connection_probes"
    provider: str = Field(primary_key=True)
    request_key: str = Field(primary_key=True)
    version_id: str = Field(foreign_key="connection_versions.version_id")
    state: str = "prepared"
    created_at: str
    completed_at: str | None = None
    report_json: str | None = None


class AdminSessionRow(SQLModel, table=True):
    __tablename__ = "admin_sessions"
    session_hash: str = Field(primary_key=True)
    csrf_hash: str
    expires_at: str
