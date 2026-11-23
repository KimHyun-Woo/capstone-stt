"""Gemini risk judging for the hybrid script, reusing 승훈's VertexRiskAssessor.

Config file = the same JSON as var/vertex.json (VertexRiskConfig fields).
For auth_mode "api_key" the key comes from an "api_key" field in that file or
GEMINI_API_KEY; it is sent only as a header and never written to the report.

Outside the web worker the assessor's checkpoint/resume hooks are no-ops.
"""

import json
import os
from collections import Counter
from collections.abc import Sequence
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from stt_service.adapters.engines.vertex import VertexRiskAssessor
from stt_service.domain.llm import RiskAssessment, RiskResponse, VertexRiskConfig
from stt_service.domain.models import ServiceError
from stt_service.domain.results import Segment


@contextmanager
def lenient_spans(repairs: Counter):
    """Let a slightly-off Gemini answer through instead of failing the whole run.

    The service rejects the whole job when one span is outside its text or an
    id is missing. For the hybrid script that is too strict: drop bad spans,
    drop unknown/duplicate ids, give missing ids no spans, and count each fix.
    Only this script uses it; the web service keeps the strict check.
    """
    original = RiskResponse.validate_inputs

    def repair(self, originals):
        kept, seen = [], set()
        for item in self.assessments:
            if item.segment_id not in originals or item.segment_id in seen:
                repairs["unknown_or_duplicate_id"] += 1
                continue
            seen.add(item.segment_id)
            size = len(originals[item.segment_id])
            good = [s for s in item.spans if 0 <= s.start_char < s.end_char <= size]
            repairs["span_outside_text"] += len(item.spans) - len(good)
            item.spans = good
            kept.append(item)
        for segment_id in originals:
            if segment_id not in seen:
                repairs["missing_id"] += 1
                kept.append(RiskAssessment(segment_id=segment_id, spans=[]))
        self.assessments = kept

    RiskResponse.validate_inputs = repair
    try:
        yield
    finally:
        RiskResponse.validate_inputs = original


def explain(exc: ServiceError) -> str:
    """Why Vertex failed, without echoing transcript text (pydantic inputs are left out)."""
    cause = exc.__cause__
    if cause is None:
        return ""
    if isinstance(cause, ValidationError):
        parts = [f"{'.'.join(map(str, e['loc']))}:{e['type']}" for e in cause.errors()[:5]]
        return f"{type(cause).__name__} " + ", ".join(parts)
    return f"{type(cause).__name__}: {str(cause)[:160]}"


def llm_inputs(segments: Sequence[Segment]) -> list[dict]:
    """Same shape the service sends (domain/resume.llm_inputs)."""
    return [
        {
            "segment_id": s.segment_id,
            "local_text": s.local_text,
            "confidence": s.confidence.model_dump() if s.confidence else None,
            "context_before": segments[i - 1].local_text if i else None,
            "context_after": segments[i + 1].local_text if i + 1 < len(segments) else None,
        }
        for i, s in enumerate(segments)
    ]


def load_gemini(path: Path, *, transport=None, overrides=None) -> VertexRiskAssessor:
    data = json.loads(path.read_text(encoding="utf-8"))
    key = data.pop("api_key", None) or os.environ.get("GEMINI_API_KEY")
    config = VertexRiskConfig.model_validate(data | dict(overrides or {}))
    headers = None
    if config.auth_mode == "api_key":
        if not key:
            raise SystemExit("Gemini api_key가 없습니다 (설정 파일 api_key 또는 GEMINI_API_KEY).")
        headers = lambda _url, _project: {"x-goog-api-key": key}  # noqa: E731
    return VertexRiskAssessor(config, transport=transport, headers_factory=headers)


def assess(assessor: VertexRiskAssessor, segments: Sequence[Segment]) -> dict:
    """Call Gemini once per batch. Returns the report's "llm" block."""
    return assess_inputs(assessor, llm_inputs(segments))


def assess_inputs(assessor: VertexRiskAssessor, inputs: list[dict], *, lenient=True) -> dict:
    """Call Gemini. On failure the ServiceError carries `usage` (per-request tokens/state)."""
    repairs: Counter = Counter()
    seen = []
    try:
        if lenient:
            with lenient_spans(repairs):
                evaluation = assessor.assess(uuid4(), inputs, on_usage=seen.append)
        else:
            evaluation = assessor.assess(uuid4(), inputs, on_usage=seen.append)
    except ServiceError as exc:
        exc.usage = seen[-1].model_dump(mode="json") if seen else None
        raise
    requests = evaluation.run.external_usage.requests if evaluation.run.external_usage else []

    def total(field):
        return sum(getattr(r, field) or 0 for r in requests)

    return {
        "provider": "vertex_gemini",
        "model": evaluation.run.model,
        "request_count": evaluation.run.request_count,
        "prompt_tokens": total("prompt_tokens"),
        "output_tokens": total("output_tokens"),
        "total_tokens": total("total_tokens"),
        "thoughts_tokens": total("thoughts_tokens"),
        "repairs": dict(repairs),
        "assessments": [a.model_dump(mode="json") for a in evaluation.response.assessments],
    }


def attach(segments: Sequence[Segment], assessments: Sequence[dict]) -> list[Segment]:
    """Put each assessment on its segment. Unknown ids or bad spans raise ValueError."""
    by_id = {a["segment_id"]: RiskAssessment.model_validate(a) for a in assessments}
    unknown = set(by_id) - {s.segment_id for s in segments}
    if unknown:
        raise ValueError(f"LLM 결과에 없는 세그먼트가 있습니다: {sorted(unknown)[:3]}")
    attached = []
    for s in segments:
        item = by_id.get(s.segment_id)
        if item is not None:
            item.validate_text(s.local_text)
        attached.append(s.model_copy(update={"llm_assessment": item}))
    return attached
