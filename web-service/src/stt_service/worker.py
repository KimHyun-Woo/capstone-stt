import argparse
import logging
import signal
import sys
import threading
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError

from stt_service.adapters.admission import AdmissionControl
from stt_service.adapters.db.store import Store
from stt_service.adapters.engines.local import ConfiguredPipeline
from stt_service.adapters.files import ManagedFiles
from stt_service.adapters.media import FFprobeInspector
from stt_service.adapters.worker_lock import WorkerAlreadyRunning, WorkerLock
from stt_service.application.checkpoints import CheckpointWriter
from stt_service.application.connections import ProviderConnections
from stt_service.application.process_job import JobProcessor
from stt_service.application.resume import ResumeService
from stt_service.config import RuntimeConfig
from stt_service.domain.checkpoints import CheckpointStorageError, checkpoint, checkpoint_scope
from stt_service.domain.models import ErrorInfo, ServiceError
from stt_service.domain.ports import MediaInspector
from stt_service.domain.results import Pipeline
from stt_service.domain.resume import resume_scope
from stt_service.domain.timing import JobTimings, TimingRecorder, timing_stage

logger = logging.getLogger(__name__)


class WorkerStorageError(RuntimeError):
    pass


class Worker:
    def __init__(
        self,
        config: RuntimeConfig,
        *,
        pipeline: Pipeline | None = None,
        inspector: MediaInspector | None = None,
        files: ManagedFiles | None = None,
        connections=None,
    ):
        self.config = config
        self.worker_id = str(uuid4())
        self.store = Store(config.data_dir)
        self.connections = connections or ProviderConnections(config, self.store)
        self.files = files or ManagedFiles(config.data_dir)
        self.processor = JobProcessor(
            config,
            self.store,
            self.files,
            inspector or FFprobeInspector(config),
            pipeline
            or ConfiguredPipeline(
                config,
                connections=self.connections,
                external_usage_sink=lambda job_id, usage: self.store.record_external_usage(
                    job_id, self.worker_id, usage
                ),
            ),
        )
        self.lock = WorkerLock(config.data_dir)
        self.stop = threading.Event()
        self._heartbeat_stop = threading.Event()
        self._heartbeat_failed = threading.Event()
        self._heartbeat_thread = None
        self._active = False

    def __enter__(self):
        silence_http_client_logs()
        self.config.prepare()
        self.lock.acquire()
        try:
            self.store.initialize()
            self.store.start_worker(self.worker_id)
            admission = AdmissionControl(self.config, self.store)
            self.files.capacity_check = lambda job_id, size: admission.ensure_capacity(
                job_id, size, self.worker_id
            )
            logger.info("전사 워커를 시작했습니다.")
            self._active = True
            self._heartbeat_thread = threading.Thread(target=self._heartbeat, daemon=True)
            self._heartbeat_thread.start()
            return self
        except BaseException:
            self.store.close()
            self.lock.release()
            raise

    def _heartbeat(self):
        while not self._heartbeat_stop.wait(1):
            try:
                self.store.worker_heartbeat(self.worker_id)
            except Exception:
                logger.error("워커 상태 저장 실패; 신규 작업 점유를 중지합니다.")
                self._heartbeat_failed.set()
                self.stop.set()
                return

    def __exit__(self, exc_type, exc, traceback):
        cleanup_failed = False
        close = getattr(self.processor.pipeline, "close", None)
        if close:
            try:
                close()
            except Exception:
                cleanup_failed = True
                logger.error("전사 엔진 종료에 실패했습니다.")
        self._heartbeat_stop.set()
        if self._heartbeat_thread:
            self._heartbeat_thread.join()
        try:
            self.store.worker_heartbeat(self.worker_id, online=False)
        except Exception:
            cleanup_failed = True
            logger.error("워커 종료 상태를 저장할 수 없습니다.")
        finally:
            self._active = False
            try:
                close = getattr(self.processor.pipeline, "close", None)
                if close:
                    close()
            finally:
                self.store.close()
                self.lock.release()
        if exc_type is None and (cleanup_failed or self._heartbeat_failed.is_set()):
            raise WorkerStorageError("워커 상태 저장 실패")

    def _fail(self, job_id: str, error: ErrorInfo):
        try:
            if not self.store.fail(job_id, self.worker_id, error):
                raise WorkerStorageError("작업 소유권이 변경됐습니다.")
        except (SQLAlchemyError, OSError) as exc:
            raise WorkerStorageError("실패 상태 저장 불가; 재시작 시 복구합니다.") from exc

    def run_once(self) -> bool:
        if not self._active or self._heartbeat_failed.is_set():
            raise RuntimeError("활성 워커에서만 작업할 수 있습니다.")
        job = self.store.claim(self.worker_id)
        if job is None:
            return False

        def save_timings(report):
            try:
                self.store.record_timings(job.job_id, self.worker_id, report)
            except Exception as exc:
                raise WorkerStorageError("작업 시간 기록을 저장할 수 없습니다.") from exc

        report = (
            JobTimings.model_validate_json(job.timings_json) if job.timings_json else JobTimings()
        )
        with (
            TimingRecorder(save_timings, report).bind(),
            checkpoint_scope(CheckpointWriter(self.store, self.files, job, self.worker_id)),
        ):
            return self._process_claimed(job)

    def _process_claimed(self, job) -> bool:
        try:
            runtime = ResumeService(
                self.config, self.store, self.files, connections=self.connections
            ).load(job)
            with resume_scope(runtime):
                result = self.processor.process(job)
        except CheckpointStorageError as exc:
            self._fail(
                job.job_id,
                ErrorInfo(
                    code="STORAGE_ERROR",
                    message="단계 결과를 저장하지 못했습니다.",
                    retryable=False,
                ),
            )
            raise WorkerStorageError("단계 결과 저장 실패") from exc
        except ServiceError as exc:
            self._fail(job.job_id, exc.info)
            logger.info("작업 전체 실패: %s (%s)", job.job_id, exc.info.code)
            return True
        except (SQLAlchemyError, OSError) as exc:
            self._fail(
                job.job_id,
                ErrorInfo(
                    code="STORAGE_ERROR",
                    message="작업 저장소 처리에 실패했습니다.",
                    retryable=False,
                ),
            )
            raise WorkerStorageError("작업 저장소 처리 실패") from exc
        except WorkerStorageError:
            raise
        except Exception:
            self._fail(
                job.job_id,
                ErrorInfo(
                    code="TRANSCRIPTION_FAILED",
                    message="엔진 처리 중 내부 오류가 발생했습니다.",
                    retryable=False,
                ),
            )
            logger.error("엔진 내부 오류; 작업을 전체 실패로 기록했습니다.")
            return True
        if self._heartbeat_failed.is_set():
            raise WorkerStorageError("워커 상태 저장 불가; 실행 중 작업은 재시작 시 복구합니다.")
        try:
            checkpoint("final_candidate", "result", result.model_dump(mode="json"))
            with timing_stage("result_save"):
                files = self.files.publish(result)
                self.store.complete(self.worker_id, result, files)
        except Exception as exc:
            # Never overwrite a completed result after an ambiguous commit failure.
            current = self.store.get_job(job.job_id)
            if current.status == "running" and current.worker_id == self.worker_id:
                self._fail(
                    job.job_id,
                    ErrorInfo(
                        code="STORAGE_ERROR",
                        message="최종 결과를 저장하지 못했습니다.",
                        retryable=False,
                    ),
                )
            raise WorkerStorageError("최종 결과 저장 실패") from exc
        logger.info("작업 완료: %s (%s)", job.job_id, result.outcome)
        return True

    def run(self, *, once: bool = False):
        with self:
            while not self.stop.is_set():
                processed = self.run_once()
                if once:
                    break
                if not processed:
                    self.stop.wait(0.25)


def silence_http_client_logs() -> None:
    # Prevent httpx/httpcore INFO logs from writing secret-bearing URLs (e.g. CLOVA Invoke URL).
    for name in ("httpx", "httpcore"):
        client_logger = logging.getLogger(name)
        if client_logger.level == logging.NOTSET or client_logger.level < logging.WARNING:
            client_logger.setLevel(logging.WARNING)


def configure_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    silence_http_client_logs()


def run() -> int:
    # Keep Korean help/logs readable when Windows sends output through pipes.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(
        description="Capstone STT worker (Mock / local v1 / resident / v2)"
    )
    parser.add_argument("--once", action="store_true", help="대기 작업 최대 한 건 처리 후 종료")
    options = parser.parse_args()
    configure_logging()
    worker = Worker(RuntimeConfig.from_env())

    def request_stop(_number, _frame):
        worker.stop.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    try:
        worker.run(once=options.once)
    except WorkerAlreadyRunning as exc:
        logger.error("%s", exc)
        return 2
    except Exception as exc:
        logger.error("워커가 중단됐습니다 (%s).", type(exc).__name__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
