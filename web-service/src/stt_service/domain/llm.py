"""Provider-independent risk assessment. Positions refer to the unchanged local text."""

import hashlib
import ipaddress
import json
from typing import Literal, Protocol
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .models import ServiceError

RISK_PROMPT_VERSION = "risk-spans-v2"
PositionExclusionCode = Literal[
    "offset_not_integer", "offset_out_of_bounds", "offset_empty_or_reversed"
]


def build_batches(inputs: list[dict], config) -> list[list[dict]]:
    batches, batch = [], []
    for item in inputs:
        proposed = batch + [item]
        if batch and (
            len(proposed) > config.batch_size
            or len(json.dumps(proposed, ensure_ascii=False)) > config.max_input_chars
        ):
            batches.append(batch)
            batch = []
        batch.append(item)
        if len(json.dumps(batch, ensure_ascii=False)) > config.max_input_chars:
            raise ServiceError("SELECTION_FAILED", "LLM 입력이 설정한 요청 크기를 넘었습니다.")
    if batch:
        batches.append(batch)
    return batches


class RiskSpan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start_char: int = Field(ge=0, strict=True)
    end_char: int = Field(gt=0, strict=True)
    risk_score: float = Field(ge=0, le=1, strict=True, allow_inf_nan=False)
    reasons: list[str] = Field(min_length=1)


class RiskAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    segment_id: str = Field(min_length=1)
    spans: list[RiskSpan]

    def validate_text(self, text: str) -> None:
        for span in self.spans:
            if not 0 <= span.start_char < span.end_char <= len(text):
                raise ValueError("Risk span outside original text")


class RiskResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assessments: list[RiskAssessment]

    def validate_inputs(self, originals: dict[str, str]) -> None:
        validate_risk_segment_ids([item.segment_id for item in self.assessments], originals)
        for item in self.assessments:
            item.validate_text(originals[item.segment_id])


def validate_risk_segment_ids(ids: list[str], originals: dict[str, str]) -> None:
    if len(ids) != len(set(ids)) or set(ids) != set(originals):
        raise ValueError("Missing, duplicate or unknown risk segment")


class PositionExclusion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: PositionExclusionCode
    count: int = Field(gt=0, strict=True)


class SegmentPositionExclusions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    segment_id: str = Field(min_length=1)
    reasons: list[PositionExclusion] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_reasons(self):
        if len({reason.code for reason in self.reasons}) != len(self.reasons):
            raise ValueError("Duplicate position exclusion reason")
        return self


class PositionFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    policy_version: Literal["vertex-position-filter-v1", "span-text-filter-v2"]
    segments: list[SegmentPositionExclusions] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_segments(self):
        if len({segment.segment_id for segment in self.segments}) != len(self.segments):
            raise ValueError("Duplicate position exclusion segment")
        return self

    def validate_segments(self, segment_ids):
        if not {segment.segment_id for segment in self.segments}.issubset(segment_ids):
            raise ValueError("Unknown position exclusion segment")


class RiskRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    profile_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    prompt_version: Literal["risk-spans-v1", "risk-spans-v2"] = RISK_PROMPT_VERSION
    request_count: int = Field(ge=0, strict=True)
    reused_batch_count: int = Field(default=0, ge=0, strict=True)
    external_usage: "ExternalLlmUsage | None" = None
    position_filter: PositionFilter | None = None

    @model_validator(mode="after")
    def validate_position_filter(self):
        if self.position_filter is not None and self.provider not in {"vertex_gemini", "ollama"}:
            raise ValueError("Position exclusions require Vertex Gemini or Ollama")
        return self


class RiskEvaluation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contract_version: Literal["web-engine-0.1"] = "web-engine-0.1"
    transcript_id: UUID
    run: RiskRun
    response: RiskResponse


class RiskAssessor(Protocol):
    """Future external adapters implement this same contract; no provider is presumed."""

    def assess(self, transcript_id: UUID, inputs: list[dict]) -> RiskEvaluation: ...


class OllamaRiskConfig(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, str_strip_whitespace=True, validate_default=True
    )
    base_url: str = "http://127.0.0.1:11434"
    model: str = Field(min_length=1)
    timeout_seconds: float = Field(default=120, gt=0, le=3600, allow_inf_nan=False)
    total_timeout_seconds: float = Field(default=1800, gt=0, le=86400, allow_inf_nan=False)
    batch_size: int = Field(default=8, ge=1, le=100, strict=True)
    max_input_chars: int = Field(default=24000, ge=1000, strict=True)
    max_response_bytes: int = Field(default=262144, ge=1024, strict=True)
    think: bool | None = Field(default=False, strict=True)
    keep_alive: str | int = "30s"
    unload_after_job: bool = Field(default=True, strict=True)

    @field_validator("keep_alive", mode="before")
    @classmethod
    def reject_bool_keep_alive(cls, value):
        if isinstance(value, bool):
            raise ValueError("keep_alive must not be a boolean")
        return value

    @model_validator(mode="after")
    def local_endpoint(self):
        if (isinstance(self.keep_alive, int) and self.keep_alive < 0) or (
            isinstance(self.keep_alive, str) and not self.keep_alive
        ):
            raise ValueError("keep_alive must be a non-empty duration string or non-negative int")
        parsed = urlsplit(self.base_url)
        host = parsed.hostname
        loopback = host == "localhost"
        if not loopback and host:
            try:
                loopback = ipaddress.ip_address(host).is_loopback
            except ValueError:
                pass
        if (
            parsed.scheme not in {"http", "https"}
            or not loopback
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
            or self.model.endswith((":cloud", "-cloud"))
        ):
            raise ValueError("Use a loopback Ollama endpoint and an installed local model")
        _ = parsed.port  # Validate port syntax without making a network request.
        return self

    @property
    def fingerprint(self) -> str:
        value = self.model_dump() | {"prompt_version": RISK_PROMPT_VERSION}
        value["base_url"] = self.base_url.rstrip("/")
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode("utf-8")).hexdigest()


