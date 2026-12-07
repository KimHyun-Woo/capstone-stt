import hashlib

from pydantic import ValidationError

from stt_service.adapters.db.models import JobRow
from stt_service.adapters.db.store import Store
from stt_service.adapters.files import ManagedFiles
from stt_service.config import RuntimeConfig
from stt_service.domain.models import ExecutionSettings, ServiceError
from stt_service.domain.ports import MediaInspector
from stt_service.domain.results import Pipeline, PipelineContext, PipelineResult
from stt_service.domain.resume import current_resume
from stt_service.domain.timing import timed, timing_stage


class JobProcessor:
    def __init__(
        self,
        config: RuntimeConfig,
        store: Store,
        files: ManagedFiles,
        inspector: MediaInspector,
        pipeline: Pipeline,
    ):
        self.config, self.store, self.files = config, store, files
        self.inspector, self.pipeline = inspector, pipeline

    @timed("input_check")
    def _input(self, job: JobRow):
        file = self.store.file(job.job_id, "input")
        if file.sha256 != job.sha256 or file.size_bytes != job.size_bytes:
            raise ServiceError("TRANSCRIPTION_FAILED", "작업과 입력 파일의 저장 정보가 다릅니다.")
        path = self.files.resolve(file.source_job_id or job.job_id, file.relative_path)
        if not path.is_file() or path.stat().st_size != file.size_bytes:
            raise ServiceError(
                "TRANSCRIPTION_FAILED", "입력 음성 파일이 없거나 크기가 변경됐습니다."
            )
        digest = hashlib.sha256()
        with path.open("rb") as source:
            while chunk := source.read(self.config.chunk_bytes):
                digest.update(chunk)
        if digest.hexdigest() != file.sha256:
            raise ServiceError("TRANSCRIPTION_FAILED", "입력 음성의 해시가 일치하지 않습니다.")
        duration = job.duration_ms
        if duration is None:
            inspection = self.inspector.inspect(path, path.suffix.lower())
            if inspection.error:
                raise ServiceError(**inspection.error.model_dump())
            duration = inspection.media.duration_ms if inspection.media else None
        if duration is None or duration <= 0:
            raise ServiceError("DURATION_UNAVAILABLE", "음성 길이를 확인할 수 없습니다.")
        if duration > self.config.max_duration_ms:
            raise ServiceError("DURATION_LIMIT_EXCEEDED", "음성 길이가 상한을 넘었습니다.")
        return path, duration

    def process(self, job: JobRow) -> PipelineResult:
        path, duration = self._input(job)
        try:
            context = PipelineContext(
                job_id=job.job_id,
                input_path=path,
                duration_ms=duration,
                settings_revision=job.settings_revision,
                settings=ExecutionSettings.model_validate_json(job.settings_snapshot_json),
            )
            # Revalidate even an existing model instance: an adapter may have mutated it.
            runtime = current_resume()
            if runtime is not None and runtime.candidate is not None:
                result = runtime.rebind(runtime.candidate, context)
                runtime.notice("final_candidate", "result", "result_validation")
            else:
                result = self.pipeline.process(context)
            with timing_stage("result_validation"):
                if not isinstance(result, PipelineResult):
                    raise ValueError("엔진이 PipelineResult를 반환하지 않았습니다.")
                result = PipelineResult.model_validate(result.model_dump(mode="json"))
                result.validate_context(context)
            return result
        except (ValidationError, ValueError) as exc:
            raise ServiceError(
                "MERGE_FAILED", "엔진의 결과·구간·예산 계약이 일치하지 않습니다."
            ) from exc
