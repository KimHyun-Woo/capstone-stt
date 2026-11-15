import hashlib
import tempfile
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

from stt_service.adapters.db.models import JobFileRow, JobRow
from stt_service.adapters.db.store import Store
from stt_service.config import RuntimeConfig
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
    def __init__(self, config: RuntimeConfig, store: Store, inspector: MediaInspector):
        self.config, self.store, self.inspector = config, store, inspector

    def submit(self, source: BinaryIO, filename: str) -> JobRow:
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
                dir=self.config.data_dir / "uploads", suffix=".part", delete=False
            ) as target:
                temp_path = Path(target.name)
                while chunk := source.read(self.config.chunk_bytes):
                    size += len(chunk)
                    if size > self.config.max_file_bytes:
                        raise ServiceError("UPLOAD_TOO_LARGE", "파일 크기가 상한을 넘었습니다.")
                    target.write(chunk)
                    digest.update(chunk)
            inspection = self._inspect(temp_path, size, extension)
            directory = self.config.data_dir / "jobs" / job_id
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
            return self.store.register(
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
            )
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
