import json
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from sqlmodel import Session

from stt_service.adapters.db.models import JobRow
from stt_service.adapters.db.store import Store
from stt_service.adapters.files import ManagedFiles
from stt_service.application.comparison import (
    ExchangeRateQuote,
    PriceBasis,
    ServerPricing,
    cost_comparison,
    fetch_usd_krw_rate,
    server_cost_comparison,
)
from stt_service.comparison_cer import build_report
from stt_service.domain.clova import ClovaAttempt, ClovaRun, ClovaTarget, ClovaWindow
from stt_service.domain.llm import (
    ExternalLlmUsage,
    ExternalRequestUsage,
    RiskAssessment,
    RiskRun,
)
from stt_service.domain.models import ErrorInfo, ExecutionSettings, ServiceError
from stt_service.domain.results import (
    Confidence,
    Cost,
    Metrics,
    PipelineResult,
    ResidentProvenance,
    Review,
    Segment,
    clova_metrics,
)
from stt_service.domain.transcription import (
    Transcript,
    TranscriptSegment,
    TranscriptToken,
    TranscriptWord,
)
from stt_service.worker import Worker


def _local_hybrid_result(
    job_id,
    *,
    duration_ms: int = 38_911,
    llm_requests: list[ExternalRequestUsage] | None = None,
    clova_windows: list[ClovaWindow] | None = None,
    previous_attempts: int = 0,
) -> PipelineResult:
    transcript = Transcript(
        segments=[
            TranscriptSegment(
                segment_id=1,
                tokens=[
                    TranscriptToken(token_id=1, nll=0.5),
                    TranscriptToken(token_id=2, nll=0.5),
                ],
                words=[
                    TranscriptWord(
                        text="원본", start_sec=0.0, end_sec=7.5, token_indices=[0], nll=0.5
                    ),
                    TranscriptWord(
                        text="문장", start_sec=7.5, end_sec=15.0, token_indices=[1], nll=0.5
                    ),
                ],
            )
        ]
    )
    provenance = ResidentProvenance(
        request_id=uuid4(),
        engine_revision="a" * 64,
        source_duration_ms=duration_ms,
        normalized_duration_ms=duration_ms,
        normalized_sample_count=duration_ms * 16,
        transcript=transcript,
    )
    llm_run = None
    cost = Cost(kind="unavailable", estimated_billable_seconds=0)
    if llm_requests is not None:
        usage = ExternalLlmUsage(model="gemini-2.5-flash", requests=llm_requests)
        llm_run = RiskRun(
            provider="vertex_gemini",
            model="gemini-2.5-flash",
            profile_revision="b" * 64,
            request_count=len(llm_requests),
            external_usage=usage,
        )
        cost = Cost.for_external_usage(usage)

    clova_run = None
    seg_source = "local"
    seg_text = "원본 문장"
    seg_retranscribed = None
    seg_error = None
    outcome = "success"
    if clova_windows is not None:
        clova_run = ClovaRun(
            connection_version=uuid4(),
            allowed_units=max(1, previous_attempts + len(clova_windows)),
            previous_attempts=previous_attempts,
            windows=clova_windows,
        )
        cost = cost.with_clova(clova_run)
        first = clova_windows[0]
        if first.state == "replaced":
            seg_source = "retranscribed"
            seg_text = first.retranscribed_text
            seg_retranscribed = first.retranscribed_text
        elif first.error is not None:
            seg_source = "retranscription_failed"
            seg_error = first.error
        if any(w.state not in {"replaced", "empty"} for w in clova_windows):
            outcome = "partial_success"

    version = "web-result-0.6" if clova_run else "web-result-0.3" if llm_run else "web-result-0.2"
    return PipelineResult(
        schema_version=version,
        job_id=job_id,
        pipeline_mode="local",
        settings_revision=1,
        duration_ms=duration_ms,
        outcome=outcome,
        producer="resident-local-pipeline-v1",
        local_engine=provenance,
        segments=[
            Segment(
                segment_id="1",
                start_ms=0,
                end_ms=15_000,
                original_text="원본 문장",
                local_text="원본 문장",
                retranscribed_text=seg_retranscribed,
                text=seg_text,
                source=seg_source,
                confidence=Confidence(
                    kind="whisper_mean_token_nll", value=0.5, higher_is_better=False
                ),
                error=seg_error,
                review=Review(required=False, reasons=[]),
                llm_assessment=RiskAssessment(segment_id="1", spans=[]) if llm_run else None,
            )
        ],
        windows=[],
        metrics=(
            clova_metrics(clova_run, duration_ms)
            if clova_run
            else Metrics(retranscription_ratio=0, successful_retranscription_ratio=0)
        ),
        cost=cost,
        llm=llm_run,
        clova=clova_run,
    )


