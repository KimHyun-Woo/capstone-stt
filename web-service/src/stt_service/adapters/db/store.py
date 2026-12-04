import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import get_args
from uuid import uuid4

import portalocker
from pydantic import ValidationError
from sqlalchemy import and_, event, func, or_, text, update
from sqlmodel import Session, create_engine, select

from stt_service.domain.intake import UploadReceipt, effective_settings
from stt_service.domain.llm import ExternalLlmUsage
from stt_service.domain.models import (
    ErrorInfo,
    ExecutionSettings,
    JobListStatus,
    Outcome,
    ServiceError,
    SettingsPatch,
    utc_now,
    utc_timestamp,
)
from stt_service.domain.results import Cost, PipelineResult
from stt_service.domain.resume import ResumePlan, state_revision
from stt_service.domain.timing import JobTimings

from .migrations import initialize_tables
from .models import (
    CheckpointRow,
    JobFileRow,
    JobRow,
    QueueCounterRow,
    RequestKeyRow,
    ResumeRequestRow,
    SegmentRow,
    SettingsRow,
    WindowRow,
    WorkerRuntimeRow,
)
from .requests import finish, replay, request_for_lease

SCHEMA_VERSION = 10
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
                if version not in range(SCHEMA_VERSION + 1) or (version == 0 and tables):
                    raise RuntimeError("지원하지 않는 DB 스키마입니다. 기존 데이터는 유지됩니다.")
                connection.exec_driver_sql("PRAGMA journal_mode=WAL")
                connection.commit()
                rebuilding = 0 < version < 7
                if rebuilding:
                    connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
                    connection.commit()
                try:
                    with connection.begin():
                        connection.exec_driver_sql("BEGIN IMMEDIATE")
                        initialize_tables(connection, version, self._normalize_job_timestamps)
                        connection.exec_driver_sql(f"PRAGMA user_version={SCHEMA_VERSION}")
                finally:
                    if rebuilding:
                        connection.exec_driver_sql("PRAGMA foreign_keys=ON")
                        connection.commit()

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

    def patch_settings(
        self, patch: SettingsPatch, *, execution_validator=None
    ) -> tuple[int, ExecutionSettings]:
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
                local = values["local_stt_provider"] in {"v1", "resident", "v2"}
                values.update(
                    pipeline_mode="local" if local else "mock",
                    billing_policy_version="no-external-v1" if local else "mock-15s-v1",
                    local_engine_revision=None,
                )
                if "cloud_stt_provider" not in patch.changes():
                    values["cloud_stt_provider"] = "none" if local else "mock"
                if not local and "llm_provider" not in patch.changes():
                    values["llm_provider"] = "none"
            values["llm_profile_revision"] = None
            values["vertex_connection_version"] = None
            if values["local_stt_provider"] in {"v1", "resident", "v2"}:
                values["billing_policy_version"] = (
                    "clova-estimated-15s-v1"
                    if values["cloud_stt_provider"] == "clova"
                    else "vertex-audio-v1"
                    if values["audio_review_provider"] == "vertex_gemini_live"
                    else "vertex-llm-v1"
                    if values["llm_provider"] == "vertex_gemini"
                    else "no-external-v1"
                )
            try:
                updated = ExecutionSettings.model_validate(values)
            except ValidationError as exc:
                raise ServiceError(
                    "INVALID_REQUEST", "제공사 설정의 조합을 확인해 주세요."
                ) from exc
            if execution_validator is not None:
                execution_validator(session, updated)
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
        admission=None,
        duplicate_policy="reject",
        request_fingerprint=None,
        reservation_id=None,
        execution_resolver=None,
        confirm_clova_audio=False,
        confirm_gemini_audio=False,
        confirm_vertex_version=None,
        enable_gap_slots=False,
        audio_review_profile=None,
    ) -> JobRow:
        with Session(self.engine, expire_on_commit=False) as session:
            session.exec(text("BEGIN IMMEDIATE"))
            settings = session.get(SettingsRow, 1)
            if settings is None:
                raise RuntimeError("설정이 초기화되지 않았습니다.")
            job.settings_revision = settings.revision
            execution = ExecutionSettings.model_validate_json(settings.settings_json).for_new_jobs()
            if execution_resolver is not None:
                execution = execution_resolver(session, execution)
            live = execution.audio_review_provider == "vertex_gemini_live"
            if live:
                audio_review_profile = execution.audio_review_profile
            if (live and not execution.vertex_connection_version) or confirm_vertex_version != (
                execution.vertex_connection_version if live else None
            ):
                raise ServiceError(
                    "EXTERNAL_CONFIRMATION_REQUIRED",
                    "적용된 Vertex 연결·호출 한도를 확인한 뒤 다시 제출해 주세요.",
                )
            if execution.audio_review_provider != "none":
                if confirm_clova_audio:
                    raise ServiceError(
                        "EXTERNAL_CONFIRMATION_REQUIRED",
                        "Gemini 음성 검수 설정으로 변경되었습니다. 제출 설정을 다시 확인해 주세요.",
                    )
                if live and not confirm_gemini_audio:
                    raise ServiceError(
                        "EXTERNAL_CONFIRMATION_REQUIRED",
                        "Gemini 음성·전사 문맥 전송 범위를 확인해 주세요.",
                    )
                if audio_review_profile is None:
                    raise ServiceError(
                        "ENGINE_UNAVAILABLE", "Gemini 음성 검수 실행체가 준비되지 않았습니다."
                    )
                execution = execution.model_copy(
                    update={
                        "audio_review_profile": audio_review_profile,
                        "gemini_audio_confirmed": live,
                        "enable_gap_slots": enable_gap_slots,
                    }
                )
            elif confirm_gemini_audio or enable_gap_slots:
                raise ServiceError(
                    "EXTERNAL_CONFIRMATION_REQUIRED",
                    "Gemini 음성 검수 설정이 변경되었습니다. 제출 설정을 다시 확인해 주세요.",
                )
            if execution.cloud_stt_provider == "clova":
                if execution.budget_ratio > 0 and not confirm_clova_audio:
                    raise ServiceError(
                        "EXTERNAL_CONFIRMATION_REQUIRED",
                        "CLOVA 음성 전송과 과금 가능성을 확인해 주세요.",
                    )
                execution = execution.model_copy(
                    update={"clova_audio_confirmed": confirm_clova_audio}
                )
            if execution.pipeline_mode == "local":
                if not local_engine_revision:
                    raise ServiceError(
                        "ENGINE_UNAVAILABLE", "로컬 전사 실행체가 설정되지 않았습니다.", True
                    )
                execution = execution.model_copy(
                    update={"local_engine_revision": local_engine_revision}
                )
            if execution.llm_provider != "none":
                if execution.vertex_connection_version is not None:
                    llm_profile_revision = execution.llm_profile_revision
                elif llm_profile_revisions is not None:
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
            if duplicate_policy == "reject":
                self._check_duplicate(session, job, file)
            if admission is not None:
                admission(session, job)
            if job.status == "queued":
                job.queue_sequence = self._next_sequence(session)
            session.add(job)
            session.flush()
            session.add(file)
            request = request_for_lease(session, reservation_id) if reservation_id else None
            if request is not None:
                if (
                    request.job_id is not None
                    or request_fingerprint is None
                    or request.creator_principal != job.creator_principal
                ):
                    raise ServiceError("STORAGE_ERROR", "신규 접수 요청 연결이 올바르지 않습니다.")
                finish(session, request, job, request_fingerprint)
            session.commit()
            return job

    @staticmethod
    def _check_duplicate(session, job, file):
        candidates = session.exec(
            select(JobRow)
            .where(
                JobRow.creator_principal == job.creator_principal,
                JobRow.sha256 == job.sha256,
                JobRow.size_bytes == job.size_bytes,
                or_(
                    JobRow.status.in_(["queued", "running"]),
                    and_(
                        JobRow.status == "completed",
                        JobRow.outcome.in_(["success", "partial_success"]),
                    ),
                ),
            )
            .order_by(JobRow.queue_sequence, JobRow.job_id)
            .execution_options(yield_per=100)
        )
        for existing in candidates:
            source = session.get(JobFileRow, (existing.job_id, "input"))
            if source is None:
                raise ServiceError("STORAGE_ERROR", "기존 작업의 입력 참조를 확인할 수 없습니다.")
            if Path(source.relative_path).suffix.lower() == Path(
                file.relative_path
            ).suffix.lower() and effective_settings(
                existing.settings_snapshot_json
            ) == effective_settings(job.settings_snapshot_json):
                raise ServiceError(
                    "DUPLICATE_FILE",
                    "동일한 파일과 실행 설정의 작업이 있습니다. 기존 작업을 확인하거나 처음부터 다시 전사를 선택해 주세요.",
                    existing_job_id=existing.job_id,
                )

    def upload_replay(self, reservation_id, fingerprint):
        with Session(self.engine) as session:
            return replay(session, request_for_lease(session, reservation_id), fingerprint)

    def creation_receipt(self, principal, scope, key, fingerprint):
        with Session(self.engine) as session:
            return replay(session, session.get(RequestKeyRow, (principal, scope, key)), fingerprint)

    def get_job(self, job_id: str) -> JobRow:
        with Session(self.engine) as session:
            row = session.get(JobRow, job_id)
            if row is None:
                raise ServiceError("JOB_NOT_FOUND", "해당 작업을 찾을 수 없습니다.")
            return row

    @staticmethod
    def _job_page_query(limit: int, offset: int):
        return (
            select(JobRow)
            .order_by(JobRow.created_at.desc(), JobRow.job_id.desc())
            .offset(offset)
            .limit(limit)
        )

    def list_jobs(self, limit: int, offset: int) -> list[JobRow]:
        with Session(self.engine) as session:
            return list(session.exec(self._job_page_query(limit, offset)).all())

    def job_page(
        self, limit: int, offset: int, *, query: str, status: JobListStatus | None,
        locate: str | None = None,
    ) -> tuple[list[JobRow], int, int, int]:
        filters = []
        if query:
            filters.append(func.instr(func.lower(JobRow.original_filename), func.lower(query)) > 0)
        if status in get_args(Outcome):
            filters.append(JobRow.outcome == status)
        elif status is not None:
            filters.append(JobRow.status == status)
        count = select(func.count()).select_from(JobRow)
        with Session(self.engine) as session:
            # Start the SQLite read transaction before the first SELECT so the counts and rows share a snapshot.
            session.exec(text("BEGIN"))
            overall_total = session.exec(count).one()
            total = session.exec(count.where(*filters)).one() if filters else overall_total
            if locate:
                created = session.exec(
                    select(JobRow.created_at).where(JobRow.job_id == locate, *filters)
                ).one_or_none()
                if created is None:
                    offset = min(offset, max(0, total - 1) // limit * limit)
                else:
                    # Follow the same newest-first ordering as _job_page_query.
                    before = or_(JobRow.created_at > created,
                                 and_(JobRow.created_at == created, JobRow.job_id > locate))
                    offset = session.exec(count.where(*filters, before)).one() // limit * limit
            if offset >= total:
                return [], total, overall_total, offset
            rows = session.exec(self._job_page_query(limit, offset).where(*filters)).all()
            return list(rows), total, overall_total, offset

    def result_files(self, job_ids: list[str]) -> dict[str, JobFileRow]:
        with Session(self.engine) as session:
            files = session.exec(
                select(JobFileRow).where(
                    JobFileRow.role == "result_json", JobFileRow.job_id.in_(job_ids)
                )
            )
            return {file.job_id: file for file in files}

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
                    workspace_reserved_bytes=0,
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
                .order_by(JobRow.queue_sequence)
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
                    workspace_reserved_bytes=0,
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
            row.workspace_reserved_bytes = 0
            row.warnings_json = json.dumps([warning.model_dump() for warning in result.warnings])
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

    def record_checkpoint(self, checkpoint: CheckpointRow, worker_id: str) -> None:
        with Session(self.engine) as session:
            session.exec(text("BEGIN IMMEDIATE"))
            job = session.get(JobRow, checkpoint.job_id)
            if job is None or job.status != "running" or job.worker_id != worker_id:
                raise RuntimeError("단계 결과를 저장할 작업 소유권이 없습니다.")
            # Primary key uniqueness makes completed units immutable.
            session.add(checkpoint)
            session.commit()

    def checkpoints(self, job_id: str) -> list[CheckpointRow]:
        with Session(self.engine) as session:
            return list(
                session.exec(
                    select(CheckpointRow)
                    .where(CheckpointRow.job_id == job_id)
                    .order_by(CheckpointRow.stage, CheckpointRow.unit_id)
                ).all()
            )

    @staticmethod
    def _resume_state(session, job_id: str, principal: str):
        chain, visited = [], set()
        current = job_id
        while current:
            if current in visited:
                raise ServiceError("RESUME_NOT_AVAILABLE", "작업 계보에 순환 참조가 있습니다.")
            visited.add(current)
            row = session.get(JobRow, current)
            if row is None or row.creator_principal != principal:
                raise ServiceError("JOB_NOT_FOUND", "해당 작업을 찾을 수 없습니다.")
            chain.append(row)
            current = row.parent_job_id
        root_id = chain[-1].job_id
        if any(row.root_job_id not in (None, root_id) for row in chain):
            raise ServiceError("RESUME_NOT_AVAILABLE", "작업의 원본 계보가 일치하지 않습니다.")
        lineage = list(
            session.exec(
                select(JobRow)
                .where(
                    (JobRow.root_job_id == root_id) | (JobRow.job_id == root_id),
                    JobRow.creator_principal == principal,
                )
                .order_by(JobRow.job_id)
            ).all()
        )
        checkpoints = list(
            session.exec(
                select(CheckpointRow)
                .where(CheckpointRow.job_id.in_(visited))
                .order_by(CheckpointRow.job_id, CheckpointRow.stage, CheckpointRow.unit_id)
            ).all()
        )
        return {"chain": chain, "lineage": lineage, "checkpoints": checkpoints}

    def resume_state(self, job_id: str, principal: str = "local"):
        with Session(self.engine) as session:
            return self._resume_state(session, job_id, principal)

    @staticmethod
    def _resume_replay(session, parent_id, principal, key, request_fingerprint):
        common = session.get(RequestKeyRow, (principal, f"/v1/jobs/{parent_id}/resume", key))
        if common is not None:
            return replay(session, common, request_fingerprint).job
        request = session.get(ResumeRequestRow, (principal, parent_id, key))
        if request is None:
            return None
        if request.fingerprint != request_fingerprint:
            raise ServiceError("IDEMPOTENCY_CONFLICT", "같은 재개 요청 키의 내용이 다릅니다.")
        row = session.get(JobRow, request.job_id)
        if row is None:
            raise ServiceError("STORAGE_ERROR", "재개 요청과 작업 연결이 유실됐습니다.")
        return row

    def resume_replay(self, parent_id, principal, key, request_fingerprint):
        with Session(self.engine) as session:
            return self._resume_replay(session, parent_id, principal, key, request_fingerprint)

    def enqueue_resume(
        self,
        plan: ResumePlan,
        principal: str,
        key: str,
        request_fingerprint: str,
        admission=None,
        return_receipt=False,
    ):
        """Atomically register or replay a child under the common admission constraints."""
        with Session(self.engine, expire_on_commit=False) as session:
            session.exec(text("BEGIN IMMEDIATE"))
            existing = self._resume_replay(
                session, plan.parent_job_id, principal, key, request_fingerprint
            )
            if existing is not None:
                return (
                    replay(
                        session,
                        session.get(
                            RequestKeyRow, (principal, f"/v1/jobs/{plan.parent_job_id}/resume", key)
                        ),
                        request_fingerprint,
                    )
                    if return_receipt
                    else existing
                )
            state = self._resume_state(session, plan.parent_job_id, principal)
            parent = state["chain"][0]
            active = next(
                (
                    row
                    for row in state["lineage"]
                    if row.parent_job_id and row.status in {"queued", "running"}
                ),
                None,
            )
            if active:
                raise ServiceError(
                    "RESUME_IN_PROGRESS",
                    "원본 계보에 이미 대기·실행 중인 재개 작업이 있습니다.",
                    existing_job_id=active.job_id,
                )
            if parent.status != "completed" or parent.outcome not in {"failure", "partial_success"}:
                raise ServiceError(
                    "RESUME_NOT_AVAILABLE", "실패로 종료된 작업만 재개할 수 있습니다."
                )
            if state_revision(state) != plan.state_revision:
                raise ServiceError(
                    "RESUME_PLAN_CHANGED", "재개 계획이 변경됐습니다. 다시 확인해 주세요."
                )
            input_file = session.get(JobFileRow, (parent.job_id, "input"))
            if input_file is None:
                raise ServiceError("RESUME_NOT_AVAILABLE", "보존된 입력 파일 참조가 없습니다.")
            from stt_service.domain.timing import JobTimings

            child = JobRow(
                job_id=str(uuid4()),
                creator_principal=principal,
                original_filename=parent.original_filename,
                size_bytes=parent.size_bytes,
                sha256=parent.sha256,
                format_name=parent.format_name,
                duration_ms=plan.input_duration_ms,
                status="queued",
                progress_percent=0,
                pipeline_mode=parent.pipeline_mode,
                settings_revision=parent.settings_revision,
                settings_snapshot_json=parent.settings_snapshot_json,
                created_at=utc_now(),
                timings_json=JobTimings().model_dump_json(),
                parent_job_id=parent.job_id,
                root_job_id=plan.root_job_id,
                resume_plan_json=plan.model_dump_json(),
            )
            if admission is not None:
                admission(session, child)
            child.queue_sequence = self._next_sequence(session)
            session.add(child)
            session.flush()
            session.add(
                JobFileRow(
                    job_id=child.job_id,
                    role="input",
                    relative_path=input_file.relative_path,
                    size_bytes=input_file.size_bytes,
                    sha256=input_file.sha256,
                    source_job_id=input_file.source_job_id or input_file.job_id,
                )
            )
            session.add(
                ResumeRequestRow(
                    creator_principal=principal,
                    parent_job_id=parent.job_id,
                    request_key=key,
                    fingerprint=request_fingerprint,
                    job_id=child.job_id,
                )
            )
            finish(
                session,
                RequestKeyRow(
                    creator_principal=principal,
                    scope=f"/v1/jobs/{parent.job_id}/resume",
                    request_key=key,
                ),
                child,
                request_fingerprint,
                resumed=True,
            )
            session.commit()
            return UploadReceipt.created(child) if return_receipt else child

    @staticmethod
    def _next_sequence(session):
        counter = session.get(QueueCounterRow, 1)
        if counter is None or counter.next_sequence >= 2**63 - 1:
            raise ServiceError("STORAGE_ERROR", "작업 접수 순번을 발급할 수 없습니다.")
        value = counter.next_sequence
        counter.next_sequence += 1
        session.add(counter)
        return value

    def queue_positions(self):
        with Session(self.engine) as session:
            ids = session.exec(
                select(JobRow.job_id)
                .where(JobRow.status == "queued")
                .order_by(JobRow.queue_sequence)
            ).all()
            return {job_id: number for number, job_id in enumerate(ids, 1)}

    def cancel(self, job_id: str) -> JobRow:
        with Session(self.engine, expire_on_commit=False) as session:
            session.exec(text("BEGIN IMMEDIATE"))
            job = session.get(JobRow, job_id)
            if job is None:
                raise ServiceError("JOB_NOT_FOUND", "해당 작업을 찾을 수 없습니다.")
            if job.status == "cancelled":
                return job
            if job.status != "queued":
                raise ServiceError("JOB_NOT_CANCELLABLE", "대기 중인 작업만 취소할 수 있습니다.")
            job.status, job.outcome = "cancelled", None
            job.started_at, job.completed_at = None, utc_now()
            job.workspace_reserved_bytes = 0
            job.error_json = None
            session.add(job)
            session.commit()
            return job
