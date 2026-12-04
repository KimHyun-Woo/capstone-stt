"""Job phase measurements. Per-phase elapsed time uses the monotonic clock."""

import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from functools import wraps
from typing import Literal

from pydantic import BaseModel, Field

from .models import utc_now

StageName = Literal[
    "input_check",
    "audio_normalization",
    "local_transcription",
    "audio_review",
    "llm_risk",
    "clova_retranscription",
    "mock_pipeline",
    "result_validation",
    "result_save",
]


ProgressKind = Literal["vad", "whisper", "recheck", "llm", "clova", "audio_review"]


class StageProgress(BaseModel):
    kind: ProgressKind
    completed: int = Field(ge=0)
    total: int = Field(ge=0)
    batches: int | None = Field(default=None, ge=0)
    segments: int | None = Field(default=None, ge=0)
    reused: int = Field(default=0, ge=0)
    failed: int = Field(default=0, ge=0)
    not_sent: int = Field(default=0, ge=0)


class StageTiming(BaseModel):
    stage: StageName
    status: Literal["running", "completed", "failed", "interrupted", "unavailable"] = "running"
    started_at: str
    progress: StageProgress | None = None
    completed_at: str | None = None
    elapsed_ms: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class ReusedUnit(BaseModel):
    stage: StageName
    unit_id: str
    source_job_id: str


ClovaOperation = Literal["render_wav", "provider_call", "assign_response"]


class OperationTiming(BaseModel):
    calls: int = Field(default=0, ge=0)
    elapsed_ms: float = Field(default=0, ge=0, allow_inf_nan=False)


class JobTimings(BaseModel):
    version: Literal[1] = 1
    clova_operations: dict[ClovaOperation, OperationTiming] = Field(default_factory=dict)
    max_clova_wav_bytes: int | None = Field(default=None, ge=0)
    stages: list[StageTiming] = Field(default_factory=list)
    reused_units: list[ReusedUnit] = Field(default_factory=list)
    worker_started_at: str | None = None
    worker_completed_at: str | None = None
    worker_elapsed_ms: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    queue_wait_ms: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    total_elapsed_ms: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    interrupted: bool = False
    recovered_at: str | None = None

    def recover(self, observed_at: str) -> None:
        self.interrupted = True
        self.recovered_at = observed_at
        for stage in self.stages:
            if stage.status == "running":
                stage.status = "interrupted"
                stage.elapsed_ms = stage.completed_at = None


def wall_elapsed_ms(start: str, end: str | None) -> float | None:
    if end is None:
        return None
    elapsed = (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() * 1000
    return round(elapsed, 3) if elapsed >= 0 else None


def public_timings(
    raw: str | None,
    *,
    created_at: str,
    started_at: str | None,
    completed_at: str | None,
    status: str,
) -> JobTimings | None:
    if raw is None:
        return None  # Historical jobs have no measured phase timings.
    report = JobTimings.model_validate_json(raw)
    report.queue_wait_ms = wall_elapsed_ms(created_at, started_at)
    if status == "completed" and any(s.status == "running" for s in report.stages):
        # Completion may have committed just before the worker died or flushed timing.
        for stage in report.stages:
            if stage.status == "running":
                stage.status = "unavailable"
                stage.elapsed_ms = stage.completed_at = None
    end = report.worker_completed_at or (
        completed_at if status in ("completed", "cancelled") else None
    )
    report.total_elapsed_ms = (
        None
        if report.interrupted and not report.worker_completed_at
        else wall_elapsed_ms(created_at, end)
    )
    return report


_active: ContextVar["TimingRecorder | None"] = ContextVar("job_timing_recorder", default=None)


def measure_clova(operation: ClovaOperation, function, *args, **kwargs):
    """Accumulate worker-local measurements; persist with the existing stage flush."""
    recorder = _active.get()
    if recorder is None:
        return function(*args, **kwargs)
    totals = recorder.report.clova_operations
    if operation not in totals:
        totals[operation] = OperationTiming()
    metric = totals[operation]
    started = time.perf_counter_ns()
    try:
        result = function(*args, **kwargs)
    finally:
        metric.elapsed_ms += (time.perf_counter_ns() - started) / 1_000_000
        metric.calls += 1
    if operation == "render_wav":
        recorder.report.max_clova_wav_bytes = max(
            recorder.report.max_clova_wav_bytes or 0, len(result)
        )
    return result


def record_reuse(stage: StageName, unit_id: str, source_job_id: str):
    recorder = _active.get()
    if recorder is not None:
        unit = ReusedUnit(stage=stage, unit_id=unit_id, source_job_id=source_job_id)
        if unit not in recorder.report.reused_units:
            recorder.report.reused_units.append(unit)
            recorder.flush()


class TimingRecorder:
    def __init__(self, sink, report: JobTimings | None = None):
        self.report = report or JobTimings()
        self.sink = sink
        self.next_progress_flush = 0.0
        self.progress_dirty = False

    def flush(self):
        self.sink(self.report.model_copy(deep=True))
        self.progress_dirty = False

    @contextmanager
    def bind(self):
        self.report.worker_started_at = utc_now()
        self.report.worker_completed_at = None
        self.report.worker_elapsed_ms = None
        self.flush()
        started = time.perf_counter_ns()
        token = _active.set(self)
        try:
            yield
        finally:
            _active.reset(token)
            self.report.worker_elapsed_ms = (time.perf_counter_ns() - started) / 1_000_000
            self.report.worker_completed_at = utc_now()
            self.flush()


@contextmanager
def timing_stage(name: StageName):
    recorder = _active.get()
    if recorder is None:
        yield
        return
    stage = StageTiming(stage=name, started_at=utc_now())
    recorder.report.stages.append(stage)
    recorder.flush()
    started = time.perf_counter_ns()
    try:
        yield
    except BaseException as exc:
        stage.status = "failed" if isinstance(exc, Exception) else "interrupted"
        raise
    else:
        stage.status = "completed"
    finally:
        stage.elapsed_ms = (time.perf_counter_ns() - started) / 1_000_000
        stage.completed_at = utc_now()
        recorder.flush()


def report_progress(kind: ProgressKind, completed: int, total: int, **counts):
    """Coalesce fast updates in memory; stage completion flushes the final snapshot."""
    recorder = _active.get()
    if recorder is None or not recorder.report.stages:
        return
    stage = recorder.report.stages[-1]
    if stage.status != "running" or not 0 <= completed <= total:
        return
    first = stage.progress is None or stage.progress.kind != kind
    stage.progress = StageProgress(kind=kind, completed=completed, total=total, **counts)
    recorder.progress_dirty = True
    now = time.monotonic()
    if first or now >= recorder.next_progress_flush:
        recorder.flush()
        recorder.next_progress_flush = now + 1.0


def pending_progress_deadline() -> float | None:
    """Flush a coalesced update even when the last HTTP reply is taking a long time."""
    recorder = _active.get()
    if recorder is None or not recorder.progress_dirty:
        return None
    now = time.monotonic()
    if now < recorder.next_progress_flush:
        return recorder.next_progress_flush
    recorder.flush()
    recorder.next_progress_flush = now + 1.0
    return None


def timed(name: StageName):
    def decorate(function):
        @wraps(function)
        def measured(*args, **kwargs):
            with timing_stage(name):
                return function(*args, **kwargs)

        return measured

    return decorate


def timed_call(name: StageName, function, *args, **kwargs):
    with timing_stage(name):
        return function(*args, **kwargs)