def _seed_local_job(config, result: PipelineResult, *, parent_job_id: str | None = None) -> str:
    store = Store(config.data_dir)
    store.initialize()
    try:
        files = ManagedFiles(config.data_dir)
        job_id = str(result.job_id)
        (config.data_dir / "jobs" / job_id).mkdir(parents=True, exist_ok=True)
        published = files.publish(result)
        with Session(store.engine) as session:
            session.add(
                JobRow(
                    job_id=job_id,
                    original_filename="c0006.wav",
                    size_bytes=1024,
                    sha256="c" * 64,
                    format_name="wav",
                    duration_ms=result.duration_ms,
                    status="completed",
                    outcome=result.outcome,
                    progress_percent=100.0,
                    pipeline_mode="local",
                    settings_revision=result.settings_revision,
                    settings_snapshot_json=ExecutionSettings(
                        pipeline_mode="local",
                        local_stt_provider="resident",
                        local_engine_revision="a" * 64,
                        cloud_stt_provider="none",
                        billing_policy_version="no-external-v1",
                    ).model_dump_json(),
                    created_at="2026-11-28T00:00:00+00:00",
                    completed_at="2026-11-28T00:00:10+00:00",
                    metrics_json=result.metrics.model_dump_json(),
                    cost_json=result.cost.model_dump_json(),
                    parent_job_id=parent_job_id,
                    root_job_id=parent_job_id or job_id,
                )
            )
            session.flush()
            for file_row in published:
                session.add(file_row)
            session.commit()
        return job_id
    finally:
        store.close()


def test_paired_evidence_and_independent_fallback(client, config):
    job = client.post("/v1/jobs", files={"file": ("sample.wav", b"sample")}).json()["job_id"]
    path = f"/v1/jobs/{job}/comparison"
    assert client.get(path).status_code == 409
    with Worker(config) as worker:
        assert worker.run_once()
    directory = config.data_dir / "jobs" / job
    initial = client.get(path).json()
    assert initial["cost"]["savings"] is None
    assert initial["quality"]["local_cer"] is None
    segments = client.get(f"/v1/jobs/{job}/segments").json()["segments"]
    assert [s["segment_id"] for s in initial["changes"]] == [
        s["segment_id"] for s in segments if s["local_text"] != s["text"]
    ]
    reference = config.data_dir / "reference.txt"
    reference.write_text("".join(s["local_text"] for s in segments), encoding="utf8")
    report = build_report(directory / "result.json", reference)
    target = directory / "comparison-cer.json"
    target.write_text(report.model_dump_json(), encoding="utf8")
    assert client.get(path).json()["quality"]["local_cer"] == 0
    basis = {"job_id": job, "result_sha256": report.result_sha256, "currency": "KRW",
             "effective_date": "2026-11-28", "unit_ms": 250, "unit_price": 250,
             "runs": {job: {"clova_units": 1, "llm_amount": 50}}}
    (directory / "comparison-pricing.json").write_text(json.dumps(basis), encoding="utf8")
    data = client.get(path).json()
    assert float(data["cost"]["savings"]) == 700 and data["cost"]["savings_ratio"] == 0.7
    assert data["cost"]["source"] == "job"
    target.write_text(report.model_copy(update={"result_sha256": "0"*64}).model_dump_json())
    data = client.get(path).json()
    assert data["cost"]["savings_ratio"] == 0.7 and data["quality"]["local_cer"] is None
    target.write_text(report.model_copy(update={"reference_chars": 10, "final_errors": 12}).model_dump_json())
    assert client.get(path).json()["quality"]["final_cer"] == 1.2
    reference.write_text("...!", encoding="utf8")
    target.write_text(build_report(directory / "result.json", reference).model_dump_json())
    assert client.get(path).json()["quality"]["reason"] == "정규화된 정답 문자 수 0"


