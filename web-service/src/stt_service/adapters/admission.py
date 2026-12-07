"""SQLite reservations + per-request OS locks for bounded, recoverable intake."""

import logging
import os
import shutil
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

import anyio
import portalocker
from asyncer import asyncify
from sqlmodel import Session, select, text

from stt_service.config import RuntimeConfig
from stt_service.domain.intake import UPLOAD_SCOPE, validate_key
from stt_service.domain.models import ExecutionSettings, ServiceError, utc_now

from .db.models import IntakeReservationRow, JobFileRow, JobRow, RequestKeyRow, SettingsRow
from .db.requests import request_for_lease

logger = logging.getLogger(__name__)


@dataclass
class IntakeLease:
    manager: "AdmissionControl"
    reservation_id: str
    lock: object
    file_bound: int
    closed: bool = False
    replaying: bool = False
    principal: str = "local"

    @property
    def directory(self):
        return self.manager.directory("uploads", self.reservation_id)

    def expand(self, observed_bytes):
        wanted = min(self.manager.config.max_file_bytes, observed_bytes)
        if wanted > self.file_bound:
            bound = min(self.manager.config.max_file_bytes, max(wanted, self.file_bound * 2, 65536))
            self.manager.expand(self.reservation_id, bound)
            self.file_bound = bound

    def attach(self, job_id):
        with Session(self.manager.store.engine) as session:
            session.exec(text("BEGIN IMMEDIATE"))
            row = session.get(IntakeReservationRow, self.reservation_id)
            if row is None or row.registered or row.staging_job_id is not None:
                raise ServiceError(
                    "STORAGE_ERROR", "접수 예약과 파일 저장 정보가 일치하지 않습니다."
                )
            row.staging_job_id = job_id
            session.add(row)
            session.commit()

    def commit(self, session, job):
        self.manager.commit_upload(session, job, self.reservation_id)

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.manager.retire(self.reservation_id)
        finally:
            self.lock.release()
            self.manager.remove_lock_file(self.reservation_id)


