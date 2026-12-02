"""Vertex Gemini REST + ADC. No AI Studio key, model retries, or credit assumptions."""

import json
import time
from collections import Counter
from typing import Any
from uuid import UUID

import google.auth
import httpx
import requests
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request

from stt_service.domain.checkpoints import checkpoint
from stt_service.domain.llm import (
    ExternalLlmUsage,
    ExternalRequestUsage,
    PositionExclusion,
    PositionExclusionCode,
    PositionFilter,
    RiskAssessment,
    RiskEvaluation,
    RiskResponse,
    RiskRun,
    RiskSpan,
    SegmentPositionExclusions,
    VertexRiskConfig,
    validate_risk_segment_ids,
)
from stt_service.domain.models import ServiceError
from stt_service.domain.resume import cached_batch, current_resume, notice_batch
from stt_service.domain.timing import report_progress, timed

from .llm import SYSTEM_PROMPT, _parse_json, _strict_object, build_batches


class AdcHeaders:
    def __init__(self):
        self.credentials = None

    def __call__(self, url: str, project_id: str) -> dict[str, str]:
        with requests.Session() as session:
            session.trust_env = False
            request = Request(session=session)
            if self.credentials is None:
                self.credentials, _ = google.auth.default(
                    scopes=["https://www.googleapis.com/auth/cloud-platform"],
                    request=request,
                    quota_project_id=project_id,
                )
            headers = {}
            self.credentials.before_request(request, "POST", url, headers)
        return headers


def response_schema() -> dict:
    """Resolve Pydantic refs and retain the documented Vertex schema subset."""
    schema = RiskResponse.model_json_schema()
    definitions = schema.get("$defs", {})

    def convert(node):
        if "$ref" in node:
            return convert(definitions[node["$ref"].rsplit("/", 1)[-1]])
        output = {}
        if "type" in node:
            output["type"] = node["type"].upper()
        for key in ("required", "minimum", "maximum", "minItems", "maxItems", "description"):
            if key in node:
                output[key] = node[key]
        if "properties" in node:
            output["properties"] = {
                name: convert(value) for name, value in node["properties"].items()
            }
            output["propertyOrdering"] = list(output["properties"])
        if "items" in node:
            output["items"] = convert(node["items"])
        return output

    return convert(schema)


class VertexSpan(RiskSpan):
    # Offsets are checked separately, while all other fields keep the same validation.
    start_char: Any
    end_char: Any


class VertexAssessment(RiskAssessment):
    spans: list[VertexSpan]


class VertexResponse(RiskResponse):
    assessments: list[VertexAssessment]


def _invalid_constant(_value):
    raise ValueError("Nonstandard Vertex JSON number")


def _offset_error(start, end, length: int) -> PositionExclusionCode | None:
    if type(start) is not int or type(end) is not int:
        return "offset_not_integer"
    if not (0 <= start <= length and 0 <= end <= length):
        return "offset_out_of_bounds"
    if start >= end:
        return "offset_empty_or_reversed"
    return None


def _filter_positions(
    content: str, originals: dict[str, str], *, cli_repairs: Counter[str] | None = None
):
    raw = VertexResponse.model_validate(
        json.loads(content, object_pairs_hook=_strict_object, parse_constant=_invalid_constant)
    )
    if cli_repairs is None:
        validate_risk_segment_ids([item.segment_id for item in raw.assessments], originals)
    assessments, exclusions = [], []
    seen = set()
    for item in raw.assessments:
        if cli_repairs is not None and (
            item.segment_id in seen or item.segment_id not in originals
        ):
            cli_repairs["unknown_or_duplicate_id"] += 1
            continue
        seen.add(item.segment_id)
        spans = []
        reasons: Counter[PositionExclusionCode] = Counter()
        length = len(originals[item.segment_id])
        for span in item.spans:
            code = _offset_error(span.start_char, span.end_char, length)
            if code is not None:
                reasons[code] += 1
            else:
                spans.append(RiskSpan.model_validate(span.model_dump()))
        assessments.append(RiskAssessment(segment_id=item.segment_id, spans=spans))
        if reasons:
            if cli_repairs is not None:
                cli_repairs["span_outside_text"] += sum(reasons.values())
            exclusions.append(
                SegmentPositionExclusions(
                    segment_id=item.segment_id,
                    reasons=[
                        PositionExclusion(code=code, count=count) for code, count in reasons.items()
                    ],
                )
            )
    if cli_repairs is not None:
        for segment_id in originals:
            if segment_id not in seen:
                cli_repairs["missing_id"] += 1
                assessments.append(RiskAssessment(segment_id=segment_id, spans=[]))
    result = RiskResponse(assessments=assessments)
    result.validate_inputs(originals)
    return result, exclusions


