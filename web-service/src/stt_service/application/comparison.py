"""Read job-bound or server-configured comparison evidence without calling any engine."""
import math
import os
import tempfile
import time
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from stt_service.adapters.db.models import JobFileRow
from stt_service.domain.clova import CLOVA_UNIT_MS, ClovaRun
from stt_service.domain.models import ExecutionSettings, ServiceError
from stt_service.domain.results import Cost, Metrics, PipelineResult
from stt_service.domain.timing import JobTimings

Count = Annotated[int, Field(strict=True, ge=0, le=10**12)]
Amount = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=8)]
PositiveRate = Annotated[Decimal, Field(gt=0, max_digits=18, decimal_places=8)]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
CONVERTED_RATE_QUANTUM = Decimal("0.0001")
FX_RATE_QUANTUM = Decimal("0.01")
PRICING_FILENAME = "pricing.json"
FRANKFURTER_USD_KRW_URL = "https://api.frankfurter.dev/v1/latest?base=USD&symbols=KRW"
_MISSING_EVIDENCE = "__missing__"


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: UUID
    result_sha256: Digest


class RunUsage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    clova_units: Count | None
    llm_amount: Amount | None


class PriceBasis(Evidence):
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    effective_date: date
    unit_ms: int = Field(strict=True, gt=0)
    unit_price: Amount
    runs: dict[UUID, RunUsage]


class ServerPricing(BaseModel):
    model_config = ConfigDict(extra="forbid")
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    effective_date: date
    clova_unit_ms: Literal[15000] = CLOVA_UNIT_MS
    clova_unit_price: Amount
    vertex_input_per_1m: Amount | None = None
    vertex_output_per_1m: Amount | None = None
    vertex_input_usd_per_1m: Amount | None = None
    vertex_output_usd_per_1m: Amount | None = None
    usd_krw_rate: PositiveRate | None = None

    @model_validator(mode="after")
    def paired_and_converted_vertex_rates(self) -> "ServerPricing":
        usd_fields = (
            self.vertex_input_usd_per_1m,
            self.vertex_output_usd_per_1m,
            self.usd_krw_rate,
        )
        if any(value is not None for value in usd_fields):
            if self.currency != "KRW":
                raise ValueError("USD-to-KRW conversion requires KRW currency")
            if not all(value is not None for value in usd_fields):
                raise ValueError(
                    "Vertex USD input, USD output, and USD/KRW rate must be set together"
                )
            converted_in = (
                self.vertex_input_usd_per_1m * self.usd_krw_rate
            ).quantize(CONVERTED_RATE_QUANTUM, rounding=ROUND_HALF_UP)
            converted_out = (
                self.vertex_output_usd_per_1m * self.usd_krw_rate
            ).quantize(CONVERTED_RATE_QUANTUM, rounding=ROUND_HALF_UP)
            if converted_in >= Decimal("10000000000") or converted_out >= Decimal("10000000000"):
                raise ValueError("Converted KRW token rate exceeds allowed precision")
            self.vertex_input_per_1m = converted_in
            self.vertex_output_per_1m = converted_out
        if (self.vertex_input_per_1m is None) != (self.vertex_output_per_1m is None):
            raise ValueError("Vertex input and output token prices must be set together")
        return self


class ServerPricingState(BaseModel):
    configured: bool
    pricing: ServerPricing | None = None
    error: str | None = None


class ExchangeRateQuote(BaseModel):
    base: Literal["USD"] = "USD"
    quote: Literal["KRW"] = "KRW"
    rate: PositiveRate
    as_of: date
    source: str


class CerEvidence(Evidence):
    reference_sha256: Digest
    rule: Literal["alnum-lower-local-alignment-v1", "alnum-lower-whole-transcript-v2"]
    reference_chars: Count
    local_errors: Count
    final_errors: Count


class CostComparison(BaseModel):
    currency: str | None = None
    effective_date: date | None = None
    full: Decimal | None = None
    clova: Decimal | None = None
    llm: Decimal | None = None
    hybrid: Decimal | None = None
    known_hybrid: Decimal | None = None
    savings: Decimal | None = None
    savings_ratio: float | None = None
    reason: str | None = None
    source: Literal["job", "server"] | None = None


class QualityComparison(BaseModel):
    local_cer: float | None = None
    final_cer: float | None = None
    reason: str | None = None


class ChangedSegment(BaseModel):
    segment_id: str
    start_ms: int
    end_ms: int
    local_text: str
    text: str