def test_resume_usage_and_unknown_or_zero_baseline():
    parent, child = uuid4(), uuid4()
    basis = PriceBasis.model_validate({
        "job_id": child, "result_sha256": "1"*64, "currency": "KRW", "effective_date": "2026-11-28",
        "unit_ms": 1000, "unit_price": 100,
        "runs": {child: {"clova_units": 0, "llm_amount": 20}},
    })
    ids = {str(parent), str(child)}
    assert cost_comparison(basis, 1000, ids).hybrid is None
    basis.runs[parent] = basis.runs[child].model_copy(update={"clova_units": 1, "llm_amount": 0})
    assert cost_comparison(basis, 1000, ids).savings == -20
    basis.runs[child].llm_amount = None
    assert cost_comparison(basis, 1000, ids).savings_ratio is None
    basis.runs[child].llm_amount = 20
    basis.unit_price = 0
    result = cost_comparison(basis, 1000, ids)
    assert result.savings == -20 and result.savings_ratio is None


def test_server_pricing_crud_and_validation(client, config):
    initial = client.get("/v1/admin/settings/pricing")
    assert initial.status_code == 200
    assert initial.json() == {"configured": False, "pricing": None, "error": None}

    # Partial Vertex rates must be rejected.
    bad_partial = client.put(
        "/v1/admin/settings/pricing",
        json={
            "currency": "KRW",
            "effective_date": "2026-11-28",
            "clova_unit_price": "20",
            "vertex_input_per_1m": "430",
        },
    )
    assert bad_partial.status_code == 422

    # Non-15s clova_unit_ms must be rejected.
    bad_unit = client.put(
        "/v1/admin/settings/pricing",
        json={
            "currency": "KRW",
            "effective_date": "2026-11-28",
            "clova_unit_ms": 10000,
            "clova_unit_price": "20",
        },
    )
    assert bad_unit.status_code == 422

    saved = client.put(
        "/v1/admin/settings/pricing",
        json={
            "currency": "KRW",
            "effective_date": "2026-11-28",
            "clova_unit_price": "20",
            "vertex_input_per_1m": "430",
            "vertex_output_per_1m": "3600",
        },
    )
    assert saved.status_code == 200
    body = saved.json()
    assert body["configured"] is True
    assert Decimal(body["pricing"]["clova_unit_price"]) == Decimal("20")
    assert (config.data_dir / "pricing.json").is_file()

    reloaded = client.get("/v1/admin/settings/pricing").json()
    assert reloaded == body

    # Corrupt file reports error cleanly instead of 500.
    (config.data_dir / "pricing.json").write_text("{not-json", encoding="utf-8")
    corrupt = client.get("/v1/admin/settings/pricing")
    assert corrupt.status_code == 200
    assert corrupt.json()["configured"] is False
    assert corrupt.json()["error"] == "서버 단가 설정 형식 오류"

    cleared = client.delete("/v1/admin/settings/pricing")
    assert cleared.status_code == 200
    assert cleared.json() == {"configured": False, "pricing": None, "error": None}
    assert not (config.data_dir / "pricing.json").exists()