def _position_filter(exclusions: list[SegmentPositionExclusions]) -> PositionFilter | None:
    if exclusions:
        return PositionFilter(policy_version="vertex-position-filter-v1", segments=exclusions)
    return None


class VertexRiskAssessor:
    def __init__(self, config: VertexRiskConfig, *, transport=None, headers_factory=None):
        self.config, self.transport = config, transport
        if headers_factory is not None:
            self.headers_factory = headers_factory
        elif config.auth_mode == "adc":
            self.headers_factory = AdcHeaders()
        else:

            def missing_key(*_args):
                raise ServiceError(
                    "CREDENTIAL_UNAVAILABLE",
                    "API 키 모드는 암호화된 연결 버전이 필요합니다. ADC로 자동 전환하지 않습니다.",
                )

            self.headers_factory = missing_key

    @timed("llm_risk")
    def assess(
        self,
        transcript_id: UUID,
        inputs: list[dict],
        *,
        on_usage=None,
        cli_repairs: Counter[str] | None = None,
    ) -> RiskEvaluation:
        config = self.config
        if not config.allow_text_export:
            raise ServiceError(
                "LLM_EXPORT_DISABLED", "Vertex로 텍스트를 전송하도록 허용되지 않았습니다."
            )
        batches = build_batches(inputs, config)
        cached = {
            number: cached_batch("vertex_gemini", number, transcript_id, batch, config.fingerprint)
            for number, batch in enumerate(batches, 1)
        }
        request_count = sum(value is None for value in cached.values())
        runtime = current_resume()
        history = runtime.plan.external_history_count if runtime else 0
        if history + request_count > config.max_requests_per_job:
            raise ServiceError(
                "LLM_REQUEST_LIMIT",
                "예상 LLM 요청 수가 작업별 한도를 넘었습니다. 외부 요청은 시작하지 않았습니다.",
            )
        if runtime and request_count > runtime.plan.max_external_requests:
            raise ServiceError("RESUME_NOT_AVAILABLE", "확인한 추가 외부 요청 수를 초과합니다.")
        usage = ExternalLlmUsage(model=config.model)

        def notify():
            if on_usage is not None:
                on_usage(usage.model_copy(deep=True))

        notify()
        assessments, exclusions = [], []
        reused = len(batches) - request_count
        completed = sum(len(batch) for n, batch in enumerate(batches, 1) if cached[n] is not None)
        report_progress("llm", completed, len(inputs), batches=len(batches), reused=reused)
        deadline = time.monotonic() + config.total_timeout_seconds
        with httpx.Client(
            transport=self.transport, trust_env=False, follow_redirects=False
        ) as client:
            for number, batch in enumerate(batches, 1):
                saved = cached[number]
                if saved is not None:
                    notice_batch("vertex_gemini", number)
                    assessments.extend(saved.response.assessments)
                    if saved.position_filter is not None:
                        exclusions.extend(saved.position_filter.segments)
                    continue
                try:
                    headers = self.headers_factory(config.endpoint, config.project_id)
                except (GoogleAuthError, requests.RequestException, OSError, ValueError) as exc:
                    raise ServiceError(
                        "LLM_AUTH_FAILED",
                        "Vertex의 등록된 인증을 확인해 주세요. 인증 원문은 공개하지 않습니다.",
                    ) from exc
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ServiceError(
                        "SELECTION_FAILED", "Vertex 판별의 전체 시간 제한을 넘었습니다.", True
                    )
                record = ExternalRequestUsage(attempt=len(usage.requests) + 1, state="prepared")
                usage.requests.append(record)
                # Persist before any billable request; if this fails, do not send.
                notify()
                body = {
                    "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
                    "contents": [
                        {
                            "role": "user",
                            "parts": [
                                {
                                    "text": json.dumps(
                                        {
                                            "transcript_id": str(transcript_id),
                                            "segments": batch,
                                        },
                                        ensure_ascii=False,
                                    )
                                }
                            ],
                        }
                    ],
                    "generationConfig": {
                        "temperature": 0,
                        "candidateCount": 1,
                        "maxOutputTokens": config.max_output_tokens,
                        "responseMimeType": "application/json",
                        "responseSchema": response_schema(),
                    },
                }
                try:
                    with client.stream(
                        "POST",
                        config.endpoint,
                        headers=headers,
                        json=body,
                        timeout=min(config.timeout_seconds, remaining),
                    ) as response:
                        record.http_status = response.status_code
                        record.state = "response_received"
                        notify()
                        response.raise_for_status()
                        output = bytearray()
                        for chunk in response.iter_bytes():
                            if time.monotonic() >= deadline:
                                raise TimeoutError("Vertex total deadline")
                            if len(output) + len(chunk) > config.max_response_bytes:
                                raise ValueError("Vertex response limit")
                            output.extend(chunk)
                    envelope = _parse_json(output)
                    raw_usage = envelope.get("usageMetadata", {})
                    fields = {
                        "prompt_tokens": "promptTokenCount",
                        "output_tokens": "candidatesTokenCount",
                        "thoughts_tokens": "thoughtsTokenCount",
                        "total_tokens": "totalTokenCount",
                    }
                    parsed_usage = ExternalRequestUsage.model_validate(
                        record.model_dump()
                        | {
                            "response_id": envelope.get("responseId"),
                            **{target: raw_usage.get(source) for target, source in fields.items()},
                        }
                    )
                    record = parsed_usage
                    usage.requests[-1] = record
                    notify()  # Usage survives blocked or contract-invalid model output.
                    candidates = envelope["candidates"]
                    if len(candidates) != 1 or candidates[0].get("finishReason") not in {
                        "STOP",
                        "FINISH_REASON_STOP",
                    }:
                        raise ValueError("Blocked/incomplete Vertex response")
                    parts = candidates[0]["content"]["parts"]
                    content = "".join(
                        part["text"] for part in parts if not part.get("thought", False)
                    )
                    result, excluded = _filter_positions(
                        content,
                        {item["segment_id"]: item["local_text"] for item in batch},
                        cli_repairs=cli_repairs,
                    )
                    position_filter = _position_filter(excluded)
                    diagnostics = (
                        {"position_filter": position_filter.model_dump(mode="json")}
                        if position_filter is not None
                        else {}
                    )
                    checkpoint(
                        "llm_batch",
                        f"vertex_gemini-{number:06d}",
                        {
                            "transcript_id": str(transcript_id),
                            "provider": "vertex_gemini",
                            "profile_revision": config.fingerprint,
                            "inputs": batch,
                            "response": result.model_dump(mode="json"),
                            "usage": record.model_dump(mode="json"),
                            **diagnostics,
                        },
                    )
                    assessments.extend(result.assessments)
                    exclusions.extend(excluded)
                    completed += len(batch)
                    report_progress(
                        "llm", completed, len(inputs), batches=len(batches), reused=reused
                    )
                except (httpx.HTTPError, TimeoutError) as exc:
                    record.state = "failed"
                    notify()
                    raise ServiceError(
                        "SELECTION_FAILED",
                        "Vertex 요청에 실패했습니다. 자동 재시도하지 않으며 비용 적용 여부는 결제 내역을 확인해 주세요.",
                        True,
                    ) from exc
                except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
                    record.state = "failed"
                    notify()
                    raise ServiceError(
                        "SELECTION_FAILED",
                        "Vertex의 응답·위험 위치가 판별 계약과 일치하지 않습니다.",
                    ) from exc
        result = RiskResponse(assessments=assessments)
        result.validate_inputs({item["segment_id"]: item["local_text"] for item in inputs})
        return RiskEvaluation(
            transcript_id=transcript_id,
            response=result,
            run=RiskRun(
                provider="vertex_gemini",
                model=config.model,
                profile_revision=config.fingerprint,
                request_count=request_count,
                reused_batch_count=sum(value is not None for value in cached.values()),
                external_usage=usage,
                position_filter=_position_filter(exclusions),
            ),
        )