class VertexUsageSummary(BaseModel):
    requests: int = 0
    unknown_responses: int = 0
    incomplete_usage: int = 0
    prompt_tokens: int | None = None
    audio_tokens: int | None = None
    output_tokens: int | None = None
    thoughts_tokens: int | None = None
    partial_token_fields: list[str] = Field(default_factory=list)
    known_amount: Decimal | None = None
    amount: Decimal | None = None
    reason: str | None = None


class AudioComparison(BaseModel):
    current: VertexUsageSummary
    cumulative: VertexUsageSummary
    reused_pieces: int | None
    reused_final: bool | None


class JobComparison(BaseModel):
    cost: CostComparison
    quality: QualityComparison
    changes: list[ChangedSegment]
    audio: AudioComparison | None = Field(default=None, exclude_if=lambda value: value is None)


def server_pricing_path(data_dir: Path) -> Path:
    return data_dir.resolve() / PRICING_FILENAME


def load_server_pricing(data_dir: Path) -> tuple[ServerPricing | None, str | None]:
    path = server_pricing_path(data_dir)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None, None
    except OSError:
        return None, "서버 단가 설정 읽기 오류"
    try:
        return ServerPricing.model_validate_json(raw), None
    except ValidationError:
        return None, "서버 단가 설정 형식 오류"


def get_server_pricing_state(data_dir: Path) -> ServerPricingState:
    pricing, error = load_server_pricing(data_dir)
    return ServerPricingState(configured=pricing is not None, pricing=pricing, error=error)


def save_server_pricing(data_dir: Path, pricing: ServerPricing) -> ServerPricingState:
    path = server_pricing_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = (pricing.model_dump_json(indent=2) + "\n").encode("utf-8")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".part", delete=False) as output:
            temporary = Path(output.name)
            output.write(body)
            output.flush()
            os.fsync(output.fileno())
        deadline = time.monotonic() + 2
        while True:
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.02)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return ServerPricingState(configured=True, pricing=pricing)


def delete_server_pricing(data_dir: Path) -> ServerPricingState:
    server_pricing_path(data_dir).unlink(missing_ok=True)
    return ServerPricingState(configured=False, pricing=None)


def fetch_usd_krw_rate(*, transport: httpx.BaseTransport | None = None) -> ExchangeRateQuote:
    """Explicit on-demand fetch of the public ECB USD->KRW reference rate (no credentials)."""
    try:
        with httpx.Client(
            transport=transport, trust_env=False, follow_redirects=False, timeout=5.0
        ) as client:
            response = client.get(FRANKFURTER_USD_KRW_URL)
            response.raise_for_status()
            payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise ServiceError(
            "EXCHANGE_RATE_UNAVAILABLE",
            "현재 환율을 불러오지 못했습니다. 오프라인이거나 외부 환율 서버에 연결할 수 없으니 환율을 직접 입력해 주세요.",
            True,
        ) from exc
    if not isinstance(payload, dict) or payload.get("base") != "USD":
        raise ServiceError(
            "EXCHANGE_RATE_UNAVAILABLE",
            "환율 응답 형식을 확인할 수 없습니다. 환율을 직접 입력해 주세요.",
            True,
        )
    rates = payload.get("rates")
    raw_rate = rates.get("KRW") if isinstance(rates, dict) else None
    raw_date = payload.get("date")
    if (
        isinstance(raw_rate, bool)
        or not isinstance(raw_rate, (int, float))
        or not math.isfinite(raw_rate)
        or not 0 < raw_rate < 100_000
        or not isinstance(raw_date, str)
    ):
        raise ServiceError(
            "EXCHANGE_RATE_UNAVAILABLE",
            "환율 숫자를 확인할 수 없습니다. 환율을 직접 입력해 주세요.",
            True,
        )
    try:
        parsed_rate = Decimal(str(raw_rate)).quantize(FX_RATE_QUANTUM, rounding=ROUND_HALF_UP)
        parsed_date = date.fromisoformat(raw_date)
    except (InvalidOperation, ValueError) as exc:
        raise ServiceError(
            "EXCHANGE_RATE_UNAVAILABLE",
            "환율 기준일 또는 값을 해석할 수 없습니다. 환율을 직접 입력해 주세요.",
            True,
        ) from exc
    return ExchangeRateQuote(
        rate=parsed_rate,
        as_of=parsed_date,
        source="Frankfurter (ECB 기준 환율)",
    )


