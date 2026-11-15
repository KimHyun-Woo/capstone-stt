import sqlite3
from datetime import datetime
from pathlib import Path

import portalocker
from pydantic import ValidationError
from sqlalchemy import event, insert, inspect, text, update
from sqlmodel import Session, SQLModel, create_engine, select

from stt_service.domain.llm import ExternalLlmUsage
from stt_service.domain.models import (
    ErrorInfo,
    ExecutionSettings,
    ServiceError,
    SettingsPatch,
    utc_now,
    utc_timestamp,
)
from stt_service.domain.results import Cost, PipelineResult
from stt_service.domain.timing import JobTimings

from .models import JobFileRow, JobRow, SegmentRow, SettingsRow, WindowRow, WorkerRuntimeRow

SCHEMA_VERSION = 4
MIN_SQLITE_VERSION = (3, 51, 3)


class Store:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.engine = create_engine(
            f"sqlite:///{(data_dir / 'service.sqlite3').as_posix()}",
            connect_args={"check_same_thread": False, "timeout": 5},
        )

        @event.listens_for(self.engine, "connect")
        def configure(connection, _record):
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=5000")

    def initialize(self) -> None:
        if sqlite3.sqlite_version_info < MIN_SQLITE_VERSION:
            raise RuntimeError(
                f"SQLite 3.51.3 이상이 필요합니다(현재 {sqlite3.sqlite_version}). "
                "서비스 가상환경의 Python을 갱신해 주세요."
            )
        with portalocker.Lock(str(self.data_dir / "runtime" / "initialize.lock"), timeout=10):
            with self.engine.connect() as connection:
                version = connection.exec_driver_sql("PRAGMA user_version").scalar_one()
                tables = connection.exec_driver_sql(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).all()
                if version not in (0, 1, 2, 3, SCHEMA_VERSION) or (version == 0 and tables):
                    raise RuntimeError("지원하지 않는 DB 스키마입니다. 기존 데이터는 유지됩니다.")
                connection.exec_driver_sql("PRAGMA journal_mode=WAL")
                connection.commit()
            with self.engine.begin() as connection:
                # sqlite3's legacy mode does not BEGIN for DDL. Make schema, seed
                # settings and schema version one real, rollback-capable transaction.
                connection.exec_driver_sql("BEGIN IMMEDIATE")
                if version == 0:
                    SQLModel.metadata.create_all(connection)
                else:
                    if version == 1:
                        self._normalize_job_timestamps(connection)
                    if version < 3:
                        columns = {
                            column["name"] for column in inspect(connection).get_columns("jobs")
                        }
                        for name in ("metrics_json", "cost_json", "worker_id"):
                            if name not in columns:
                                connection.exec_driver_sql(
                                    f"ALTER TABLE jobs ADD COLUMN {name} TEXT"
                                )
                        SQLModel.metadata.create_all(connection)
                    if version < 4:
                        columns = {
                            column["name"] for column in inspect(connection).get_columns("jobs")
                        }
                        if "timings_json" not in columns:
                            connection.exec_driver_sql(
                                "ALTER TABLE jobs ADD COLUMN timings_json TEXT"
                            )
                if (
                    connection.execute(select(SettingsRow.id).where(SettingsRow.id == 1)).first()
                    is None
                ):
                    connection.execute(
                        insert(SettingsRow).values(
                            id=1, revision=1, settings_json=ExecutionSettings().model_dump_json()
                        )
                    )
                connection.exec_driver_sql(f"PRAGMA user_version={SCHEMA_VERSION}")

    @staticmethod
    def _normalize_job_timestamps(connection) -> None:
        # Page by the unchanged primary key so large histories do not need to be
        # loaded together, and updates cannot move rows across page boundaries.
        last_id = None
        while True:
            statement = (
                select(JobRow.job_id, JobRow.created_at, JobRow.started_at, JobRow.completed_at)
                .order_by(JobRow.job_id)
                .limit(1000)
            )
            if last_id is not None:
                statement = statement.where(JobRow.job_id > last_id)
            rows = connection.execute(statement).all()
            if not rows:
                return
            for row in rows:
                normalized = {
                    name: utc_timestamp(datetime.fromisoformat(getattr(row, name)))
                    for name in ("created_at", "started_at", "completed_at")
                    if getattr(row, name) is not None
                }
                changed = {
                    name: value for name, value in normalized.items() if getattr(row, name) != value
                }
                if changed:
                    connection.execute(
                        update(JobRow).where(JobRow.job_id == row.job_id).values(**changed)
                    )
            last_id = rows[-1].job_id

    def close(self) -> None:
        self.engine.dispose()

    def settings(self) -> tuple[int, ExecutionSettings]:
        with Session(self.engine) as session:
            row = session.get(SettingsRow, 1)
            if row is None:
                raise RuntimeError("설정이 초기화되지 않았습니다.")
            return row.revision, ExecutionSettings.model_validate_json(row.settings_json)

    def patch_settings(self, patch: SettingsPatch) -> tuple[int, ExecutionSettings]:
        with Session(self.engine) as session:
            session.exec(text("BEGIN IMMEDIATE"))
            row = session.get(SettingsRow, 1)
            if row is None:
                raise RuntimeError("설정이 초기화되지 않았습니다.")
            if row.revision != patch.expected_revision:
                raise ServiceError(
                    "SETTINGS_CONFLICT", "설정이 변경되었습니다. 다시 조회해 주세요."
                )
            values = (
                ExecutionSettings.model_validate_json(row.settings_json).model_dump()
                | patch.changes()
            )
            if "local_stt_provider" in patch.changes():
                local = values["local_stt_provider"] == "v1"
                if "cloud_stt_provider" in patch.changes() and values["cloud_stt_provider"] != (
                    "none" if local else "mock"
                ):
                    raise ServiceError(
                        "INVALID_REQUEST", "로컬 STT와 외부 STT 설정의 조합을 확인해 주세요."
                    )
                values.update(
                    pipeline_mode="local" if local else "mock",
                    cloud_stt_provider="none" if local else "mock",
                    billing_policy_version="no-external-v1" if local else "mock-15s-v1",
                    local_engine_revision=None,
                )
                if not local and "llm_provider" not in patch.changes():
                    values["llm_provider"] = "none"
            values["llm_profile_revision"] = None
            if values["local_stt_provider"] == "v1":
                values["billing_policy_version"] = (
                    "vertex-llm-v1"
                    if values["llm_provider"] == "vertex_gemini"
                    else "no-external-v1"
                )
            try:
                updated = ExecutionSettings.model_validate(values)
            except ValidationError as exc:
                raise ServiceError(
                    "INVALID_REQUEST", "제공사 설정의 조합을 확인해 주세요."
                ) from exc
            row.revision += 1
            row.settings_json = updated.model_dump_json()
            revision = row.revision
            session.add(row)
            session.commit()
            return revision, updated

    def register(
        self,
        job: JobRow,
        file: JobFileRow,
        *,
        local_engine_revision: str | None = None,
        llm_profile_revision: str | None = None,
        llm_profile_revisions: dict[str, str] | None = None,
    ) -> JobRow:
        with Session(self.engine, expire_on_commit=False) as session:
            session.exec(text("BEGIN IMMEDIATE"))
            settings = session.get(SettingsRow, 1)
            if settings is None:
                raise RuntimeError("설정이 초기화되지 않았습니다.")
            job.settings_revision = settings.revision
            execution = ExecutionSettings.model_validate_json(settings.settings_json)
            if execution.pipeline_mode == "local":
                if not local_engine_revision:
                    raise ServiceError(
                        "ENGINE_UNAVAILABLE", "로컬 전사 실행체가 설정되지 않았습니다.", True
                    )
                execution = execution.model_copy(
                    update={"local_engine_revision": local_engine_revision}
                )
            if execution.llm_provider != "none":
                if llm_profile_revisions is not None:
                    llm_profile_revision = llm_profile_revisions.get(execution.llm_provider)
                if not llm_profile_revision:
                    raise ServiceError(
                        "LLM_UNAVAILABLE", "선택한 LLM 실행체가 설정되지 않았습니다.", True
                    )
                execution = execution.model_copy(
                    update={"llm_profile_revision": llm_profile_revision}
                )
            job.pipeline_mode = execution.pipeline_mode
            job.settings_snapshot_json = execution.model_dump_json()
            session.add(job)
            session.flush()
            session.add(file)
            session.commit()
            return job

    def get_job(self, job_id: str) -> JobRow:
        with Session(self.engine) as session:
            row = session.get(JobRow, job_id)
            if row is None:
                raise ServiceError("JOB_NOT_FOUND", "해당 작업을 찾을 수 없습니다.")
            return row

    def list_jobs(self, limit: int, offset: int) -> list[JobRow]:
        with Session(self.engine) as session:
            return list(
                session.exec(
                    select(JobRow)
                    .order_by(JobRow.created_at.desc(), JobRow.job_id.desc())
                    .offset(offset)
                    .limit(limit)
                ).all()
            )

    def file(self, job_id: str, role: str) -> JobFileRow:
        with Session(self.engine) as session:
            row = session.get(JobFileRow, (job_id, role))
            if row is None:
                raise ServiceError("STORAGE_ERROR", "작업 파일 저장 정보를 찾을 수 없습니다.")
            return row

    def start_worker(self, worker_id: str) -> None:
        """Caller must hold the lifetime worker lock before recovering running jobs."""
        now = utc_now()
        interrupted = ErrorInfo(
            code="WORKER_INTERRUPTED", message="워커 중단으로 작업이 종료됐습니다.", retryable=False
        )
        with Session(self.engine) as session:
            session.exec(text("BEGIN IMMEDIATE"))
            for job in session.exec(select(JobRow).where(JobRow.status == "running")).all():
                if job.timings_json is not None:
                    report = JobTimings.model_validate_json(job.timings_json)
                    report.recover(now)
                    job.timings_json = report.model_dump_json()
                    session.add(job)
            session.flush()
            session.exec(
                update(JobRow)
                .where(JobRow.status == "running")
                .values(
                    status="completed",
                    outcome="failure",
                    completed_at=now,
                    error_json=interrupted.model_dump_json(),
                )
            )
            row = session.get(WorkerRuntimeRow, 1)
            if row is None:
                row = WorkerRuntimeRow(worker_id=worker_id, started_at=now, last_seen_at=now)
            else:
                row.worker_id, row.started_at, row.last_seen_at, row.online = (
                    worker_id,
                    now,
                    now,
                    True,
                )
            session.add(row)
            session.commit()

    def worker_heartbeat(self, worker_id: str, *, online: bool = True) -> None:
        with Session(self.engine) as session:
            session.exec(text("BEGIN IMMEDIATE"))
            result = session.exec(
                update(WorkerRuntimeRow)
                .where(WorkerRuntimeRow.id == 1, WorkerRuntimeRow.worker_id == worker_id)
                .values(last_seen_at=utc_now(), online=online)
            )
            if result.rowcount != 1:
                raise RuntimeError("워커 소유자가 변경됐습니다.")
            session.commit()

    def worker_runtime(self) -> WorkerRuntimeRow | None:
        with Session(self.engine) as session:
            return session.get(WorkerRuntimeRow, 1)

    def claim(self, worker_id: str) -> JobRow | None:
        with Session(self.engine, expire_on_commit=False) as session:
            session.exec(text("BEGIN IMMEDIATE"))
            if session.exec(
                select(JobRow.job_id).where(JobRow.status == "running").limit(1)
            ).first():
                return None
            row = session.exec(
                select(JobRow)
                .where(JobRow.status == "queued")
                .order_by(JobRow.created_at, JobRow.job_id)
                .limit(1)
            ).first()
            if row is None:
                return None
            row.status, row.started_at, row.progress_percent = "running", utc_now(), None
            row.worker_id = worker_id
            session.add(row)
            session.commit()
            return row

    def fail(self, job_id: str, worker_id: str, error: ErrorInfo) -> bool:
        with Session(self.engine) as session:
            session.exec(text("BEGIN IMMEDIATE"))
            result = session.exec(
                update(JobRow)
                .where(
                    JobRow.job_id == job_id,
                    JobRow.status == "running",
                    JobRow.worker_id == worker_id,
                )
                .values(
                    status="completed",
                    outcome="failure",
                    completed_at=utc_now(),
                    error_json=error.model_dump_json(),
                )
            )
            session.commit()
            return result.rowcount == 1

    def complete(self, worker_id: str, result: PipelineResult, files: list[JobFileRow]) -> None:
        with Session(self.engine) as session:
            session.exec(text("BEGIN IMMEDIATE"))
            row = session.get(JobRow, str(result.job_id))
            if row is None or row.status != "running" or row.worker_id != worker_id:
                raise RuntimeError("작업을 완료할 권한이 없습니다.")
            for ordinal, segment in enumerate(result.segments):
                session.add(
                    SegmentRow(
                        job_id=row.job_id,
                        segment_id=segment.segment_id,
                        ordinal=ordinal,
                        start_ms=segment.start_ms,
                        end_ms=segment.end_ms,
                        payload_json=segment.model_dump_json(),
                    )
                )
            for window in result.windows:
                session.add(
                    WindowRow(
                        job_id=row.job_id,
                        window_id=window.window_id,
                        payload_json=window.model_dump_json(),
                    )
                )
            for file in files:
                session.add(file)
            row.duration_ms = result.duration_ms
            row.metrics_json = result.metrics.model_dump_json()
            row.cost_json = result.cost.model_dump_json()
            row.status, row.outcome = "completed", result.outcome
            row.completed_at, row.progress_percent, row.error_json = utc_now(), 100, None
            session.add(row)
            session.commit()

    def record_external_usage(self, job_id: str, worker_id: str, usage: ExternalLlmUsage) -> None:
        with Session(self.engine) as session:
            session.exec(text("BEGIN IMMEDIATE"))
            row = session.get(JobRow, job_id)
            if row is None or row.status != "running" or row.worker_id != worker_id:
                raise ServiceError(
                    "STORAGE_ERROR", "외부 요청 사용 기록을 저장할 작업 소유권이 없습니다."
                )
            row.cost_json = Cost.for_external_usage(usage).model_dump_json()
            session.add(row)
            session.commit()

    def record_timings(self, job_id: str, worker_id: str, report: JobTimings) -> None:
        with Session(self.engine) as session:
            session.exec(text("BEGIN IMMEDIATE"))
            row = session.get(JobRow, job_id)
            if (
                row is None
                or row.worker_id != worker_id
                or row.status not in {"running", "completed"}
            ):
                raise RuntimeError("작업 시간 기록 소유권이 없습니다.")
            row.timings_json = report.model_dump_json()
            session.add(row)
            session.commit()