def test_server_pricing_auto_calculates_local_hybrid_and_precedence(client, config):
    target = ClovaTarget(window_id="w0001", segment_id="1", start_ms=0, end_ms=15_000)
    window = ClovaWindow(
        target=target,
        state="replaced",
        attempt=ClovaAttempt(target=target, audio_sha256="d" * 64),
        http_status=200,
        retranscribed_text="교정 문장",
    )
    result = _local_hybrid_result(
        uuid4(),
        duration_ms=38_911,
        llm_requests=[
            ExternalRequestUsage(
                attempt=1,
                state="response_received",
                http_status=200,
                prompt_tokens=1080,
                output_tokens=3911,
                thoughts_tokens=278,
                total_tokens=5269,
            )
        ],
        clova_windows=[window],
    )
    job_id = _seed_local_job(config, result)
    path = f"/v1/jobs/{job_id}/comparison"

    # Without server pricing, stays "단가 미설정".
    assert client.get(path).json()["cost"]["reason"] == "단가 미설정"

    # Configure server pricing (KRW: CLOVA 20/15s, Vertex 430 in / 3600 out+thoughts per 1M).
    assert client.put(
        "/v1/admin/settings/pricing",
        json={
            "currency": "KRW",
            "effective_date": "2026-11-28",
            "clova_unit_price": "20",
            "vertex_input_per_1m": "430",
            "vertex_output_per_1m": "3600",
        },
    ).status_code == 200

    auto = client.get(path).json()["cost"]
    assert auto["source"] == "server"
    assert auto["currency"] == "KRW"
    assert auto["effective_date"] == "2026-11-28"
    assert Decimal(auto["full"]) == Decimal("60")
    assert Decimal(auto["clova"]) == Decimal("20")
    # (1080 * 430 + (3911 + 278) * 3600) / 1_000_000 = 15.544800
    assert Decimal(auto["llm"]) == Decimal("15.544800")
    assert Decimal(auto["hybrid"]) == Decimal("35.544800")
    assert Decimal(auto["savings"]) == Decimal("24.455200")
    assert auto["reason"] is None
    job_url = f"/v1/jobs/{job_id}"
    assert client.get(job_url).json()["estimated_cost"] == auto
    assert client.get("/v1/jobs").json()["items"][0]["estimated_cost"] == auto

    # Mock jobs do not receive fabricated real-money savings from server pricing.
    mock_job = client.post("/v1/jobs", files={"file": ("sample.wav", b"sample")}).json()["job_id"]
    with Worker(config) as worker:
        assert worker.run_once()
    mock_cost = client.get(f"/v1/jobs/{mock_job}/comparison").json()["cost"]
    assert mock_cost["savings"] is None
    assert mock_cost["reason"] == "모의 작업 · 실제 외부 과금 없음"

    # Per-job comparison-pricing.json takes precedence over server pricing.
    store = Store(config.data_dir)
    try:
        digest = store.file(job_id, "result_json").sha256
    finally:
        store.close()
    per_job_path = config.data_dir / "jobs" / job_id / "comparison-pricing.json"
    per_job_path.write_text(
        json.dumps(
            {
                "job_id": job_id,
                "result_sha256": digest,
                "currency": "KRW",
                "effective_date": "2026-11-28",
                "unit_ms": 15000,
                "unit_price": "100",
                "runs": {job_id: {"clova_units": 1, "llm_amount": "5"}},
            }
        ),
        encoding="utf-8",
    )
    override = client.get(path).json()["cost"]
    assert override["source"] == "job"
    assert Decimal(override["full"]) == Decimal("300")
    assert Decimal(override["savings"]) == Decimal("195")
    assert client.get(job_url).json()["estimated_cost"] == override

    # Corrupt per-job file reports its error instead of silently falling back to server pricing.
    per_job_path.write_text("{bad", encoding="utf-8")
    broken = client.get(path).json()["cost"]
    assert broken["savings"] is None
    assert broken["reason"] == "보고서 읽기 또는 형식 오류"
    assert client.get(job_url).json()["estimated_cost"] == broken