class ExternalRequestUsage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    attempt: int = Field(gt=0, strict=True)
    state: Literal["prepared", "response_received", "failed"]
    http_status: int | None = Field(default=None, ge=100, le=599, strict=True)
    hedge: bool = Field(default=False, strict=True, exclude_if=lambda v: not v)
    unit_id: str | None = Field(default=None, exclude_if=lambda v: v is None)
    request_sha256: str | None = Field(
        default=None, pattern=r"^[0-9a-f]{64}$", exclude_if=lambda v: v is None
    )
    audio_tokens: int | None = Field(
        default=None, ge=0, strict=True, exclude_if=lambda v: v is None
    )
    response_id: str | None = Field(default=None, max_length=256)
    prompt_tokens: int | None = Field(default=None, ge=0, strict=True)
    output_tokens: int | None = Field(default=None, ge=0, strict=True)
    thoughts_tokens: int | None = Field(default=None, ge=0, strict=True)
    total_tokens: int | None = Field(default=None, ge=0, strict=True)


class ExternalLlmUsage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: Literal["vertex_gemini"] = "vertex_gemini"
    model: str = Field(min_length=1)
    requests: list[ExternalRequestUsage] = Field(default_factory=list)
    estimated_amount: None = None
    credit_applied: None = None

    @property
    def confirmed_request_count(self) -> int | None:
        if any(request.http_status is None for request in self.requests):
            return None
        return len(self.requests)


class VertexRiskConfig(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, str_strip_whitespace=True, validate_default=True
    )
    project_id: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
    auth_mode: Literal["adc", "api_key"] = "adc"
    location: str = Field(default="global", pattern=r"^[a-z][a-z0-9-]{0,62}$")
    model: str = Field(pattern=r"^gemini-[a-z0-9][a-z0-9._-]{0,126}$")
    allow_job_audio_export: bool = Field(default=False, strict=True)
    audio_max_hedge_calls: int = Field(default=0, ge=0, le=10000, strict=True)
    audio_max_requests_per_job: int = Field(default=160, gt=0, le=10000, strict=True)
    allow_text_export: bool = Field(default=False, strict=True)
    max_requests_per_job: int = Field(gt=0, le=10000, strict=True)
    max_output_tokens: int = Field(gt=0, le=65536, strict=True)
    timeout_seconds: float = Field(default=120, gt=0, le=3600, allow_inf_nan=False)
    total_timeout_seconds: float = Field(default=1800, gt=0, le=86400, allow_inf_nan=False)
    batch_size: int = Field(default=12, ge=1, le=100, strict=True)
    thinking_budget: int | None = Field(default=0, ge=0, le=24576, strict=True)
    max_input_chars: int = Field(default=24000, ge=1000, strict=True)
    max_response_bytes: int = Field(default=262144, ge=1024, strict=True)

    @model_validator(mode="after")
    def authentication_scope(self):
        if self.audio_max_hedge_calls > self.audio_max_requests_per_job:
            raise ValueError("Audio hedge limit exceeds total request limit")
        if self.auth_mode == "adc" and self.project_id is None:
            raise ValueError("ADC requires a project")
        if self.auth_mode == "api_key" and (
            self.project_id is not None or self.location != "global"
        ):
            raise ValueError("Express API keys use a projectless global endpoint")
        return self

    @property
    def fingerprint(self) -> str:
        value = self.model_dump(
            exclude={
                "allow_job_audio_export",
                "audio_max_requests_per_job",
                "audio_max_hedge_calls",
            }
        ) | {
            "prompt_version": RISK_PROMPT_VERSION,
            "provider": "vertex_gemini",
        }
        if self.auth_mode == "adc":
            value.pop("auth_mode")  # Preserve existing file/ADC job fingerprints.
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode("utf-8")).hexdigest()

    @property
    def endpoint(self) -> str:
        if self.auth_mode == "api_key":
            return f"https://aiplatform.googleapis.com/v1/publishers/google/models/{self.model}:generateContent"
        host = (
            "aiplatform.googleapis.com"
            if self.location == "global"
            else f"{self.location}-aiplatform.googleapis.com"
        )
        return f"https://{host}/v1/projects/{self.project_id}/locations/{self.location}/publishers/google/models/{self.model}:generateContent"


RiskRun.model_rebuild()
