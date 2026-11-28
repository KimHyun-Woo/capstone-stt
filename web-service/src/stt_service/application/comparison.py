"""Read job-bound or server-configured comparison evidence without calling any engine."""
import math
import os
import tempfile
import time
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from stt_service.domain.clova import CLOVA_UNIT_MS
from stt_service.domain.models import ServiceError
from stt_service.domain.results import Cost, PipelineResult

Count = Annotated[int, Field(strict=True, ge=0, le=10**12)]
Amount = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=8)]
PositiveRate = Annotated[Decimal, Field(gt=0, max_digits=18, decimal_places=8)]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
LLM_AMOUNT_QUANTUM = Decimal("0.000001")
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
    rule: Literal["alnum-lower-local-alignment-v1"]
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


class JobComparison(BaseModel):
    cost: CostComparison
    quality: QualityComparison
    changes: list[ChangedSegment]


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


def _lineage_rows(store, job_id: str) -> list:
    rows, seen = [], set()
    current = job_id
    while current:
        if current in seen:
            raise ServiceError("STORAGE_ERROR", "재개 작업 계보가 올바르지 않습니다.")
        seen.add(current)
        row = store.get_job(current)
        rows.append(row)
        current = row.parent_job_id
    return rows


def server_cost_comparison(
    pricing: ServerPricing, saved: PipelineResult, lineage_rows: list
) -> CostComparison:
    if saved.pipeline_mode == "mock":
        return CostComparison(reason="모의 작업 · 실제 외부 과금 없음", source="server")

    result = CostComparison(
        currency=pricing.currency,
        effective_date=pricing.effective_date,
        source="server",
    )
    full_units = (saved.duration_ms + pricing.clova_unit_ms - 1) // pricing.clova_unit_ms
    result.full = full_units * pricing.clova_unit_price

    clova_reason: str | None = None
    if saved.clova is None:
        ancestor_clova = False
        for row in lineage_rows:
            if row.job_id == str(saved.job_id) or not row.cost_json:
                continue
            try:
                ancestor_cost = Cost.model_validate_json(row.cost_json)
            except ValidationError:
                clova_reason = "이전 실행 사용량 읽기 오류"
                break
            if ancestor_cost.estimated_billable_seconds:
                ancestor_clova = True
                break
        if clova_reason is None:
            if ancestor_clova:
                clova_reason = "CLOVA 과금 사용량 미확인"
            else:
                result.clova = Decimal(0)
    else:
        reused_attempts = sum(
            window.reused and window.attempt is not None for window in saved.clova.windows
        )
        has_uncertain_window = any(
            window.state in {"failed", "unconfirmed"} for window in saved.clova.windows
        )
        if has_uncertain_window or saved.clova.previous_attempts != reused_attempts:
            clova_reason = "CLOVA 실패·미확정 시도 포함 · 과금 사용량 미확인"
        else:
            clova_units = saved.clova.previous_attempts + saved.clova.new_attempts
            result.clova = clova_units * pricing.clova_unit_price

    llm_reason: str | None = None
    prompt_tokens = 0
    output_tokens = 0
    vertex_requests = 0
    for row in lineage_rows:
        if row.job_id == str(saved.job_id):
            row_cost = saved.cost
        elif row.cost_json:
            try:
                row_cost = Cost.model_validate_json(row.cost_json)
            except ValidationError:
                llm_reason = "이전 실행 사용량 읽기 오류"
                break
        else:
            continue
        usage = row_cost.llm_usage
        if usage is None:
            continue
        for req in usage.requests:
            vertex_requests += 1
            if req.state == "prepared" or req.prompt_tokens is None or req.output_tokens is None:
                llm_reason = "LLM 토큰 사용량 미확인"
                break
            prompt_tokens += req.prompt_tokens
            output_tokens += req.output_tokens + (req.thoughts_tokens or 0)
        if llm_reason is not None:
            break

    if llm_reason is None:
        if vertex_requests == 0:
            result.llm = Decimal(0)
        elif pricing.vertex_input_per_1m is None or pricing.vertex_output_per_1m is None:
            llm_reason = "Vertex 토큰 단가 미설정"
        else:
            raw_llm = (
                Decimal(prompt_tokens) * pricing.vertex_input_per_1m
                + Decimal(output_tokens) * pricing.vertex_output_per_1m
            ) / Decimal(1_000_000)
            result.llm = raw_llm.quantize(LLM_AMOUNT_QUANTUM, rounding=ROUND_HALF_UP)

    if result.clova is None or result.llm is None:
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


def compare(results, job_id: str) -> JobComparison:
    saved = results.load(job_id)
    digest = results.store.file(job_id, "result_json").sha256

    def evidence(name, model, missing):
        path = results.files.resolve(job_id, f"jobs/{job_id}/{name}.json")
        return read_evidence(path, model, job_id, digest, missing)

    basis, reason = evidence("comparison-pricing", PriceBasis, _MISSING_EVIDENCE)
    if basis is not None:
        lineage_rows = _lineage_rows(results.store, job_id)
        cost = cost_comparison(basis, saved.duration_ms, {row.job_id for row in lineage_rows})
    elif reason != _MISSING_EVIDENCE:
        cost = CostComparison(reason=reason)
    else:
        server_pricing, server_reason = load_server_pricing(results.files.root)
        if server_pricing is not None:
            lineage_rows = _lineage_rows(results.store, job_id)
            cost = server_cost_comparison(server_pricing, saved, lineage_rows)
        else:
            cost = CostComparison(reason=server_reason or "단가 미설정")
    report, reason = evidence("comparison-cer", CerEvidence, "정답 평가 자료 없음 · CER 미측정")
    quality = QualityComparison(reason=reason)
    if report:
        if report.reference_chars:
            quality.local_cer = report.local_errors / report.reference_chars
            quality.final_cer = report.final_errors / report.reference_chars
        else:
            quality.reason = "정규화된 정답 문자 수 0"
    return JobComparison(cost=cost, quality=quality, changes=[
        ChangedSegment.model_validate(s, from_attributes=True)
        for s in saved.segments if s.text != s.local_text
    ])