def test_resumed_uncertain_charge_is_consistent_on_every_surface(client, config):
    parent = _seed_local_job(config, _local_hybrid_result(uuid4()))
    target = ClovaTarget(window_id="w0001", segment_id="1", start_ms=0, end_ms=15_000)
    window = ClovaWindow(
        target=target, state="unconfirmed", reused=True,
        attempt=ClovaAttempt(target=target, audio_sha256="d" * 64),
        error=ErrorInfo(code="PROVIDER_TIMEOUT", message="응답 미확정", retryable=False),
    )
    child = _seed_local_job(config, _local_hybrid_result(
        uuid4(), clova_windows=[window], previous_attempts=1
    ), parent_job_id=parent)
    response = client.put("/v1/admin/settings/pricing", json={
        "currency": "KRW", "effective_date": "2026-12-03", "clova_unit_price": "5"
    })
    assert response.is_success
    jobs = client.get("/v1/jobs").json()["items"]
    estimates = {job["job_id"]: job["estimated_cost"] for job in jobs}
    assert Decimal(estimates[parent]["hybrid"]) == 0
    child_url = f"/v1/jobs/{child}"
    assert estimates[child] == client.get(child_url).json()["estimated_cost"]
    assert estimates[child] == client.get(child_url + "/comparison").json()["cost"]
    assert estimates[child]["hybrid"] is None
    assert "미확정" in estimates[child]["reason"]


def test_server_cost_comparison_edge_cases_and_resume_lineage():
    pricing = ServerPricing(
        currency="KRW",
        effective_date=date(2026, 11, 28),
        clova_unit_price=Decimal("20"),
        vertex_input_per_1m=Decimal("1000"),
        vertex_output_per_1m=Decimal("2000"),
    )
    pricing_clova_only = ServerPricing(
        currency="KRW",
        effective_date=date(2026, 11, 28),
        clova_unit_price=Decimal("20"),
    )

    # 1. Local-only job (no Vertex, no CLOVA) works even without Vertex rates.
    local_only = _local_hybrid_result(uuid4(), duration_ms=30_000)
    res_local = server_cost_comparison(
        pricing_clova_only, local_only, [SimpleNamespace(job_id=str(local_only.job_id), cost_json=None)]
    )
    assert res_local.full == Decimal("40")
    assert res_local.clova == Decimal("0")
    assert res_local.llm == Decimal("0")
    assert res_local.savings == Decimal("40")
    assert res_local.savings_ratio == 1.0

    # 2. Vertex used, but Vertex rates omitted -> honest reason, CLOVA still shown.
    target = ClovaTarget(window_id="w0001", segment_id="1", start_ms=0, end_ms=15_000)
    ok_window = ClovaWindow(
        target=target,
        state="replaced",
        attempt=ClovaAttempt(target=target, audio_sha256="d" * 64),
        http_status=200,
        retranscribed_text="교정 문장",
    )
    with_vertex = _local_hybrid_result(
        uuid4(),
        duration_ms=30_000,
        llm_requests=[
            ExternalRequestUsage(
                attempt=1,
                state="response_received",
                http_status=200,
                prompt_tokens=1000,
                output_tokens=2000,
                thoughts_tokens=500,
            )
        ],
        clova_windows=[ok_window],
    )
    res_no_rate = server_cost_comparison(
        pricing_clova_only, with_vertex, [SimpleNamespace(job_id=str(with_vertex.job_id), cost_json=None)]
    )
    assert res_no_rate.clova == Decimal("20")
    assert res_no_rate.llm is None
    assert res_no_rate.savings is None
    assert res_no_rate.reason == "Vertex 토큰 단가 미설정"

    # 3. Missing Vertex token counts -> LLM unknown (full vs partial).
    missing_tokens = _local_hybrid_result(
        uuid4(),
        duration_ms=30_000,
        llm_requests=[
            ExternalRequestUsage(attempt=1, state="response_received", http_status=200)
        ],
    )
    res_missing = server_cost_comparison(
        pricing, missing_tokens, [SimpleNamespace(job_id=str(missing_tokens.job_id), cost_json=None)]
    )
    assert res_missing.llm is None
    assert res_missing.known_hybrid is None
    assert res_missing.reason == "LLM 토큰 사용량 미확인"

    partial_tokens = _local_hybrid_result(
        uuid4(),
        duration_ms=30_000,
        llm_requests=[
            ExternalRequestUsage(
                attempt=1,
                state="response_received",
                http_status=200,
                prompt_tokens=1000,
                output_tokens=2000,
            ),
            ExternalRequestUsage(attempt=2, state="response_received", http_status=200),
        ],
    )
    res_partial = server_cost_comparison(
        pricing, partial_tokens, [SimpleNamespace(job_id=str(partial_tokens.job_id), cost_json=None)]
    )
    assert res_partial.llm is None
    assert res_partial.known_hybrid == Decimal("5")
    assert res_partial.reason == "일부 응답 토큰 사용량 미확인 (2회 중 1회만 확인)"

    res_corrupt_ancestor = server_cost_comparison(
        pricing,
        partial_tokens,
        [
            SimpleNamespace(job_id=str(partial_tokens.job_id), cost_json=None),
            SimpleNamespace(job_id=str(uuid4()), cost_json="{corrupt"),
        ],
    )
    assert res_corrupt_ancestor.llm is None
    assert res_corrupt_ancestor.known_hybrid is None
    assert "이전 실행 사용량 읽기 오류" in (res_corrupt_ancestor.reason or "")

    # 4. Unconfirmed CLOVA attempt -> CLOVA unknown.
    unconfirmed = ClovaWindow(
        target=target,
        state="unconfirmed",
        attempt=ClovaAttempt(target=target, audio_sha256="d" * 64),
        error=ErrorInfo(code="PROVIDER_TIMEOUT", message="응답 미확정", retryable=False),
    )
    res_unconfirmed = server_cost_comparison(
        pricing,
        _local_hybrid_result(uuid4(), duration_ms=30_000, clova_windows=[unconfirmed]),
        [],
    )
    assert res_unconfirmed.clova is None
    assert res_unconfirmed.reason == "CLOVA 실패·미확정 시도 포함 · 과금 사용량 미확인"

    # 5. Resume lineage: parent made Vertex req 1 + CLOVA window 1; child reused CLOVA window 1
    #    (previous_attempts=1, new_attempts=0) and made Vertex req 2 -> zero double-counting.
    parent_id, child_id = uuid4(), uuid4()
    parent_cost = Cost.for_external_usage(
        ExternalLlmUsage(
            model="gemini-2.5-flash",
            requests=[
                ExternalRequestUsage(
                    attempt=1,
                    state="response_received",
                    http_status=200,
                    prompt_tokens=1000,
                    output_tokens=2000,
                    thoughts_tokens=500,
                )
            ],
        )
    )
    reused_window = ok_window.model_copy(update={"reused": True})
    child_result = _local_hybrid_result(
        child_id,
        duration_ms=30_000,
        llm_requests=[
            ExternalRequestUsage(
                attempt=1,
                state="response_received",
                http_status=200,
                prompt_tokens=500,
                output_tokens=1000,
                thoughts_tokens=0,
            )
        ],
        clova_windows=[reused_window],
        previous_attempts=1,
    )
    res_lineage = server_cost_comparison(
        pricing,
        child_result,
        [
            SimpleNamespace(job_id=str(child_id), cost_json=child_result.cost.model_dump_json()),
            SimpleNamespace(job_id=str(parent_id), cost_json=parent_cost.model_dump_json()),
        ],
    )
    assert res_lineage.clova == Decimal("20")  # 1 unit total, not 2!
    # Total prompt = 1500, total output+thoughts = 3500 -> (1500*1000 + 3500*2000)/1_000_000 = 8.500000
    assert res_lineage.llm == Decimal("8.500000")
    assert res_lineage.hybrid == Decimal("28.500000")
    assert res_lineage.savings == Decimal("11.500000")