def cost_comparison(basis: PriceBasis, duration_ms: int, lineage: set[str]) -> CostComparison:
    result = CostComparison(
        currency=basis.currency, effective_date=basis.effective_date, source="job"
    )
    result.full = ((duration_ms + basis.unit_ms - 1) // basis.unit_ms) * basis.unit_price
    if {str(key) for key in basis.runs} != lineage:
        result.reason = "실행별 사용량 미확인"
        return result
    runs = list(basis.runs.values())
    if all(run.clova_units is not None for run in runs):
        result.clova = sum(run.clova_units for run in runs) * basis.unit_price
    if all(run.llm_amount is not None for run in runs):
        result.llm = sum(run.llm_amount for run in runs)
    if result.clova is None or result.llm is None:
        result.reason = "CLOVA 과금 사용량 미확인" if result.clova is None else "LLM 예상액 미확인"
        return result
    result.hybrid = result.clova + result.llm
    result.savings = result.full - result.hybrid
    if result.full:
        result.savings_ratio = float(result.savings / result.full)
    else:
        result.reason = "기준액 0"
    return result


def _lineage_rows(store, row, known_rows) -> list:
    rows, seen = [row], {row.job_id}
    while row.parent_job_id:
        if row.parent_job_id in seen:
            raise ServiceError("STORAGE_ERROR", "재개 작업 계보가 올바르지 않습니다.")
        parent_id = row.parent_job_id
        if parent_id not in known_rows:
            known_rows[parent_id] = store.get_job(parent_id)
        row = known_rows[parent_id]
        seen.add(row.job_id)
        rows.append(row)
    return rows


def _clova_charge(run: ClovaRun | None) -> tuple[bool, int | None]:
    if run is None:
        return False, 0
    if any(w.state in {"failed", "unconfirmed"} for w in run.windows) or (
        run.previous_attempts != len(run.request_durations(reused=True))
    ):
        return True, None
    return True, run.prior_units + run.new_units


_OFFLINE_REVIEW_COST_REASON = "음성 검수 모의 실행 · 외부 요청 0회"


def server_cost_comparison(
    pricing: ServerPricing, saved: PipelineResult, lineage_rows: list
) -> CostComparison:
    if saved.pipeline_mode == "mock":
        return CostComparison(reason="모의 작업 · 실제 외부 과금 없음", source="server")
    if saved.audio_review and saved.audio_review.profile.billing_policy == "simulated-no-charge":
        return CostComparison(reason=_OFFLINE_REVIEW_COST_REASON)
    ancestors = [row for row in lineage_rows if row.job_id != str(saved.job_id)]
    return _price_usage(
        pricing, saved.duration_ms, saved.cost, _clova_charge(saved.clova), ancestors
    )


def _ancestor_costs(ancestors):
    ancestor_costs = []
    history_error = None
    for row in ancestors:
        if row.cost_json:
            try:
                ancestor_costs.append(Cost.model_validate_json(row.cost_json))
            except ValidationError:
                history_error = "이전 실행 사용량 읽기 오류"

    return ancestor_costs, history_error


def _vertex_usage(costs, pricing, history_error=None) -> VertexUsageSummary:
    fields = ("prompt_tokens", "audio_tokens", "output_tokens", "thoughts_tokens")
    totals, reports = dict.fromkeys(fields, 0), dict.fromkeys(fields, 0)
    requests = unknown = incomplete = 0
    for cost in costs:
        if cost.llm_usage is None:
            continue
        for req in cost.llm_usage.requests:
            requests += 1
            unknown += req.http_status is None
            incomplete += (
                req.state != "response_received"
                or req.prompt_tokens is None
                or req.output_tokens is None
            )
            for key in fields:
                value = getattr(req, key)
                if value is not None:
                    totals[key] += value
                    reports[key] += 1
    summary = VertexUsageSummary(
        requests=requests,
        unknown_responses=unknown,
        incomplete_usage=incomplete,
        partial_token_fields=[key for key in fields if 0 < reports[key] < requests],
        **{key: totals[key] for key in fields if reports[key]},
    )
    if not summary.requests and not history_error:
        summary.amount = summary.known_amount = Decimal(0)
        return summary
    if (
        pricing
        and pricing.vertex_input_per_1m is not None
        and any(
            value is not None
            for value in (summary.prompt_tokens, summary.output_tokens, summary.thoughts_tokens)
        )
    ):
        # Vertex includes audio in promptTokenCount, and prices thoughts as output.
        summary.known_amount = (
            (summary.prompt_tokens or 0) * pricing.vertex_input_per_1m
            + ((summary.output_tokens or 0) + (summary.thoughts_tokens or 0))
            * pricing.vertex_output_per_1m
        ) / Decimal(1_000_000)
    confirmed = summary.requests - summary.incomplete_usage
    incomplete_reason = None
    if summary.incomplete_usage:
        incomplete_reason = (
            f"일부 응답 토큰 사용량 미확인 ({summary.requests}회 중 {confirmed}회만 확인)"
            if confirmed > 0
            else "LLM 토큰 사용량 미확인"
        )
    reasons = [
        history_error,
        incomplete_reason,
        "Vertex 토큰 단가 미설정" if not pricing or pricing.vertex_input_per_1m is None else None,
    ]
    summary.reason = " · ".join(filter(None, reasons)) or None
    if summary.reason is None:
        summary.amount = summary.known_amount
    return summary


def _price_usage(pricing, duration_ms, cost, clova_charge, ancestors) -> CostComparison:
    result = CostComparison(
        currency=pricing.currency,
        effective_date=pricing.effective_date,
        source="server",
    )
    full_units = (duration_ms + pricing.clova_unit_ms - 1) // pricing.clova_unit_ms
    result.full = full_units * pricing.clova_unit_price

    ancestor_costs, history_error = _ancestor_costs(ancestors)

    clova_reason = None
    has_run, units = clova_charge
    if not has_run and history_error:
        clova_reason = history_error
    elif not has_run and any(prior.estimated_billable_seconds for prior in ancestor_costs):
        clova_reason = "CLOVA 과금 사용량 미확인"
    elif units is None:
        clova_reason = "CLOVA 실패·미확정 시도 포함 · 과금 사용량 미확인"
    else:
        result.clova = units * pricing.clova_unit_price

    vertex = _vertex_usage([cost, *ancestor_costs], pricing, history_error)
    result.llm = vertex.amount
    llm_reason = vertex.reason

    if result.clova is None or result.llm is None:
        if (
            not history_error
            and result.clova is not None
            and result.llm is None
            and vertex.known_amount is not None
            and vertex.incomplete_usage > 0
        ):
            result.known_hybrid = result.clova + vertex.known_amount
        result.reason = clova_reason if result.clova is None else llm_reason
        return result

    result.hybrid = result.clova + result.llm
    result.savings = result.full - result.hybrid
    if result.full:
        result.savings_ratio = float(result.savings / result.full)
    else:
        result.reason = "기준액 0"
    return result


def read_evidence(path: Path, model, job_id: str, digest: str, missing: str):
    try:
        evidence = model.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        return None, missing
    except (OSError, ValidationError):
        return None, "보고서 읽기 또는 형식 오류"
    if str(evidence.job_id) != job_id or evidence.result_sha256 != digest:
        return None, "작업 또는 평가 결과 버전 불일치"
    return evidence, None


class _ResultClova(BaseModel):
    clova: ClovaRun | None = None


@lru_cache(maxsize=128)
def _stored_clova_charge(files, owner, path, size, digest):
    # Only keep the immutable billing totals of resumed/uncertain jobs, never their transcripts.
    manifest = JobFileRow(
        job_id=owner, role="result_json", relative_path=path, size_bytes=size, sha256=digest
    )
    record = _ResultClova.model_validate_json(files.read_verified(manifest))
    return _clova_charge(record.clova)


def _job_pricing(results, job_id, manifest):
    path = results.files.resolve(job_id, f"jobs/{job_id}/comparison-pricing.json")
    return read_evidence(path, PriceBasis, job_id, manifest.sha256, _MISSING_EVIDENCE)


def _job_cost(results, row, manifest, server_rates, known_rows, *, saved=None, evidence=None) -> CostComparison:
    job_id = row.job_id
    profile = ExecutionSettings.model_validate_json(row.settings_snapshot_json).audio_review_profile
    if profile and profile.billing_policy == "simulated-no-charge":
        return CostComparison(reason=_OFFLINE_REVIEW_COST_REASON)
    basis, reason = evidence or _job_pricing(results, job_id, manifest)
    if basis is not None:
        lineage = _lineage_rows(results.store, row, known_rows)
        return cost_comparison(basis, row.duration_ms, {run.job_id for run in lineage})
    if reason != _MISSING_EVIDENCE:
        return CostComparison(reason=reason)
    pricing, error = server_rates
    if pricing is None:
        return CostComparison(reason=error or "단가 미설정")
    if row.pipeline_mode == "mock":
        return CostComparison(reason="모의 작업 · 실제 외부 과금 없음", source="server")
    lineage = _lineage_rows(results.store, row, known_rows)
    if saved is not None or row.cost_json is None:
        return server_cost_comparison(pricing, saved or results.load(job_id), lineage)
    cost = Cost.model_validate_json(row.cost_json)
    seconds = cost.estimated_billable_seconds
    metrics = Metrics.model_validate_json(row.metrics_json) if row.metrics_json else None
    # A first run with no failed windows already has the rounded request units in SQLite.
    if (not row.parent_job_id and metrics is not None
            and not metrics.failed_window_count and seconds is not None):
        charge = (seconds > 0, seconds // (CLOVA_UNIT_MS // 1000))
    else:
        charge = _stored_clova_charge(
            results.files, manifest.source_job_id or job_id, manifest.relative_path,
            manifest.size_bytes, manifest.sha256,
        )
    return _price_usage(pricing, row.duration_ms, cost, charge, lineage[1:])


def job_cost_estimates(results, rows) -> dict[str, CostComparison]:
    completed = [row for row in rows if row.outcome in {"success", "partial_success"}]
    if not completed:
        return {}
    pricing = load_server_pricing(results.files.root)
    manifests = results.store.result_files([row.job_id for row in completed])
    known_rows = {row.job_id: row for row in rows}
    estimates = {}
    for row in completed:
        manifest = manifests.get(row.job_id)
        if manifest is not None:
            try:
                estimates[row.job_id] = _job_cost(results, row, manifest, pricing, known_rows)
                continue
            except (ServiceError, ValidationError):
                pass
        estimates[row.job_id] = CostComparison(reason="비용 자료 읽기 오류")
    return estimates


def compare(results, job_id: str) -> JobComparison:
    saved = results.load(job_id)
    manifest = results.store.file(job_id, "result_json")
    row = results.store.get_job(job_id)
    rates = load_server_pricing(results.files.root)
    known_rows = {}
    evidence = _job_pricing(results, job_id, manifest)
    cost = _job_cost(results, row, manifest, rates, known_rows, saved=saved, evidence=evidence)
    audio = None
    if saved.audio_review and saved.audio_review.profile.mode == "vertex_audio":
        lineage = _lineage_rows(results.store, row, known_rows)
        ancestors, error = _ancestor_costs(lineage[1:])
        pricing = rates[0] if cost.source == "server" else None
        current = _vertex_usage([saved.cost], pricing)
        cumulative = _vertex_usage([saved.cost, *ancestors], pricing, error)
        if cost.source == "job":
            # An explicit, digest-bound report prices runs independently of today's server rates.
            basis, _ = evidence
            run = basis.runs.get(saved.job_id)
            current.amount = current.known_amount = run.llm_amount if run else None
            amounts = [
                r.llm_amount
                for item in lineage
                if (r := basis.runs.get(UUID(item.job_id))) and r.llm_amount is not None
            ]
            cumulative.amount = cost.llm
            cumulative.known_amount = sum(amounts, Decimal(0)) if amounts else None
            current.reason = None if current.amount is not None else "작업별 Vertex 금액 미확인"
            cumulative.reason = None if cumulative.amount is not None else cost.reason
        timing = JobTimings.model_validate_json(row.timings_json) if row.timings_json else None
        audio = AudioComparison(
            current=current,
            cumulative=cumulative,
            reused_pieces=sum(u.stage == "audio_review" for u in timing.reused_units)
            if timing
            else None,
            reused_final=any(
                u.stage == "result_validation" and u.unit_id == "result"
                for u in timing.reused_units
            )
            if timing
            else None,
        )
    path = results.files.resolve(job_id, f"jobs/{job_id}/comparison-cer.json")
    report, reason = read_evidence(
        path, CerEvidence, job_id, manifest.sha256, "정답 평가 자료 없음 · CER 미측정"
    )
    quality = QualityComparison(reason=reason)
    if report:
        if report.reference_chars:
            quality.local_cer = report.local_errors / report.reference_chars
            quality.final_cer = report.final_errors / report.reference_chars
        else:
            quality.reason = "정규화된 정답 문자 수 0"
    if saved.audio_review and saved.audio_review.alignment is not None:
        changes = [
            ChangedSegment(segment_id=s.review_id, start_ms=s.start_ms, end_ms=s.end_ms,
                           local_text=s.local_text, text=s.text)
            for s in saved.audio_review.alignment.slots if s.text != s.local_text
        ]
    else:
        changes = [ChangedSegment.model_validate(s, from_attributes=True)
                   for s in saved.segments if s.text != s.local_text]
    return JobComparison(cost=cost, quality=quality, changes=changes, audio=audio)
