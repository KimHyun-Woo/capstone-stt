import json
from uuid import uuid4

from stt_service.application.comparison import PriceBasis, cost_comparison
from stt_service.comparison_cer import build_report
from stt_service.worker import Worker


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
