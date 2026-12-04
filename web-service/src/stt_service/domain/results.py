from pathlib import Path
from typing import Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .audio_review import AudioReviewProfile, SlotReview
from .clova import CLOVA_UNIT_MS, ClovaRun, clova_target_range
from .llm import ExternalLlmUsage, RiskAssessment, RiskRun
from .models import ErrorInfo, ExecutionSettings, estimated_budget_units, mock_allowed_units
from .quality import QualityReport
from .transcript_v2 import V2Document
from .transcription import Transcript

V2_RESULT_VERSION = "web-result-0.7"
AUDIO_REVIEW_RESULT_VERSION = "web-result-0.8"
SLOT_REVIEW_RESULT_VERSION = "web-result-0.9"


class Metrics(BaseModel):
    attempted_window_count: int = 0
    failed_window_count: int = 0
    retranscription_ratio: float | None = None
    successful_retranscription_ratio: float | None = None


class Cost(BaseModel):
    kind: Literal["mock", "unavailable"] = "mock"
    currency: None = None
    cloud_only_estimated_amount: None = None
    hybrid_estimated_amount: None = None
    savings_ratio: None = None
    estimated_billable_seconds: int | None = None
    actual_external_request_count: int | None = Field(default=0, ge=0, strict=True)
    llm_usage: ExternalLlmUsage | None = None

    @classmethod
    def for_external_usage(cls, usage: ExternalLlmUsage) -> "Cost":
        return cls(
            kind="unavailable",
            estimated_billable_seconds=0,
            actual_external_request_count=usage.confirmed_request_count,
            llm_usage=usage,
        )

    def with_clova(self, run: ClovaRun) -> "Cost":
        requests = self.actual_external_request_count
        if requests is not None:
            if any(w.state == "unconfirmed" and not w.reused for w in run.windows):
                requests = None
            else:
                requests += run.new_attempts
        return self.model_copy(
            update={
                "estimated_billable_seconds": run.new_units * (CLOVA_UNIT_MS // 1000),
                "actual_external_request_count": requests,
            }
        )


def clova_metrics(run: ClovaRun, duration_ms: int) -> Metrics:
    return Metrics(
        attempted_window_count=sum(w.attempt is not None for w in run.windows),
        failed_window_count=sum(
            w.state in {"failed", "mapping_failed", "unconfirmed"} for w in run.windows
        ),
        retranscription_ratio=sum(w.target.duration_ms for w in run.windows if w.attempt)
        / duration_ms,
        successful_retranscription_ratio=(
            sum(w.target.duration_ms for w in run.windows if w.state == "replaced") / duration_ms
        ),
    )


class Confidence(BaseModel):
    kind: str
    value: float = Field(allow_inf_nan=False)
    higher_is_better: bool | None


class Review(BaseModel):
    required: bool = Field(strict=True)
    reasons: list[str]


class LocalProvenance(BaseModel):
    request_id: UUID
    model_version: str = Field(min_length=1)
    config_version: str = Field(min_length=1)
    engine_revision: str = Field(min_length=64, max_length=64)
    source_duration_ms: int = Field(gt=0, strict=True)
    normalized_duration_ms: int = Field(gt=0, strict=True)
    normalization: Literal["pcm-s16le-16khz-mono-v1"] = "pcm-s16le-16khz-mono-v1"
    package_version: str | None = None
    code_revision: str | None = None
    assets_revision: str | None = None


class ResidentProvenance(BaseModel):
    model_config = ConfigDict(extra="forbid")
    protocol: Literal["transcription-worker-v1"] = "transcription-worker-v1"
    # Service-side correlation only; never transmitted to the engine.
    request_id: UUID
    engine_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_duration_ms: int = Field(gt=0, strict=True)
    normalized_duration_ms: int = Field(gt=0, strict=True)
    normalized_sample_count: int = Field(gt=0, strict=True)
    normalization: Literal["pcm-s16le-16khz-mono-v1"] = "pcm-s16le-16khz-mono-v1"
    transcript: Transcript

    @model_validator(mode="after")
    def valid_duration(self):
        self.transcript.validate_duration(self.normalized_sample_count / 16000)
        if round(self.normalized_sample_count / 16) != self.normalized_duration_ms:
            raise ValueError("Resident decoded duration mismatch")
        return self


class Segment(BaseModel):
    segment_id: str = Field(min_length=1)
    start_ms: int = Field(ge=0, strict=True)
    end_ms: int = Field(gt=0, strict=True)
    original_text: str
    local_text: str
    retranscribed_text: str | None
    text: str
    source: Literal["local", "retranscribed", "retranscription_failed", "gemini_reviewed"]
    confidence: Confidence | None
    error: ErrorInfo | None
    review: Review | None = None
    llm_assessment: RiskAssessment | None = None


class TimelinePiece(BaseModel):
    clip_start_ms: int = Field(ge=0, strict=True)
    clip_end_ms: int = Field(gt=0, strict=True)
    source_start_ms: int = Field(ge=0, strict=True)
    source_end_ms: int = Field(gt=0, strict=True)


class Window(BaseModel):
    window_id: str = Field(min_length=1)
    target_segment_ids: list[str]
    clip_duration_ms: int = Field(gt=0, le=15000, strict=True)
    timeline: list[TimelinePiece]
    status: Literal["success", "failed"]
    error: ErrorInfo | None
    policy_version: Literal["mock-single-segment-v1"] = "mock-single-segment-v1"
    provider_request_id: None = None


class PipelineContext(BaseModel):
    model_config = ConfigDict(frozen=True)
    job_id: UUID
    input_path: Path
    duration_ms: int = Field(gt=0)
    settings_revision: int = Field(ge=1)
    settings: ExecutionSettings


class StageWarning(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stage: Literal["llm_risk"] = "llm_risk"
    provider: Literal["ollama", "vertex_gemini"]
    profile_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    error: ErrorInfo


class AudioReviewRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile: AudioReviewProfile
    enable_gap_slots: bool
    error: ErrorInfo | None = None
    alignment: SlotReview | None = Field(default=None, exclude_if=lambda v: v is None)

    @property
    def partial(self) -> bool:
        return self.error is not None or (
            self.alignment is not None
            and any(slot.fallback_reason for slot in self.alignment.slots)
        )


class PipelineResult(BaseModel):
    """Persisted Mock or local-only output; hybrid mapping remains a separate contract."""

    schema_version: Literal[
        "web-result-0.1",
        "web-result-0.2",
        "web-result-0.3",
        "web-result-0.4",
        "web-result-0.5",
        "web-result-0.6",
        "web-result-0.7",
        "web-result-0.8",
        "web-result-0.9",
    ] = "web-result-0.1"
    job_id: UUID
    pipeline_mode: Literal["mock", "local"] = "mock"
    settings_revision: int = Field(ge=1)
    duration_ms: int = Field(gt=0)
    outcome: Literal["success", "partial_success"]
    segments: list[Segment]
    windows: list[Window]
    metrics: Metrics
    cost: Cost
    producer: Literal[
        "mock-pipeline-v1",
        "v1-local-pipeline-v1",
        "resident-local-pipeline-v1",
        "v2-local-pipeline-v1",
    ] = "mock-pipeline-v1"
    local_engine: LocalProvenance | ResidentProvenance | None = None
    llm: RiskRun | None = None
    clova: ClovaRun | None = None
    audio_review: AudioReviewRun | None = Field(default=None, exclude_if=lambda v: v is None)
    quality: QualityReport | None = Field(default=None, exclude_if=lambda value: value is None)
    warnings: list[StageWarning] = Field(default_factory=list)
    baseline_transcript_id: UUID | None = None
    transcription_v2: V2Document | None = None

    @property
    def text(self) -> str:
        if self.audio_review and self.audio_review.alignment is not None:
            return "\n".join(slot.text for slot in self.audio_review.alignment.slots if slot.text)
        return "\n".join(segment.text for segment in self.segments)

    @model_validator(mode="after")
    def validate_result(self) -> "PipelineResult":
        if self.pipeline_mode == "local":
            return self.validate_local()
        if (
            self.warnings
            or self.baseline_transcript_id is not None
            or self.llm is not None
            or self.clova is not None
            or self.audio_review is not None
            or any(s.llm_assessment is not None for s in self.segments)
        ):
            raise ValueError("Mock jobs must not contain real LLM assessments")
        if (
            self.producer != "mock-pipeline-v1"
            or self.transcription_v2 is not None
            or self.local_engine is not None
            or self.quality is not None
            or self.schema_version != "web-result-0.1"
            or self.cost.kind != "mock"
            or self.cost.actual_external_request_count != 0
            or self.cost.llm_usage is not None
        ):
            raise ValueError("Mock provenance mismatch")
        segments = {s.segment_id: s for s in self.segments}
        if not 1 <= len(segments) <= 4 or len(segments) != len(self.segments):
            raise ValueError("구간은 비어 있거나 중복될 수 없습니다.")
        previous_end = 0
        for s in self.segments:
            if not previous_end <= s.start_ms < s.end_ms <= self.duration_ms:
                raise ValueError("잘못된 구간 시각·순서입니다.")
            if s.end_ms - s.start_ms > 15000:
                raise ValueError("Mock 구간은 15초 이하여야 합니다.")
            previous_end = s.end_ms
            if s.original_text != s.local_text:
                raise ValueError("Mock은 로컬 원문을 변경하지 않습니다.")
            if s.source == "retranscribed":
                valid = (
                    s.retranscribed_text is not None
                    and s.text == s.retranscribed_text
                    and s.error is None
                )
            else:
                valid = s.retranscribed_text is None and s.text == s.local_text
                valid = valid and ((s.error is not None) == (s.source == "retranscription_failed"))
            if not valid:
                raise ValueError("교체 결과·원문 유지·오류가 일치하지 않습니다.")
        targets = set()
        windows = set()
        sent_ms = successful_ms = failed = 0
        for w in self.windows:
            if w.window_id in windows or len(w.target_segment_ids) != 1 or len(w.timeline) != 1:
                raise ValueError("잘못된 Mock 요청 창입니다.")
            windows.add(w.window_id)
            segment_id = w.target_segment_ids[0]
            if segment_id not in segments or segment_id in targets:
                raise ValueError("중복되거나 존재하지 않는 교체 구간입니다.")
            targets.add(segment_id)
            s = segments[segment_id]
            p = w.timeline[0]
            if (p.clip_start_ms, p.clip_end_ms, p.source_start_ms, p.source_end_ms) != (
                0,
                w.clip_duration_ms,
                s.start_ms,
                s.end_ms,
            ) or w.clip_duration_ms != s.end_ms - s.start_ms:
                raise ValueError("전송·원본 시각 대응이 일치하지 않습니다.")
            is_failed = w.status == "failed"
            if is_failed != (w.error is not None) or is_failed != (
                s.source == "retranscription_failed"
            ):
                raise ValueError("요청 창과 구간 실패가 일치하지 않습니다.")
            if not is_failed and s.source != "retranscribed":
                raise ValueError("성공 창에는 교체 구간이 필요합니다.")
            if w.error != s.error:
                raise ValueError("요청 창과 구간 오류가 일치하지 않습니다.")
            sent_ms += w.clip_duration_ms
            successful_ms += 0 if is_failed else w.clip_duration_ms
            failed += int(is_failed)
        if any(s.source != "local" and s.segment_id not in targets for s in self.segments):
            raise ValueError("요청 없이 구간을 교체할 수 없습니다.")
        expected_metrics = Metrics(
            attempted_window_count=len(self.windows),
            failed_window_count=failed,
            retranscription_ratio=sent_ms / self.duration_ms,
            successful_retranscription_ratio=successful_ms / self.duration_ms,
        )
        if self.metrics != expected_metrics or self.cost.estimated_billable_seconds != 15 * len(
            self.windows
        ):
            raise ValueError("처리 기록과 지표·모의 과금이 일치하지 않습니다.")
        if self.outcome != ("partial_success" if failed else "success"):
            raise ValueError("완료 결과와 구간 실패가 일치하지 않습니다.")
        return self

    def validate_local(self) -> "PipelineResult":
        v2 = self.producer == "v2-local-pipeline-v1"
        fallback = bool(self.warnings)
        position_filter = self.llm.position_filter if self.llm else None
        cloud = self.clova
        review = self.audio_review
        if review and (not v2 or cloud or self.llm or fallback):
            raise ValueError("Audio review requires an independent v2 baseline")
        alignment = review.alignment if review else None
        aligned_texts = {}
        verified_rows = set()
        if alignment is not None:
            if review.error or self.transcription_v2 is None:
                raise ValueError("Slot results require a valid v2 baseline")
            alignment.validate_mapping(
                self.transcription_v2, self.duration_ms, review.enable_gap_slots
            )
            aligned_texts = alignment.row_texts()
            verified_rows = {
                s.segment_id for s in alignment.slots if s.segment_id and not s.fallback_reason
            }
        if fallback and (
            len(self.warnings) != 1 or self.outcome != "partial_success" or self.llm is not None
        ):
            raise ValueError("Invalid local fallback result")
        live = review and review.profile.mode == "vertex_audio"
        usage = (
            self.llm.external_usage
            if self.llm
            else self.cost.llm_usage
            if fallback or live
            else None
        )
        if live and (
            usage is None
            or usage.model != review.profile.model
            or sum(r.hedge for r in usage.requests) > review.profile.max_hedge_calls
            or len(usage.requests) > review.profile.max_external_requests
            or any(
                r.attempt != n or not r.unit_id or not r.request_sha256
                for n, r in enumerate(usage.requests, 1)
            )
        ):
            raise ValueError("Invalid Vertex audio usage")
        if (
            fallback
            and usage is not None
            and (self.warnings[0].provider != "vertex_gemini" or usage.provider != "vertex_gemini")
        ):
            raise ValueError("Fallback usage provider mismatch")
        if self.llm and self.llm.provider == "vertex_gemini":
            if (
                usage is None
                or usage.provider != self.llm.provider
                or usage.model != self.llm.model
                or len(usage.requests) != self.llm.request_count
            ):
                raise ValueError("External LLM usage missing/inconsistent")
            if any(
                r.state != "response_received"
                or r.http_status is None
                or not 200 <= r.http_status < 300
                for r in usage.requests
            ):
                raise ValueError("Incomplete external LLM request in successful output")
        elif usage is not None and not fallback and not live:
            raise ValueError("Unexpected external LLM usage")
        expected_cost = (
            Cost.for_external_usage(usage)
            if usage is not None
            else Cost(kind="unavailable", estimated_billable_seconds=0)
        )
        if cloud:
            if fallback or (not v2 and not isinstance(self.local_engine, ResidentProvenance)):
                raise ValueError("CLOVA requires a persistent baseline and completed LLM stage")
            expected_cost = expected_cost.with_clova(cloud)
        version = (
            SLOT_REVIEW_RESULT_VERSION
            if alignment is not None
            else AUDIO_REVIEW_RESULT_VERSION
            if review
            else V2_RESULT_VERSION
            if v2
            else "web-result-0.6"
            if cloud
            else "web-result-0.5"
            if position_filter
            else "web-result-0.4"
            if fallback
            else "web-result-0.3"
            if self.llm
            else "web-result-0.2"
        )
        # PR #7 produced 0.5 for pre-integration v2 results. The producer and
        # v2 document distinguish them from 0.5 Vertex-filtered results.
        legacy_v2 = (
            v2
            and self.schema_version == "web-result-0.5"
            and not cloud
            and not position_filter
            and not review
        )
        if (
            (self.schema_version != version and not legacy_v2)
            or self.producer
            != (
                "v2-local-pipeline-v1"
                if v2
                else "resident-local-pipeline-v1"
                if isinstance(self.local_engine, ResidentProvenance)
                else "v1-local-pipeline-v1"
            )
            or self.local_engine is None
        ):
            raise ValueError("Local engine provenance missing")
        if self.local_engine.normalized_duration_ms != self.duration_ms:
            raise ValueError("Normalized duration mismatch")
        if isinstance(self.local_engine, ResidentProvenance):
            raw = self.local_engine.transcript.segments
            if len(raw) != len(self.segments):
                raise ValueError("Resident projection count mismatch")
            for original, projected in zip(raw, self.segments, strict=True):
                if (
                    projected.segment_id != str(original.segment_id)
                    or projected.start_ms != round(original.words[0].start_sec * 1000)
                    or projected.end_ms != round(original.words[-1].end_sec * 1000)
                    or projected.original_text != original.text
                    or projected.confidence
                    != Confidence(
                        kind="whisper_mean_token_nll",
                        value=original.mean_token_nll,
                        higher_is_better=False,
                    )
                ):
                    raise ValueError("Resident projection differs from original words/tokens")
        keep_local = {w.target.segment_id: w for w in cloud.windows} if cloud else {}
        incomplete = any(w.state not in {"replaced", "empty"} for w in keep_local.values())
        if (
            self.outcome
            != (
                "partial_success"
                if fallback or position_filter or incomplete or (review and review.partial)
                else "success"
            )
            or self.windows
            or self.cost != expected_cost
        ):
            raise ValueError("Local-only output must not contain retranscription or Mock cost")
        expected_metrics = (
            clova_metrics(cloud, self.duration_ms)
            if cloud
            else Metrics(retranscription_ratio=0, successful_retranscription_ratio=0)
        )
        if self.metrics != expected_metrics:
            raise ValueError("Local-only metrics mismatch")
        transcript = self.transcription_v2
        if isinstance(self.local_engine, ResidentProvenance):
            transcript = self.local_engine.transcript
        raw_by_id = (
            {str(item.segment_id): item for item in transcript.segments} if transcript else {}
        )
        seen, previous_start = set(), -1
        for segment in self.segments:
            if (
                segment.segment_id in seen
                or not previous_start <= segment.start_ms < segment.end_ms <= self.duration_ms
            ):
                raise ValueError("Invalid local segment identity/time")
            seen.add(segment.segment_id)
            previous_start = segment.start_ms
            assessment = segment.llm_assessment
            if (self.llm is None) != (assessment is None):
                raise ValueError("Incomplete LLM assessment")
            if assessment is not None:
                if assessment.segment_id != segment.segment_id:
                    raise ValueError("LLM assessment identity mismatch")
                assessment.validate_text(segment.local_text)
            if segment.original_text != segment.local_text or (not v2 and segment.review is None):
                raise ValueError("Local baseline was modified")
            window = keep_local.get(segment.segment_id)
            if window:
                raw = raw_by_id.get(segment.segment_id)
                expected_bounds = clova_target_range(
                    segment.start_ms,
                    segment.end_ms,
                    raw.words[0].start_sec if raw and raw.words else None,
                    raw.words[-1].end_sec if raw and raw.words else None,
                    policy=cloud.selection_policy,
                    duration_ms=self.duration_ms,
                )
                if (
                    expected_bounds is None
                    or (window.target.start_ms, window.target.end_ms) != expected_bounds
                ):
                    raise ValueError("CLOVA target differs from local time range")
            if review and not review.error:
                reviewed = alignment is None or segment.segment_id in verified_rows
                if (
                    segment.source != ("gemini_reviewed" if reviewed else "local")
                    or (
                        alignment is not None
                        and segment.text != aligned_texts.get(segment.segment_id)
                    )
                    or not segment.text.strip()
                    or segment.retranscribed_text is not None
                    or segment.error is not None
                ):
                    raise ValueError("Invalid Gemini review result")
            elif window and window.state == "replaced":
                if (segment.source, segment.text, segment.retranscribed_text, segment.error) != (
                    "retranscribed",
                    window.retranscribed_text,
                    window.retranscribed_text,
                    None,
                ):
                    raise ValueError("Invalid CLOVA replacement")
            elif window and window.error:
                if (segment.source, segment.text, segment.retranscribed_text, segment.error) != (
                    "retranscription_failed",
                    segment.local_text,
                    None,
                    window.error,
                ):
                    raise ValueError("Unsuccessful CLOVA window must retain local text")
            elif (
                segment.source != "local"
                or segment.retranscribed_text is not None
                or segment.error is not None
                or segment.text != segment.local_text
            ):
                raise ValueError("Local baseline was modified")
        if position_filter:
            position_filter.validate_segments(seen)
        if self.quality is not None:
            self.quality.validate_segments(seen)
        if not set(keep_local).issubset(seen):
            raise ValueError("CLOVA target segment missing")
        if v2:
            if (
                not isinstance(self.local_engine, LocalProvenance)
                or self.transcription_v2 is None
                or not all(
                    (
                        self.local_engine.package_version,
                        self.local_engine.code_revision,
                        self.local_engine.assets_revision,
                    )
                )
            ):
                raise ValueError("V2 data/provenance missing")
            self.transcription_v2.validate_duration(self.duration_ms)
            # Validate the projection again when loading persisted/checkpointed data.
            expected = [
                Segment.model_validate(s)
                for s in self.transcription_v2.web_segments(self.duration_ms)
            ]
            if len(expected) != len(self.segments) or any(
                (a.segment_id, a.start_ms, a.end_ms, a.local_text, a.confidence, a.review)
                != (b.segment_id, b.start_ms, b.end_ms, b.local_text, b.confidence, b.review)
                for a, b in zip(expected, self.segments)
            ):
                raise ValueError("V2 projection differs from engine data")
        elif self.transcription_v2 is not None:
            raise ValueError("V1 result cannot contain v2 data")
        return self

    def validate_context(self, context: PipelineContext) -> None:
        if self.pipeline_mode != context.settings.pipeline_mode:
            raise ValueError("Result execution mode mismatch")
        source_duration = (
            self.local_engine.source_duration_ms
            if self.pipeline_mode == "local" and self.local_engine
            else self.duration_ms
        )
        if (self.job_id, self.settings_revision, source_duration) != (
            context.job_id,
            context.settings_revision,
            context.duration_ms,
        ):
            raise ValueError("엔진 응답이 작업 실행 문맥과 일치하지 않습니다.")
        if self.pipeline_mode == "local":
            if (
                self.local_engine is None
                or self.local_engine.engine_revision != context.settings.local_engine_revision
            ):
                raise ValueError("Local engine profile changed")
            expected_provider = (
                "v2"
                if self.transcription_v2 is not None
                else "resident"
                if isinstance(self.local_engine, ResidentProvenance)
                else "v1"
            )
            if context.settings.local_stt_provider != expected_provider:
                raise ValueError("Result engine protocol differs from job snapshot")
            if context.settings.audio_review_provider != "none":
                if (
                    (
                        context.settings.audio_review_provider == "vertex_gemini_live"
                        and not context.settings.gemini_audio_confirmed
                    )
                    or self.audio_review is None
                    or self.audio_review.profile != context.settings.audio_review_profile
                    or self.audio_review.enable_gap_slots != context.settings.enable_gap_slots
                ):
                    raise ValueError("Audio review differs from job snapshot")
            elif self.audio_review is not None:
                raise ValueError("Unexpected audio review")
            if context.settings.cloud_stt_provider == "clova" and not self.warnings:
                if (
                    self.clova is None
                    or self.clova.selection_policy != context.settings.clova_selection_policy
                    or self.clova.transfer_mode != context.settings.clova_transfer_mode
                    or str(self.clova.connection_version)
                    != context.settings.clova_connection_version
                    or self.clova.allowed_units
                    != estimated_budget_units(
                        self.duration_ms, context.settings.budget_ratio, CLOVA_UNIT_MS
                    )
                    or (self.clova.allowed_units and not context.settings.clova_audio_confirmed)
                ):
                    raise ValueError("CLOVA result differs from job snapshot")
            elif self.clova is not None:
                raise ValueError("Unexpected CLOVA result")
            if context.settings.llm_provider == "none":
                if self.llm is not None or self.warnings:
                    raise ValueError("Unexpected LLM run")
            elif self.warnings:
                warning = self.warnings[0]
                if (
                    warning.provider != context.settings.llm_provider
                    or warning.profile_revision != context.settings.llm_profile_revision
                ):
                    raise ValueError("LLM fallback configuration mismatch")
            elif self.llm is None or (
                self.llm.provider != context.settings.llm_provider
                or self.llm.profile_revision != context.settings.llm_profile_revision
            ):
                raise ValueError("LLM execution configuration mismatch")
        elif len(self.windows) > mock_allowed_units(
            context.duration_ms, context.settings.budget_ratio
        ):
            raise ValueError("모의 재전사 비용 한도를 초과했습니다.")


class Pipeline(Protocol):
    def process(self, context: PipelineContext) -> PipelineResult: ...