def test_server_pricing_usd_to_krw_conversion_and_validation(client, config):
    # USD->KRW fields require KRW currency.
    wrong_currency = client.put(
        "/v1/admin/settings/pricing",
        json={
            "currency": "USD",
            "effective_date": "2026-11-28",
            "clova_unit_price": "0.01",
            "vertex_input_usd_per_1m": "0.75",
            "vertex_output_usd_per_1m": "3.75",
            "usd_krw_rate": "1400",
        },
    )
    assert wrong_currency.status_code == 422

    # Missing exchange rate when USD rates are provided must be rejected.
    missing_fx = client.put(
        "/v1/admin/settings/pricing",
        json={
            "currency": "KRW",
            "effective_date": "2026-11-28",
            "clova_unit_price": "5",
            "vertex_input_usd_per_1m": "0.75",
            "vertex_output_usd_per_1m": "3.75",
        },
    )
    assert missing_fx.status_code == 422

    # Valid KRW + Vertex USD rates + FX rate converts automatically and persists metadata.
    saved = client.put(
        "/v1/admin/settings/pricing",
        json={
            "currency": "KRW",
            "effective_date": "2026-11-28",
            "clova_unit_price": "5",
            "vertex_input_usd_per_1m": "0.75",
            "vertex_output_usd_per_1m": "3.75",
            "usd_krw_rate": "1400",
        },
    )
    assert saved.status_code == 200
    pricing = saved.json()["pricing"]
    assert Decimal(pricing["vertex_input_per_1m"]) == Decimal("1050.0000")
    assert Decimal(pricing["vertex_output_per_1m"]) == Decimal("5250.0000")
    assert Decimal(pricing["vertex_input_usd_per_1m"]) == Decimal("0.75")
    assert Decimal(pricing["vertex_output_usd_per_1m"]) == Decimal("3.75")
    assert Decimal(pricing["usd_krw_rate"]) == Decimal("1400")

    reloaded = client.get("/v1/admin/settings/pricing").json()
    assert reloaded["pricing"] == pricing

    # Verify cost comparison uses the exact converted KRW rates on a local hybrid job.
    target = ClovaTarget(window_id="w0001", segment_id="1", start_ms=0, end_ms=15_000)
    window = ClovaWindow(
        target=target,
        state="replaced",
        attempt=ClovaAttempt(target=target, audio_sha256="d" * 64),
        http_status=200,
        retranscribed_text="교정 문장",
    )
    job_id = _seed_local_job(
        config,
        _local_hybrid_result(
            uuid4(),
            duration_ms=38_911,
            llm_requests=[
                ExternalRequestUsage(
                    attempt=1,
                    state="response_received",
                    http_status=200,
                    prompt_tokens=1000,
                    output_tokens=1000,
                    thoughts_tokens=0,
                )
            ],
            clova_windows=[window],
        ),
    )
    cost = client.get(f"/v1/jobs/{job_id}/comparison").json()["cost"]
    # Full = 3 * 5 = 15 KRW; CLOVA = 1 * 5 = 5 KRW; LLM = (1000*1050 + 1000*5250)/1M = 6.300000 KRW
    assert Decimal(cost["full"]) == Decimal("15")
    assert Decimal(cost["clova"]) == Decimal("5")
    assert Decimal(cost["llm"]) == Decimal("6.300000")
    assert Decimal(cost["hybrid"]) == Decimal("11.300000")
    assert Decimal(cost["savings"]) == Decimal("3.700000")


