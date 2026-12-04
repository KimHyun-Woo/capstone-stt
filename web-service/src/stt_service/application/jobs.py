import hashlib
import tempfile
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

from stt_service.adapters.admission import AdmissionControl
from stt_service.adapters.db.models import JobFileRow, JobRow
from stt_service.adapters.db.store import Store
from stt_service.config import RuntimeConfig
from stt_service.domain.intake import UploadReceipt, request_fingerprint
from stt_service.domain.models import (
    SUPPORTED_EXTENSIONS,
    ErrorInfo,
    MediaInspection,
    ServiceError,
    utc_now,
)
from stt_service.domain.ports import MediaInspector
from stt_service.domain.timing import JobTimings


class JobService:
    def __init__(
        self,
        config: RuntimeConfig,
        store: Store,
        inspector: MediaInspector,
        admission=None,
        execution_resolver=None,
    ):
        self.config, self.store, self.inspector = config, store, inspector
        self.admission = admission or AdmissionControl(config, store)
        self.execution_resolver = execution_resolver

    def submit(self, source: BinaryIO, filename: str, lease=None, **options) -> JobRow:
        return self.accept(source, filename, lease, **options).job

    def accept(
        self,
        source: BinaryIO,
        filename: str,
        lease=None,
        *,
        duplicate_policy="reject",
        request_key=None,
        confirm_clova_audio=False,
        confirm_gemini_audio=False,
        confirm_vertex_version=None,
        enable_gap_slots=False,
    ) -> UploadReceipt:
        if type(confirm_gemini_audio) is not bool or type(enable_gap_slots) is not bool:
            raise ServiceError("INVALID_REQUEST", "잘못된 Gemini 음성 검수 옵션입니다.")
        if type(confirm_clova_audio) is not bool:
            raise ServiceError("INVALID_REQUEST", "잘못된 CLOVA 전송 확인 값입니다.")
        if duplicate_policy not in {"reject", "create"}:
            raise ServiceError(
                "INVALID_REQUEST", "duplicate_policy는 reject 또는 create여야 합니다."
            )
        if lease is None:
            try:
                start = source.tell()
                bound = source.seek(0, 2) - start
                source.seek(start)
            except (OSError, AttributeError):
                bound = None
            with self.admission.reserve(bound, request_key=request_key) as reserved:
                return self.accept(
                    source,
                    filename,
                    reserved,
                    duplicate_policy=duplicate_policy,
                    confirm_clova_audio=confirm_clova_audio,
                    confirm_gemini_audio=confirm_gemini_audio,
                    confirm_vertex_version=confirm_vertex_version,
                    enable_gap_slots=enable_gap_slots,
                )
        job_id = str(uuid4())
        # Windows/POSIX path components are metadata only; never use them as a path.
        display_name = filename.replace("\\", "/").rsplit("/", 1)[-1]
        extension = Path(display_name).suffix.lower()
        temp_path = None
        final_path = None
        directory = None
        try:
            size = 0
            digest = hashlib.sha256()
            with tempfile.NamedTemporaryFile(
                dir=lease.directory, prefix="copy-", suffix=".part", delete=False
            ) as target:
                temp_path = Path(target.name)
                while chunk := source.read(self.config.chunk_bytes):
                    size += len(chunk)
                    if size > self.config.max_file_bytes:
                        raise ServiceError("UPLOAD_TOO_LARGE", "파일 크기가 상한을 넘었습니다.")
                    lease.expand(size)
                    target.write(chunk)
                    digest.update(chunk)
            fingerprint = request_fingerprint(
                digest.hexdigest(),
                size,
                extension,
                duplicate_policy,
                confirm_clova_audio=confirm_clova_audio,
                confirm_gemini_audio=confirm_gemini_audio,
                confirm_vertex_version=confirm_vertex_version,
                enable_gap_slots=enable_gap_slots,
            )
            if lease.replaying:
                return self.store.upload_replay(lease.reservation_id, fingerprint)
            inspection = self._inspect(temp_path, size, extension)
            directory = self.config.data_dir / "jobs" / job_id
            lease.attach(job_id)
            directory.mkdir()
            final_path = (
                directory / f"input{extension if extension in SUPPORTED_EXTENSIONS else '.bin'}"
            )
            temp_path.replace(final_path)
            temp_path = None
            error = inspection.error
            media = inspection.media
            job = JobRow(
                job_id=job_id,
                creator_principal=lease.principal,
                original_filename=display_name,
                size_bytes=size,
                sha256=digest.hexdigest(),
                format_name=media.format_name if media else None,
                duration_ms=media.duration_ms if media else None,
                status="completed" if error else "queued",
                outcome="failure" if error else None,
                progress_percent=None if error else 0,
                settings_revision=0,
                settings_snapshot_json="{}",
                created_at=utc_now(),
                completed_at=utc_now() if error else None,
                error_json=error.model_dump_json() if error else None,
                timings_json=JobTimings().model_dump_json(),
            )
            registered = self.store.register(
                job,
                JobFileRow(
                    job_id=job_id,
                    role="input",
                    size_bytes=size,
                    sha256=job.sha256,
                    relative_path=final_path.relative_to(self.config.data_dir).as_posix(),
                ),
                local_engine_revision=self.config.local_engine.fingerprint
                if self.config.local_engine
                else None,
                llm_profile_revisions=self.config.llm_revisions,
                admission=lease.commit,
                duplicate_policy=duplicate_policy,
                request_fingerprint=fingerprint,
                reservation_id=lease.reservation_id,
                execution_resolver=self.execution_resolver,
                confirm_clova_audio=confirm_clova_audio,
                confirm_gemini_audio=confirm_gemini_audio,
                confirm_vertex_version=confirm_vertex_version,
                enable_gap_slots=enable_gap_slots,
                audio_review_profile=self.config.audio_reviewer.profile
                if self.config.audio_reviewer
                else None,
            )
            return UploadReceipt.created(registered)
        except BaseException:
            if temp_path:
                temp_path.unlink(missing_ok=True)
            if final_path:
                # A failed commit can be ambiguous: retain the file if DB cannot be checked.
                try:
                    self.store.get_job(job_id)
                except ServiceError as exc:
                    if exc.info.code == "JOB_NOT_FOUND":
                        final_path.unlink(missing_ok=True)
                        if directory:
                            directory.rmdir()
                except Exception:
                    pass
            raise

    def _inspect(self, path: Path, size: int, extension: str) -> MediaInspection:
        if not size:
            return MediaInspection(
                error=ErrorInfo(code="EMPTY_AUDIO", message="빈 파일입니다.", retryable=False)
            )
        if extension not in SUPPORTED_EXTENSIONS:
            return MediaInspection(
                error=ErrorInfo(
                    code="UNSUPPORTED_AUDIO",
                    message="지원하지 않는 파일 확장자입니다.",
                    retryable=False,
                )
            )
        result = self.inspector.inspect(path, extension)
        if result.media and result.media.duration_ms is not None:
            if result.media.duration_ms > self.config.max_duration_ms:
                result.error = ErrorInfo(
                    code="DURATION_LIMIT_EXCEEDED",
                    message="음성 길이가 상한을 넘었습니다.",
                    retryable=False,
                )
        return result
