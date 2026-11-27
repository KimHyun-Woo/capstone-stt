import json
from copy import deepcopy

import pytest
from conftest import StubInspector
from playwright.sync_api import expect
from pydantic import ValidationError
from test_browser import browser as browser_fixture
from test_browser import web as web_fixture
from test_llm import baseline, select, selected_client
from test_local_v1 import profile
from test_media_integration import FFPROBE

from stt_service.adapters.engines.local import ConfiguredPipeline
from stt_service.config import RuntimeConfig
from stt_service.domain.quality import QualityReport
from stt_service.domain.results import PipelineResult
from stt_service.worker import Worker

browser = browser_fixture
web = web_fixture

MEASURED = {
    "key": "synthetic_zero",
    "label": "검증 지표",
    "unit": "%",
    "status": "measured",
    "value": 0,
    "judgment": "예시 판정",
}
REPORT = {
    "file_metrics": [
        MEASURED,
        {"key": "synthetic_missing", "label": "누락 지표", "status": "not_measured"},
        {
            "key": "synthetic_unavailable",
            "label": "실패 지표",
            "status": "unavailable",
            "reason": "필요 데이터 부족",
        },
    ],
    "segment_metrics": [
        {
            "segment_id": "s1",
            "metrics": [
                {
                    "key": "synthetic_segment",
                    "label": "<구간 지표>",
                    "status": "measured",
                    "value": 1.25,
                    "unit": "초",
                }
            ],
        }
    ],
}


def complete_jobs(data_dir, tmp_path):
    config = RuntimeConfig(data_dir=data_dir, local_engine=profile(tmp_path))
    pipeline = ConfiguredPipeline(config)
    reports = {}

    def transcribe(context):
        result = baseline(context)
        if report := reports.get(str(context.job_id)):
            return PipelineResult.model_validate(result.model_dump() | {"quality": report})
        return result

    pipeline.local.process = transcribe
    with selected_client(config) as api:
        select(api, "none")
        ids = []
        for name in ("measured", "missing", "segment-only"):
            response = api.post("/v1/jobs", files={"file": (f"{name}.wav", name.encode())})
            assert response.status_code == 202, response.text
            ids.append(response.json()["job_id"])
        measured, missing, segment_only = ids
        reports[measured] = REPORT
        reports[segment_only] = {"segment_metrics": REPORT["segment_metrics"]}
        with Worker(config, inspector=StubInspector(), pipeline=pipeline) as worker:
            for _ in ids:
                assert worker.run_once()
    return config, measured, missing, segment_only


def test_quality_round_trips_through_worker_storage_and_api_restart(tmp_path):
    config, measured, missing, segment_only = complete_jobs(tmp_path / "data", tmp_path)
    with selected_client(config) as api:
        measured_report = QualityReport.model_validate(REPORT).model_dump(mode="json")
        expected_reports = {
            measured: measured_report,
            missing: None,
            segment_only: {
                "file_metrics": [],
                "segment_metrics": measured_report["segment_metrics"],
            },
        }
        files, store = api.app.state.results.files, api.app.state.results.store
        for job_id, report in expected_reports.items():
            path = f"/v1/jobs/{job_id}"
            response = api.get(f"{path}/segments")
            assert response.status_code == 200, response.text
            result = response.json()
            persisted = json.loads(files.read_verified(store.file(job_id, "result_json")))
            assert result["quality"] == persisted.get("quality") == report
            assert ("quality" in persisted) == (report is not None)
            assert result["segments"][0]["original_text"] == "😀원문 그대로"
            assert api.get(f"{path}/transcript?format=txt").text == "😀원문 그대로"


@pytest.mark.parametrize(
    "invalid",
    [
        {"value": None},
        {"value": True},
        {"value": float("inf")},
        {"status": "not_measured", "value": None},
        {"status": "unavailable", "value": None, "judgment": None},
    ],
)
def test_quality_rejects_inconsistent_measurements(invalid):
    with pytest.raises(ValidationError):
        QualityReport.model_validate({"file_metrics": [MEASURED | invalid]})


def test_quality_rejects_duplicate_keys_and_unknown_segments():
    report = deepcopy(REPORT)
    report["file_metrics"].append(MEASURED)
    with pytest.raises(ValidationError, match="Duplicate quality metric keys"):
        QualityReport.model_validate(report)
    with pytest.raises(ValueError, match="unknown segment"):
        QualityReport.model_validate(REPORT).validate_segments({"s2"})


@pytest.mark.browser
@pytest.mark.skipif(not FFPROBE, reason="ffprobe required for the live test server")
def test_browser_displays_quality_values_and_missing_states(web, tmp_path):
    page, api, data_dir = web
    _, measured, missing, segment_only = complete_jobs(data_dir, tmp_path)
    page.set_viewport_size({"width": 390, "height": 844})
    for job_id, note in (
        (measured, "로컬 전사 기준"),
        (missing, "미측정"),
        (segment_only, "파일 단위 미측정 · 구간 상세에서 확인"),
    ):
        page.goto(str(api.base_url.join(f"/jobs/{job_id}")))
        expect(page.locator("#job-result")).to_be_visible()
        page.locator("#timings-heading").click()
        if job_id == missing:
            expect(page.locator("#job-quality")).to_be_hidden()
        else:
            expect(page.locator("#quality-note")).to_have_text(note)
            expect(page.locator("#quality-note")).to_be_visible()
        values = page.locator("#quality-values")
        if job_id == measured:
            expect(values.locator("dd")).to_have_text(
                ["0% · 예시 판정", "미측정", "계산 불가 · 필요 데이터 부족"]
            )
        else:
            expect(values).to_be_hidden()
        page.locator(".segments-panel > summary").click()
        quality = page.get_by_text("구간 품질 지표 · 로컬 전사 기준")
        if job_id == missing:
            expect(quality).to_have_count(0)
        else:
            quality.click()
            expect(page.get_by_text("<구간 지표>", exact=True)).to_be_visible()
            expect(page.get_by_text("1.25 초", exact=True)).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth") <= 390