def test_exchange_rate_fetch_and_endpoint(client, monkeypatch):
    ok_transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={"base": "USD", "date": "2026-11-27", "rates": {"KRW": 1395.526}},
        )
    )
    quote = fetch_usd_krw_rate(transport=ok_transport)
    assert quote.base == "USD"
    assert quote.quote == "KRW"
    assert quote.rate == Decimal("1395.53")
    assert quote.as_of == date(2026, 11, 27)

    for bad_response in (
        httpx.Response(502, text="bad gateway"),
        httpx.Response(200, json={"base": "EUR", "date": "2026-11-27", "rates": {"KRW": 1500}}),
        httpx.Response(200, json={"base": "USD", "date": "2026-11-27", "rates": {"KRW": -10}}),
        httpx.Response(200, json={"base": "USD", "date": "not-a-date", "rates": {"KRW": 1400}}),
    ):
        with pytest.raises(ServiceError) as exc_info:
            fetch_usd_krw_rate(transport=httpx.MockTransport(lambda _req, resp=bad_response: resp))
        assert exc_info.value.info.code == "EXCHANGE_RATE_UNAVAILABLE"

    monkeypatch.setattr(
        "stt_service.api.settings.fetch_usd_krw_rate",
        lambda: ExchangeRateQuote(
            rate=Decimal("1395.50"),
            as_of=date(2026, 11, 27),
            source="Frankfurter (ECB 기준 환율)",
        ),
    )
    resp = client.get("/v1/admin/settings/pricing/exchange-rate")
    assert resp.status_code == 200
    assert Decimal(resp.json()["rate"]) == Decimal("1395.50")

    def fail_rate():
        raise ServiceError("EXCHANGE_RATE_UNAVAILABLE", "오프라인", True)

    monkeypatch.setattr("stt_service.api.settings.fetch_usd_krw_rate", fail_rate)
    err_resp = client.get("/v1/admin/settings/pricing/exchange-rate")
    assert err_resp.status_code == 503
    assert err_resp.json()["error"]["code"] == "EXCHANGE_RATE_UNAVAILABLE"