class AdmissionControl:
    def __init__(self, config: RuntimeConfig, store):
        self.config, self.store = config, store
        self.root = config.data_dir.resolve()

    def directory(self, category, identifier):
        if str(UUID(identifier)) != identifier:
            raise ServiceError("STORAGE_ERROR", "잘못된 관리 파일 식별자입니다.")
        base = (self.root / category).resolve()
        target = (base / identifier).resolve()
        if target.parent != base:
            raise ServiceError("STORAGE_ERROR", "잘못된 관리 디렉터리입니다.")
        return target

    def lock_path(self, identifier):
        folder = self.root / "runtime" / "intake"
        folder.mkdir(parents=True, exist_ok=True)
        if str(UUID(identifier)) != identifier:
            raise ServiceError("STORAGE_ERROR", "잘못된 접수 식별자입니다.")
        return folder / f"{identifier}.lock"

    def remove_lock_file(self, identifier):
        try:
            self.lock_path(identifier).unlink(missing_ok=True)
        except OSError:
            pass

    def work_bytes(self, settings):
        if settings.pipeline_mode == "mock":
            return 1024**2
        profile = self.config.local_engine
        maximum = (
            min(self.config.max_duration_ms, profile.max_duration_ms)
            if profile
            else self.config.max_duration_ms
        )
        stdout = profile.max_stdout_bytes if profile else 32 * 1024**2
        return 2 * maximum * 32 + 16 * stdout + 64 * 1024**2

    def inventory(self):
        files, jobs, uploads, total = {}, {}, {}, 0
        for category, groups in (("jobs", jobs), ("uploads", uploads)):
            base = self.root / category
            for directory, _dirs, names in os.walk(base, followlinks=False):
                for name in names:
                    path = Path(directory) / name
                    try:
                        if path.is_symlink():
                            continue
                        size = path.stat().st_size
                    except FileNotFoundError:
                        continue
                    relative = path.relative_to(self.root)
                    files[relative.as_posix()] = size
                    total += size
                    if len(relative.parts) >= 3:
                        owner = relative.parts[1]
                        groups[owner] = groups.get(owner, 0) + size
        for name in ("service.sqlite3", "service.sqlite3-wal", "service.sqlite3-shm"):
            try:
                total += (self.root / name).stat().st_size
            except FileNotFoundError:
                pass
        return total, files, jobs, uploads

    def snapshot(self, session):
        total, files, job_sizes, upload_sizes = self.inventory()
        active = list(
            session.exec(select(JobRow).where(JobRow.status.in_(["queued", "running"]))).all()
        )
        reservations = list(session.exec(select(IntakeReservationRow)).all())
        inputs = (
            {
                row.job_id: row
                for row in session.exec(
                    select(JobFileRow).where(
                        JobFileRow.role == "input",
                        JobFileRow.job_id.in_([job.job_id for job in active]),
                    )
                ).all()
            }
            if active
            else {}
        )
        unused = 0
        for job in active:
            budget = job.workspace_reserved_bytes or self.work_bytes(
                ExecutionSettings.model_validate_json(job.settings_snapshot_json)
            )
            own_input = inputs.get(job.job_id)
            own_size = (
                files.get(own_input.relative_path, 0)
                if own_input and own_input.source_job_id is None
                else 0
            )
            derived = max(0, job_sizes.get(job.job_id, 0) - own_size)
            unused += max(0, budget - derived)
        for row in reservations:
            resident = upload_sizes.get(row.reservation_id, 0) + job_sizes.get(
                row.staging_job_id, 0
            )
            unused += max(0, row.reserved_bytes - resident)
        return {
            "stored_bytes": total,
            "reserved_bytes": unused,
            "accounted_bytes": total + unused,
            "free_disk_bytes": shutil.disk_usage(self.root).free,
            "queued_count": sum(job.status == "queued" for job in active),
            "running_count": sum(job.status == "running" for job in active),
            "reserved_count": sum(not row.registered and not row.replaying for row in reservations),
            "active_uploads": len(reservations),
            "_job_sizes": job_sizes,
            "_files": files,
        }

    def check_storage(self, state, delta):
        if state["accounted_bytes"] + delta > self.config.max_stored_bytes or (
            state["free_disk_bytes"]
            < max(0, state["reserved_bytes"] + delta) + self.config.min_free_disk_bytes
        ):
            raise ServiceError(
                "STORAGE_CAPACITY_EXCEEDED",
                "관리 데이터 한도 또는 디스크 여유 공간이 부족합니다.",
                True,
            )

    def open(self, bound, request_key=None, principal="local", scope=UPLOAD_SCOPE):
        validate_key(request_key)
        self.recover()
        identifier = str(uuid4())
        lock = portalocker.Lock(
            str(self.lock_path(identifier)),
            timeout=0,
            flags=portalocker.LOCK_EX | portalocker.LOCK_NB,
        )
        lock.acquire()
        directory = self.directory("uploads", identifier)
        try:
            directory.mkdir()
            with Session(self.store.engine) as session:
                session.exec(text("BEGIN IMMEDIATE"))
                request = (
                    session.get(RequestKeyRow, (principal, scope, request_key))
                    if request_key
                    else None
                )
                if request is not None and request.reservation_id is not None:
                    raise ServiceError(
                        "REQUEST_IN_PROGRESS",
                        "같은 요청 키의 접수가 진행 중입니다. 같은 키로 다시 확인해 주세요.",
                        True,
                    )
                replaying = request is not None and request.job_id is not None
                state = self.snapshot(session)
                if (
                    not replaying
                    and state["queued_count"] + state["reserved_count"]
                    >= self.config.max_pending_jobs
                ):
                    raise ServiceError(
                        "QUEUE_FULL", "접수 중·대기 작업이 한도에 도달했습니다.", True
                    )
                if state["active_uploads"] >= self.config.max_concurrent_uploads:
                    raise ServiceError(
                        "REQUEST_LIMIT_EXCEEDED", "동시 업로드 한도에 도달했습니다.", True
                    )
                settings = ExecutionSettings.model_validate_json(
                    session.get(SettingsRow, 1).settings_json
                )
                work = 0 if replaying else self.work_bytes(settings)
                bound = min(
                    self.config.max_file_bytes,
                    bound if bound is not None else self.config.max_file_bytes,
                )
                budget = 2 * bound + work
                self.check_storage(state, budget)
                session.add(
                    IntakeReservationRow(
                        reservation_id=identifier,
                        file_bound=bound,
                        work_bytes=work,
                        reserved_bytes=budget,
                        created_at=utc_now(),
                        replaying=replaying,
                    )
                )
                session.flush()
                if request_key:
                    request = request or RequestKeyRow(
                        creator_principal=principal, scope=scope, request_key=request_key
                    )
                    request.reservation_id = identifier
                    session.add(request)
                session.commit()
            return IntakeLease(
                self, identifier, lock, bound, replaying=replaying, principal=principal
            )
        except BaseException:
            try:
                if directory.exists():
                    directory.rmdir()
            finally:
                lock.release()
                self.remove_lock_file(identifier)
            raise

    def expand(self, identifier, bound):
        with Session(self.store.engine) as session:
            session.exec(text("BEGIN IMMEDIATE"))
            row = session.get(IntakeReservationRow, identifier)
            if row is None or row.registered:
                raise ServiceError("STORAGE_ERROR", "유효한 접수 예약을 찾을 수 없습니다.")
            delta = 2 * max(0, bound - row.file_bound)
            self.check_storage(self.snapshot(session), delta)
            row.file_bound, row.reserved_bytes = bound, row.reserved_bytes + delta
            session.add(row)
            session.commit()

    def commit_upload(self, session, job, identifier):
        row = session.get(IntakeReservationRow, identifier)
        if (
            row is None
            or row.registered
            or row.replaying
            or row.staging_job_id != job.job_id
            or job.size_bytes > row.file_bound
        ):
            raise ServiceError("STORAGE_ERROR", "접수 예약과 등록 작업이 일치하지 않습니다.")
        state = self.snapshot(session)
        pending = state["queued_count"] + state["reserved_count"] - 1 + int(job.status == "queued")
        if pending > self.config.max_pending_jobs:
            raise ServiceError("QUEUE_FULL", "대기 작업 한도를 넘었습니다.", True)
        work = (
            self.work_bytes(ExecutionSettings.model_validate_json(job.settings_snapshot_json))
            if job.status == "queued"
            else 0
        )
        delta = work - row.work_bytes - 2 * (row.file_bound - job.size_bytes)
        self.check_storage(state, delta)
        job.workspace_reserved_bytes = work
        row.registered, row.reserved_bytes, row.work_bytes = True, 2 * job.size_bytes, 0
        session.add(row)

    def commit_resume(self, session, job):
        state = self.snapshot(session)
        if state["queued_count"] + state["reserved_count"] >= self.config.max_pending_jobs:
            raise ServiceError("QUEUE_FULL", "접수 중·대기 작업이 한도에 도달했습니다.", True)
        work = self.work_bytes(ExecutionSettings.model_validate_json(job.settings_snapshot_json))
        self.check_storage(state, work)
        job.workspace_reserved_bytes = work

    def ensure_capacity(self, job_id, additional_bytes, worker_id):
        with Session(self.store.engine) as session:
            session.exec(text("BEGIN IMMEDIATE"))
            job = session.get(JobRow, job_id)
            if job is None or job.status != "running" or job.worker_id != worker_id:
                raise ServiceError("STORAGE_ERROR", "작업 공간을 사용할 워커 소유권이 없습니다.")
            state = self.snapshot(session)
            input_file = session.get(JobFileRow, (job_id, "input"))
            own = (
                state["_files"].get(input_file.relative_path, 0)
                if input_file and input_file.source_job_id is None
                else 0
            )
            used = max(0, state["_job_sizes"].get(job_id, 0) - own)
            old = job.workspace_reserved_bytes or self.work_bytes(
                ExecutionSettings.model_validate_json(job.settings_snapshot_json)
            )
            budget = max(old, used + additional_bytes)
            if budget > old:
                self.check_storage(state, budget - old)
            if state["free_disk_bytes"] < additional_bytes + self.config.min_free_disk_bytes:
                raise ServiceError(
                    "STORAGE_CAPACITY_EXCEEDED", "작업 결과를 저장할 디스크 여유 공간이 부족합니다."
                )
            job.workspace_reserved_bytes = budget
            session.add(job)
            session.commit()

    def retire(self, identifier):
        with Session(self.store.engine) as session:
            session.exec(text("BEGIN IMMEDIATE"))
            row = session.get(IntakeReservationRow, identifier)
            directory = self.directory("uploads", identifier)
            if directory.exists():
                for path in directory.iterdir():
                    if (
                        path.name.startswith(("spool-", "copy-"))
                        and path.name.endswith(".part")
                        and not path.is_dir()
                    ):
                        path.unlink()
                try:
                    directory.rmdir()
                except OSError:
                    pass
            if row is not None:
                if row.staging_job_id and session.get(JobRow, row.staging_job_id) is None:
                    staging = self.directory("jobs", row.staging_job_id)
                    if staging.exists():
                        for path in staging.iterdir():
                            if path.name.startswith("input.") and path.is_file():
                                path.unlink()
                        try:
                            staging.rmdir()
                        except OSError:
                            pass
                request = request_for_lease(session, identifier)
                if request is not None:
                    if request.job_id is None:
                        session.delete(request)
                    else:
                        request.reservation_id = None
                        session.add(request)
                    session.flush()
                session.delete(row)
                session.commit()

    def recover(self):
        with Session(self.store.engine) as session:
            identifiers = list(session.exec(select(IntakeReservationRow.reservation_id)).all())
        for identifier in identifiers:
            lock = portalocker.Lock(
                str(self.lock_path(identifier)),
                timeout=0,
                flags=portalocker.LOCK_EX | portalocker.LOCK_NB,
            )
            try:
                lock.acquire()
            except portalocker.exceptions.LockException:
                continue
            try:
                self.retire(identifier)
            except OSError:
                logger.warning("이전 접수 임시 파일 정리를 재시도해야 합니다.")
            finally:
                lock.release()
                self.remove_lock_file(identifier)

    @contextmanager
    def reserve(self, bound=None, **identity):
        lease = self.open(bound, **identity)
        try:
            yield lease
        finally:
            lease.close()

    @asynccontextmanager
    async def reserve_async(self, bound=None, **identity):
        with anyio.CancelScope(shield=True):
            lease = await asyncify(self.open)(bound, **identity)
        try:
            yield lease
        finally:
            with anyio.CancelScope(shield=True):
                await asyncify(lease.close)()

    def status(self):
        self.recover()
        with Session(self.store.engine) as session:
            state = self.snapshot(session)
            settings = ExecutionSettings.model_validate_json(
                session.get(SettingsRow, 1).settings_json
            )
        reasons = []
        if state["queued_count"] + state["reserved_count"] >= self.config.max_pending_jobs:
            reasons.append("QUEUE_FULL")
        if state["active_uploads"] >= self.config.max_concurrent_uploads:
            reasons.append("REQUEST_LIMIT_EXCEEDED")
        try:
            self.check_storage(state, self.work_bytes(settings))
        except ServiceError:
            reasons.append("STORAGE_CAPACITY_EXCEEDED")
        return {key: value for key, value in state.items() if not key.startswith("_")} | {
            "accepting_jobs": not reasons,
            "reasons": reasons,
            "limits": {
                name: getattr(self.config, name)
                for name in (
                    "max_pending_jobs",
                    "max_concurrent_uploads",
                    "max_stored_bytes",
                    "min_free_disk_bytes",
                )
            },
        }
