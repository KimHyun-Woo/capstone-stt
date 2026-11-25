"""Internal resume plans and scoped, verified artifact reuse. No HTTP endpoint."""

import hashlib
import json
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .checkpoints import CheckpointStage
from .llm import ExternalLlmUsage, RiskResponse
from .models import ServiceError
from .results import Cost, PipelineContext, PipelineResult
from .timing import record_reuse


def fingerprint(value) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def llm_inputs(result):
    return [
        {
            "segment_id": segment.segment_id,
            "local_text": segment.local_text,
            "confidence": segment.confidence.model_dump() if segment.confidence else None,
            "context_before": result.segments[index - 1].local_text if index else None,
            "context_after": result.segments[index + 1].local_text
            if index + 1 < len(result.segments)
            else None,
        }
        for index, segment in enumerate(result.segments)
    ]


def state_revision(state, *, exclude_job_id=None) -> str:
    return fingerprint(
        {
            "chain": [
                job.model_dump(
                    exclude={"timings_json", "queue_sequence", "workspace_reserved_bytes"}
                )
                for job in state["chain"]
            ],
            "checkpoints": [row.model_dump() for row in state["checkpoints"]],
            "lineage": [
                {"job_id": job.job_id, "status": job.status, "cost_json": job.cost_json}
                for job in state["lineage"]
                if job.job_id != exclude_job_id
            ],
        }
    )


class CheckpointRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: str
    stage: CheckpointStage
    unit_id: str
    relative_path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(ge=0)
    manifest_json: str
    created_at: str


class ResumePlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1] = 1
    parent_job_id: str
    root_job_id: str
    from_stage: Literal["local_transcription", "llm_risk", "result_save"]
    input_duration_ms: int = Field(gt=0)
    state_revision: str
    checkpoints: list[CheckpointRef]
    external_history_count: int = Field(ge=0)
    external_requests_required: bool
    max_external_requests: int = Field(ge=0)
    external_confirmed: bool = False

    @property
    def revision(self) -> str:
        return fingerprint(self.model_dump(mode="json"))


class ResumeRuntime:
    def __init__(self, plan: ResumePlan, payloads: dict):
        self.plan, self.payloads = plan, payloads
        self.baseline: PipelineResult | None = None
        self.normalized: Path | None = None
        self.v2_output: Path | None = None
        self.candidate: PipelineResult | None = None
        self.batches = {}
        self.refs = {}
        for ref in plan.checkpoints:
            value = payloads[(ref.stage, ref.unit_id)]
            self.refs[(ref.stage, ref.unit_id)] = ref
            if ref.stage == "local_baseline":
                self.baseline = PipelineResult.model_validate(value)
            elif ref.stage == "normalized_audio":
                self.normalized = value
            elif ref.stage == "v2_output":
                self.v2_output = value
            elif ref.stage == "final_candidate":
                self.candidate = PipelineResult.model_validate(value)
            else:
                self.batches[ref.unit_id] = value

    @property
    def transcript_id(self) -> UUID | None:
        value = self.baseline or self.candidate
        return (value.baseline_transcript_id or value.job_id) if value else None

    def notice(self, stage, unit_id, timing_stage):
        ref = self.refs[(stage, unit_id)]
        record_reuse(timing_stage, unit_id, ref.job_id)

    def rebind(self, value: PipelineResult, context: PipelineContext) -> PipelineResult:
        data = value.model_dump(mode="json")
        data.update(job_id=str(context.job_id), settings_revision=context.settings_revision)
        if value.pipeline_mode == "local":
            data["baseline_transcript_id"] = str(value.baseline_transcript_id or value.job_id)
            if value.llm:
                data["llm"]["reused_batch_count"] += value.llm.request_count
                data["llm"]["request_count"] = 0
                if value.llm.external_usage:
                    usage = ExternalLlmUsage(model=value.llm.model)
                    data["llm"]["external_usage"] = usage.model_dump(mode="json")
                    data["cost"] = Cost.for_external_usage(usage).model_dump(mode="json")
            elif value.cost.llm_usage:
                usage = ExternalLlmUsage(model=value.cost.llm_usage.model)
                data["cost"] = Cost.for_external_usage(usage).model_dump(mode="json")
        return PipelineResult.model_validate(data)


_runtime: ContextVar[ResumeRuntime | None] = ContextVar("resume_runtime", default=None)


@contextmanager
def resume_scope(runtime):
    token = _runtime.set(runtime)
    try:
        yield
    finally:
        _runtime.reset(token)


def current_resume() -> ResumeRuntime | None:
    return _runtime.get()


def cached_batch(provider, number, transcript_id, inputs, profile_revision):
    runtime = current_resume()
    if runtime is None:
        return None
    unit_id = f"{provider}-{number:06d}"
    value = runtime.batches.get(unit_id)
    if value is None:
        return None
    if (
        value["transcript_id"] != str(transcript_id)
        or value["provider"] != provider
        or value["profile_revision"] != profile_revision
        or value["inputs"] != inputs
    ):
        raise ServiceError(
            "RESUME_NOT_AVAILABLE", "저장한 LLM 배치가 현재 기준선과 일치하지 않습니다."
        )
    response = RiskResponse.model_validate(value["response"])
    response.validate_inputs({item["segment_id"]: item["local_text"] for item in inputs})
    return response


def notice_batch(provider, number):
    runtime = current_resume()
    if runtime is not None:
        runtime.notice("llm_batch", f"{provider}-{number:06d}", "llm_risk")