def test_whole_transcript_cer_avoids_boundary_drift_and_keeps_v1_compat(tmp_path):
    from stt_service.application.comparison import CerEvidence
    from stt_service.comparison_cer import exact_edit_distance
    from stt_service.hybrid_eval import edit_distance

    for a, b in (
        ("", ""),
        ("abc", ""),
        ("", "한글"),
        ("kitten", "sitting"),
        ("해방견교과서", "해방전교과서"),
        ("가나다라마바사" * 15, "가다라마바아자" * 14),
    ):
        assert exact_edit_distance(a, b) == edit_distance(a, b)

    from stt_service.domain.results import TimelinePiece, Window

    drifted = PipelineResult(
        schema_version="web-result-0.1",
        job_id=uuid4(),
        pipeline_mode="mock",
        settings_revision=1,
        duration_ms=30_000,
        outcome="success",
        segments=[
            Segment(
                segment_id="1",
                start_ms=0,
                end_ms=15_000,
                original_text="안녕",
                local_text="안녕",
                retranscribed_text="안녕하세요",
                text="안녕하세요",
                source="retranscribed",
                confidence=Confidence(kind="mock_score", value=0.5, higher_is_better=True),
                error=None,
                review=Review(required=False, reasons=[]),
            ),
            Segment(
                segment_id="2",
                start_ms=15_000,
                end_ms=30_000,
                original_text="하세요 참외로",
                local_text="하세요 참외로",
                retranscribed_text="참회록",
                text="참회록",
                source="retranscribed",
                confidence=Confidence(kind="mock_score", value=0.5, higher_is_better=True),
                error=None,
                review=Review(required=False, reasons=[]),
            ),
        ],
        windows=[
            Window(
                window_id="w1",
                target_segment_ids=["1"],
                clip_duration_ms=15_000,
                timeline=[
                    TimelinePiece(
                        segment_id="1",
                        clip_start_ms=0,
                        clip_end_ms=15_000,
                        source_start_ms=0,
                        source_end_ms=15_000,
                    )
                ],
                status="success",
                error=None,
            ),
            Window(
                window_id="w2",
                target_segment_ids=["2"],
                clip_duration_ms=15_000,
                timeline=[
                    TimelinePiece(
                        segment_id="2",
                        clip_start_ms=0,
                        clip_end_ms=15_000,
                        source_start_ms=15_000,
                        source_end_ms=30_000,
                    )
                ],
                status="success",
                error=None,
            ),
        ],
        metrics=Metrics(
            attempted_window_count=2,
            failed_window_count=0,
            retranscription_ratio=1.0,
            successful_retranscription_ratio=1.0,
        ),
        cost=Cost(kind="mock", estimated_billable_seconds=30),
    )
    result_path = tmp_path / "result.json"
    result_path.write_text(drifted.model_dump_json(), encoding="utf-8")
    ref_path = tmp_path / "ref.txt"
    ref_path.write_text("안녕하세요 참회록", encoding="utf-8")

    report = build_report(result_path, ref_path)
    assert report.rule == "alnum-lower-whole-transcript-v2"
    assert report.reference_chars == 8
    assert report.local_errors == 2  # 참외로 -> 참회록
    assert report.final_errors == 0  # Boundary shift restored with zero false penalty!

    # Legacy v1 CER evidence files remain readable.
    legacy = CerEvidence.model_validate(
        report.model_dump() | {"rule": "alnum-lower-local-alignment-v1"}
    )
    assert legacy.rule == "alnum-lower-local-alignment-v1"
