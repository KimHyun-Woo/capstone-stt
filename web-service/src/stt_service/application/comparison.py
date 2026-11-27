"""Read optional, job-bound comparison evidence without calling any engine."""
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from stt_service.domain.models import ServiceError

Count = Annotated[int, Field(strict=True, ge=0, le=10**12)]
Amount = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=8)]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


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


def cost_comparison(basis: PriceBasis, duration_ms: int, lineage: set[str]) -> CostComparison:
    result = CostComparison(currency=basis.currency, effective_date=basis.effective_date)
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

    basis, reason = evidence("comparison-pricing", PriceBasis, "단가 미설정")
    cost = CostComparison(reason=reason)
    if basis:
        lineage = set()
        current = job_id
        while current:
            if current in lineage:
                raise ServiceError("STORAGE_ERROR", "재개 작업 계보가 올바르지 않습니다.")
            lineage.add(current)
            current = results.store.get_job(current).parent_job_id
        cost = cost_comparison(basis, saved.duration_ms, lineage)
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
