import hashlib
import os
import tempfile
from pathlib import Path

from stt_service.adapters.db.models import JobFileRow
from stt_service.domain.models import ServiceError
from stt_service.domain.results import PipelineResult


class ManagedFiles:
    def __init__(self, data_dir: Path):
        self.root = data_dir.resolve()

    def resolve(self, job_id: str, relative_path: str) -> Path:
        path = (self.root / relative_path).resolve()
        permitted = self.root / "jobs" / job_id
        if Path(relative_path).is_absolute() or not path.is_relative_to(permitted):
            raise ServiceError("STORAGE_ERROR", "잘못된 작업 파일 참조입니다.")
        return path

    def publish(self, result: PipelineResult) -> list[JobFileRow]:
        job_id = str(result.job_id)
        manifest = []
        for role, name, body in (
            ("result_json", "result.json", result.model_dump_json().encode("utf-8")),
            ("result_txt", "result.txt", result.text.encode("utf-8")),
        ):
            relative = f"jobs/{job_id}/{name}"
            target = self.resolve(job_id, relative)
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(
                    dir=target.parent, suffix=".part", delete=False
                ) as file:
                    temporary = Path(file.name)
                    file.write(body)
                    file.flush()
                    os.fsync(file.fileno())
                os.replace(temporary, target)
                temporary = None
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
            manifest.append(
                JobFileRow(
                    job_id=job_id,
                    role=role,
                    relative_path=relative,
                    size_bytes=len(body),
                    sha256=hashlib.sha256(body).hexdigest(),
                )
            )
        return manifest

    def read_verified(self, file: JobFileRow) -> bytes:
        path = self.resolve(file.job_id, file.relative_path)
        try:
            with path.open("rb") as source:
                if os.fstat(source.fileno()).st_size != file.size_bytes:
                    raise ServiceError("STORAGE_ERROR", "저장 결과의 크기가 일치하지 않습니다.")
                body = source.read(file.size_bytes + 1)
            if len(body) != file.size_bytes or hashlib.sha256(body).hexdigest() != file.sha256:
                raise ServiceError("STORAGE_ERROR", "저장 결과의 해시가 일치하지 않습니다.")
            return body
        except OSError as exc:
            raise ServiceError("STORAGE_ERROR", "저장 결과 파일을 읽을 수 없습니다.") from exc
