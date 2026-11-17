from pydantic import ValidationError

from stt_service.adapters.db.store import Store
from stt_service.adapters.files import ManagedFiles
from stt_service.domain.models import ServiceError
from stt_service.domain.results import PipelineResult


class ResultService:
    def __init__(self, store: Store, files: ManagedFiles):
        self.store, self.files = store, files

    def load(self, job_id: str) -> PipelineResult:
        job = self.store.get_job(job_id)
        if job.status == "cancelled":
            raise ServiceError("JOB_CANCELLED", "대기 중 취소한 작업에는 전사 결과가 없습니다.")
        if job.outcome == "failure":
            raise ServiceError("JOB_FAILED", "전체 실패한 작업에는 최종 결과가 없습니다.")
        if job.status != "completed":
            raise ServiceError("RESULT_NOT_READY", "아직 전사 결과가 준비되지 않았습니다.", True)
        try:
            result = PipelineResult.model_validate_json(
                self.files.read_verified(self.store.file(job_id, "result_json"))
            )
            txt = self.files.read_verified(self.store.file(job_id, "result_txt")).decode("utf-8")
            if (
                str(result.job_id),
                result.outcome,
                result.duration_ms,
                result.settings_revision,
                result.pipeline_mode,
            ) != (
                job.job_id,
                job.outcome,
                job.duration_ms,
                job.settings_revision,
                job.pipeline_mode,
            ) or txt != result.text:
                raise ValueError("작업·결과·TXT 불일치")
            return result
        except (ValidationError, ValueError, UnicodeError) as exc:
            raise ServiceError("STORAGE_ERROR", "작업과 저장 결과가 일치하지 않습니다.") from exc
