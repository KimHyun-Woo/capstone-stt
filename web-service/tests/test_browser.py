"""Own-app browser integration; all audio/model results are synthetic/Mock."""

import os
import socket
from pathlib import Path
from uuid import uuid4

import pytest
from conftest import wave_bytes
from fastapi.testclient import TestClient
from playwright.sync_api import Error, expect, sync_playwright
from test_local_v1 import profile
from test_media_integration import FFPROBE, live_server
from test_worker import LongInspector
from test_worker_process import blocking_worker, wait_for, worker_command

from stt_service.adapters.engines.mock import MockPipeline
from stt_service.api.schemas import ResumePreview
from stt_service.config import RuntimeConfig
from stt_service.main import create_app
from stt_service.worker import Worker

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(ROOT / "var/browsers"))
pytestmark = [pytest.mark.browser, pytest.mark.skipif(not FFPROBE, reason="ffprobe required")]


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except Error as error:
            if "Executable doesn't exist" in str(error):
                pytest.skip("Install Playwright Chromium headless shell first")
            raise
        yield browser
        browser.close()


@pytest.fixture
def web(tmp_path, browser):
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        port = candidate.getsockname()[1]
    data = tmp_path / "data"
    context = browser.new_context(viewport={"width": 1440, "height": 1080}, locale="ko-KR")
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    with live_server(data, port) as api:
        yield page, api, data
    context.close()
    assert errors == []


def screenshot(page, name, *, full_page=True):
    if directory := os.environ.get("STT_UI_ARTIFACTS"):
        target = Path(directory)
        target.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=target / f"{name}.png", full_page=full_page)


def test_browser_resume_shows_reuse_parent_and_verified_plan_action(web, tmp_path):
    import httpx
    from conftest import StubInspector
    from test_checkpoints import setup_job, submit
    from test_llm import envelope, selected_client

    from stt_service.adapters.db.store import Store
    from stt_service.adapters.files import ManagedFiles
    from stt_service.application.resume import ResumeService

    page, api, data = web
    calls = []

    def first(request):
        calls.append(request)
        return (
            httpx.Response(200, json=envelope(request)) if len(calls) == 1 else httpx.Response(503)
        )

    config, pipeline = setup_job(tmp_path, first)
    assert config.data_dir == data
    with selected_client(config) as client:
        parent_id = submit(client).rsplit("/", 1)[-1]
        with Worker(config, inspector=StubInspector(), pipeline=pipeline) as worker:
            worker.run_once()
        store = Store(data)
        resumer = ResumeService(config, store, ManagedFiles(data))
        plan = resumer.preview(parent_id)
        child = resumer.enqueue(
            parent_id, request_key=str(uuid4()), expected_plan_revision=plan.revision
        )
        pipeline.risk_providers["ollama"].transport = httpx.MockTransport(
            lambda request: httpx.Response(200, json=envelope(request))
        )
        pipeline.local.process = lambda _: pytest.fail("Resumed STT must not run")
        with Worker(config, inspector=StubInspector(), pipeline=pipeline) as worker:
            worker.run_once()
        store.close()
    page.goto(str(api.base_url) + f"/jobs/{child.job_id}")
    expect(page.locator("#job-state")).to_have_text("성공")
    expect(page.locator("#job-parent")).to_have_attribute("href", f"/jobs/{parent_id}")
    expect(page.locator("#timings-body tr").filter(has_text="실행 안 함")).to_have_count(2)
    expect(page.locator("#result-note")).to_contain_text("1개 배치를 재사용")
    screenshot(page, "internal-resume-desktop")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    screenshot(page, "internal-resume-narrow")
    page.locator("#job-parent").click()
    expect(page.locator("#job-partial")).to_contain_text("LLM 판별에 실패")
    assert "/v1/jobs/{job_id}/resume" in api.get("/openapi.json").json()["paths"]


def select_audio(page, name="회의 녹음.wav"):
    expect(page.locator("#upload-limits")).to_contain_text("WAV")
    page.locator("#audio-file").set_input_files(
        {"name": name, "mimeType": "audio/wav", "buffer": wave_bytes()}
    )
    expect(page.locator("#submit-upload")).to_be_enabled()


def test_browser_queue_limit_cancel_and_retained_file(web):
    page, api, _ = web
    paths = []
    for index in range(10):
        filename = "긴회의파일명" * 20 + ".wav" if index == 9 else f"대기-{index}.wav"
        response = api.post(
            "/v1/jobs",
            files={"file": (filename, wave_bytes())},
            data={"duplicate_policy": "create"},
        )
        assert response.status_code == 202
        paths.append(response.headers["location"])
    page.goto(str(api.base_url))
    expect(page.locator("#queue-summary")).to_contain_text("대기 10건")
    expect(page.locator("#upload-limits")).to_contain_text("WAV")
    page.set_viewport_size({"width": 1280, "height": 900})
    expect(page.locator("#jobs-table-wrapper")).to_be_visible()
    assert page.locator("#jobs-table-wrapper").evaluate("el => el.scrollWidth <= el.clientWidth")
    expect(page.locator("#upload-batch-summary")).to_be_hidden()
    page.locator("#audio-file").set_input_files(
        {"name": "선택 유지.wav", "mimeType": "audio/wav", "buffer": wave_bytes()}
    )
    expect(page.locator("#submit-upload")).to_be_disabled()
    expect(page.locator("#queue-notice")).to_contain_text("제한 중")
    screenshot(page, "queue-full-desktop")
    page.get_by_role("button", name="대기-0.wav 대기 취소", exact=True).click()
    expect(page.locator("#queue-summary")).to_contain_text("대기 9건")
    expect(page.get_by_text("선택 유지.wav")).to_have_count(1)
    expect(page.locator("#upload-items .upload-item-name")).to_have_text("1. 선택 유지.wav")
    expect(page.locator("#submit-upload")).to_be_enabled()
    cancelled_row = page.locator("#jobs-body tr").filter(has_text="대기-0.wav")
    expect(cancelled_row.locator('[data-field="status"]')).to_have_text("취소됨")
    expect(cancelled_row.locator('[data-field="cancel"]')).to_be_hidden()
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    screenshot(page, "queue-narrow")
    page.goto(str(api.base_url) + paths[1].replace("/v1/jobs/", "/jobs/"))
    expect(page.locator("#cancel-job")).to_be_visible()
    page.locator("#cancel-job").click()
    expect(page.locator("#job-state")).to_have_text("취소됨")
    expect(page.locator("#job-cancelled")).to_be_visible()
    expect(page.locator("#job-processing")).to_be_hidden()
    expect(page.locator("#download-txt")).to_be_hidden()
    expect(page.locator("#job-result")).to_be_hidden()
    screenshot(page, "cancelled-narrow")
    page.reload()
    expect(page.locator("#job-state")).to_have_text("취소됨")
    expect(page.locator("#cancel-job")).to_be_hidden()


def seed(data, pipeline=None, filename="회의 녹음.wav"):
    config = RuntimeConfig(data_dir=data)
    with TestClient(create_app(config, LongInspector()), base_url="http://127.0.0.1") as client:
        response = client.post(
            "/v1/jobs", files={"file": (filename, b"mock")}, data={"duplicate_policy": "create"}
        )
        assert response.status_code == 202
        job_id = response.json()["job_id"]
        with Worker(config, pipeline=pipeline) as worker:
            assert worker.run_once()
    return job_id


def test_browser_duplicate_notice_requires_new_intent_for_rerun(web):
    page, api, _ = web
    original = api.post("/v1/jobs", files={"file": ("original.wav", wave_bytes())})
    assert original.status_code == 202
    page.goto(str(api.base_url))
    select_audio(page, "renamed.wav")
    requests = []
    page.on(
        "request",
        lambda request: (
            requests.append(request)
            if request.method == "POST" and request.url.endswith("/v1/jobs")
            else None
        ),
    )
    page.locator("#submit-upload").click()
    duplicate = page.locator('.upload-item[data-status="duplicate"]')
    expect(duplicate).to_be_visible()
    expect(duplicate).to_contain_text("외부 LLM이나 CLOVA Speech를 다시 호출하면 추가 비용")
    expect(page.locator("#pending-upload")).to_be_hidden()
    expect(page.locator("#upload-error")).to_be_hidden()
    expect(page.locator("#submit-upload")).to_be_disabled()
    expect(duplicate.get_by_role("link", name="기존 작업 보기")).to_have_attribute(
        "href", original.headers["location"].replace("/v1/jobs/", "/jobs/")
    )
    assert len(api.get("/v1/jobs").json()["items"]) == 1
    old_key = requests[0].headers["idempotency-key"]
    screenshot(page, "duplicate-desktop")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    screenshot(page, "duplicate-narrow")
    duplicate.locator('[data-action="rerun"]').click()
    expect(page.locator("#submit-upload")).to_have_text("처음부터 전사 시작 →")
    assert len(requests) == 1  # Choosing the intent alone does not send another POST.
    page.locator("#submit-upload").click()
    page.wait_for_url("**/jobs/*")
    assert len(requests) == 2 and requests[1].headers["idempotency-key"] != old_key
    jobs = api.get("/v1/jobs").json()["items"]
    assert len(jobs) == 2 and len({job["queue_sequence"] for job in jobs}) == 2


def test_browser_lost_receipt_reload_keeps_key_and_replays_at_full_queue(web):
    page, api, data = web
    # Leave exactly one queue slot; the response-lost upload fills it.
    config = RuntimeConfig(data_dir=data)
    from conftest import StubInspector

    with TestClient(create_app(config, StubInspector()), base_url="http://127.0.0.1") as source:
        for index in range(9):
            assert (
                source.post(
                    "/v1/jobs",
                    files={"file": (f"queued-{index}.wav", f"synthetic-{index}".encode())},
                ).status_code
                == 202
            )
    requests = []

    def lose_receipt(route):
        requests.append(route.request.headers["idempotency-key"])
        response = route.fetch()
        assert response.status == 202
        route.abort()

    page.route("**/v1/jobs", lose_receipt)
    page.goto(str(api.base_url))
    select_audio(page)
    page.locator("#submit-upload").click()
    expect(page.locator('.upload-item[data-status="uncertain"]')).to_contain_text(
        "접수 여부를 확인할 수 없습니다"
    )
    expect(page.locator("#pending-upload")).to_be_visible()
    saved = page.evaluate("JSON.parse(sessionStorage.getItem('capstone.stt.uploads.v2'))")
    assert saved[0]["key"] == requests[0] and "file" not in saved[0]
    assert api.get("/v1/queue").json()["queued_count"] == 10
    page.unroute("**/v1/jobs")
    page.reload()
    expect(page.locator("#pending-upload")).to_be_visible()
    expect(page.locator('.upload-item[data-status="needs_file"]')).to_have_count(1)
    assert page.locator("#audio-file").evaluate("input => input.files.length") == 0
    select_audio(page)
    expect(page.locator("#submit-upload")).to_have_text("같은 요청 확인·재전송")
    seen = []
    page.on(
        "request",
        lambda request: (
            seen.append(request.headers["idempotency-key"])
            if request.method == "POST" and request.url.endswith("/v1/jobs")
            else None
        ),
    )
    screenshot(page, "pending-retry-desktop")
    page.locator("#submit-upload").click()
    page.wait_for_url("**/jobs/*")
    assert seen == requests
    assert api.get("/v1/queue").json()["queued_count"] == 10
    assert page.evaluate("JSON.parse(sessionStorage.getItem('capstone.stt.uploads.v2'))") == []


def test_browser_upload_running_result_download_and_reload(web, tmp_path):
    page, api, data = web
    page.goto(str(api.base_url))
    expect(page.locator("#worker-label")).to_have_text("처리기 연결 안 됨")
    select_audio(page)
    page.locator("#submit-upload").click()
    page.wait_for_url("**/jobs/*")
    job_id = page.url.rsplit("/", 1)[1]
    expect(page.locator("#job-state")).to_have_text("대기")
    expect(page.locator("#processing-description")).to_contain_text(
        "처리기가 연결되어 있지 않습니다"
    )
    marker, release = tmp_path / "started", tmp_path / "release"
    with blocking_worker(data, marker, release):
        wait_for(marker.exists)
        expect(page.locator("#job-state")).to_have_text("처리 중", timeout=10000)
        expect(page.locator("#worker-label")).to_have_text("처리기 연결됨")
        assert page.locator("#processing-progress").get_attribute("value") is None
        release.touch()
        expect(page.locator("#job-state")).to_have_text("성공", timeout=10000)
        expect(page.locator("#transcript-text")).to_contain_text("모의")
    expect(page.locator("#job-cost")).to_have_text("미설정")
    screenshot(page, "result-desktop")
    with page.expect_download() as download:
        page.locator("#download-txt").click()
    result = download.value
    assert result.suggested_filename == f"{job_id}.mock.txt"
    assert (
        Path(result.path()).read_text(encoding="utf-8")
        == api.get(f"/v1/jobs/{job_id}/transcript").json()["text"]
    )
    page.reload()
    expect(page.locator("#job-result")).to_be_visible()
    calls = []
    page.on(
        "request",
        lambda request: (
            calls.append(request.url) if request.url.endswith(f"/v1/jobs/{job_id}") else None
        ),
    )
    page.clock.install()
    page.clock.run_for(5000)
    assert calls == []  # Terminal result polling stopped; health may still refresh.


def test_browser_validation_and_single_post(web):
    page, api, _ = web
    page.goto(str(api.base_url))
    expect(page.locator("#upload-limits")).to_contain_text("WAV")
    page.locator("#audio-file").set_input_files(
        {"name": "bad.txt", "mimeType": "text/plain", "buffer": b"x"}
    )
    expect(page.locator('.upload-item[data-status="invalid"]')).to_contain_text("지원하지 않는")
    expect(page.locator("#submit-upload")).to_be_disabled()
    page.locator("#remove-file").click()
    select_audio(page)
    held = []
    page.route(
        "**/v1/jobs",
        lambda route: held.append(route) if route.request.method == "POST" else route.continue_(),
    )
    page.locator("#submit-upload").click()
    expect(page.locator("#submit-upload")).to_be_disabled()
    page.locator("#upload-form").evaluate("form => { form.requestSubmit(); form.requestSubmit(); }")
    assert len(held) == 1
    held[0].continue_()
    page.wait_for_url("**/jobs/*")
    assert len(api.get("/v1/jobs").json()["items"]) == 1


def test_browser_upload_progress_preserves_other_rows_and_focus(web):
    page, api, _ = web
    page.add_init_script("""(() => {
      const send = XMLHttpRequest.prototype.send;
      XMLHttpRequest.prototype.send = function (body) {
        if (body instanceof FormData && body.has('file')) window.currentTestUpload = this.upload;
        return send.call(this, body);
      };
    })()""")
    posts, held = [], []

    def hold_second(route):
        if route.request.method == "POST":
            posts.append(route.request)
            if len(posts) == 2:
                held.append(route)
                return
        route.continue_()

    page.route("**/v1/jobs", hold_second)
    page.goto(str(api.base_url))
    expect(page.locator("#upload-limits")).to_contain_text("WAV")
    page.locator("#audio-file").set_input_files(
        [
            {"name": "first.wav", "mimeType": "audio/wav", "buffer": wave_bytes(0.25)},
            {"name": "second.wav", "mimeType": "audio/wav", "buffer": wave_bytes(0.5)},
        ]
    )
    expect(page.locator("#upload-batch-summary")).to_contain_text("목록 2개 · 합계")
    page.locator("#submit-upload").click()
    first_link = page.locator('.upload-item[data-status="accepted"] a')
    expect(first_link).to_be_visible()
    page.wait_for_function(
        "window.currentTestUpload && document.querySelector('.upload-item[data-status=sending] progress')"
    )
    expect(page.locator('.upload-item[data-status="sending"]')).to_contain_text("second.wav")
    first_link.focus()
    stats = page.evaluate("""() => {
      const list = document.querySelector('#upload-items');
      const first = list.firstElementChild;
      const link = document.activeElement;
      const progress = list.querySelector('progress');
      const upload = window.currentTestUpload;
      upload.dispatchEvent(new ProgressEvent('progress', {lengthComputable: true, loaded: 1, total: 4}));
      const value = progress.value;
      upload.dispatchEvent(new ProgressEvent('load'));
      return {
        value, sameRow: list.firstElementChild === first,
        sameProgress: progress === list.querySelector('progress'),
        sameFocus: link === document.activeElement, determinate: progress.hasAttribute('value')
      };
    }""")
    assert stats == {
        "value": 25,
        "sameRow": True,
        "sameProgress": True,
        "sameFocus": True,
        "determinate": False,
    }
    assert len(held) == 1
    held[0].continue_()
    expect(page.locator('.upload-item[data-status="accepted"]')).to_have_count(2)


@pytest.mark.parametrize("model", ["gemini-2.5-flash-lite", "gemini-2.5-flash-lite-001"])
def test_browser_pricing_recommends_flash_lite(web, model):
    page, api, _ = web
    settings = api.get("/v1/admin/settings").json()
    settings["llm_models"]["vertex_gemini"] = model
    page.route("**/v1/admin/settings", lambda route: route.fulfill(json=settings))
    page.goto(str(api.base_url) + "/settings")
    expect(page.locator("#pricing-vertex-preset")).to_have_value("gemini-2.5-flash-lite")
    page.locator("#apply-pricing-preset").click()
    expect(page.locator("#pricing-vertex-input")).to_have_value("0.10")
    expect(page.locator("#pricing-vertex-output")).to_have_value("0.40")


def test_browser_pricing_unit_changes_require_new_amounts(web):
    page, api, _ = web
    page.goto(str(api.base_url) + "/settings")
    page.locator("#apply-pricing-preset").click()
    page.locator("#pricing-fx-rate").fill("1400")
    page.locator("#pricing-vertex-unit").select_option("direct")
    expect(page.locator("#pricing-clova-price")).to_have_value("5")
    expect(page.locator("#pricing-vertex-input")).to_be_empty()
    expect(page.locator("#pricing-vertex-output")).to_be_empty()
    expect(page.locator("#pricing-fx-rate")).to_be_empty()
    page.locator("#pricing-vertex-input").fill("150")
    page.locator("#pricing-vertex-output").fill("600")
    page.locator("#pricing-currency").select_option("USD")
    expect(page.locator("#pricing-clova-price")).to_be_empty()
    expect(page.locator("#pricing-vertex-input")).to_be_empty()
    expect(page.locator("#pricing-vertex-output")).to_be_empty()
    expect(page.locator("#save-pricing")).to_be_disabled()
    page.locator("#pricing-clova-price").fill("0.004")
    page.locator("#save-pricing").click()
    expect(page.locator("#pricing-state")).to_have_text("설정됨")
    pricing = api.get("/v1/admin/settings/pricing").json()["pricing"]
    assert pricing["currency"] == "USD" and pricing["clova_unit_price"] == "0.004"
    assert pricing["vertex_input_per_1m"] is None


def test_browser_settings_conflict_and_new_job_only(web):
    page, api, _ = web
    before = api.post("/v1/jobs", files={"file": ("before.wav", wave_bytes())}).json()["job_id"]
    page.goto(str(api.base_url) + "/settings")
    expect(page.locator("#budget-percent")).to_have_value("50")
    expect(page.locator("#local-provider option")).to_have_count(1)
    page.locator("#budget-percent").fill("20.5")
    assert (
        api.patch(
            "/v1/admin/settings", json={"expected_revision": 1, "budget_ratio": 0.29}
        ).status_code
        == 200
    )
    page.locator("#save-settings").click()
    expect(page.locator("#settings-error")).to_contain_text("다른 화면")
    expect(page.locator("#budget-percent")).to_have_value("20.5")
    expect(page.locator("#save-settings")).to_be_disabled()
    page.locator("#reload-settings").click()
    expect(page.locator("#budget-percent")).to_have_value("29")
    page.locator("#budget-percent").fill("20.5")
    page.locator("#save-settings").click()
    expect(page.locator("#settings-success")).to_contain_text("새로 접수")
    assert api.get("/v1/admin/settings").json()["budget_ratio"] == 0.205
    after = api.post("/v1/jobs", files={"file": ("after.wav", wave_bytes())}).json()["job_id"]
    assert api.get(f"/v1/jobs/{before}").json()["settings_revision"] == 1
    assert api.get(f"/v1/jobs/{after}").json()["settings_revision"] == 3
    screenshot(page, "settings-desktop")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    screenshot(page, "settings-narrow")


def test_audio_resume_timecodes_in_long_recording(web):
    page, api, data = web
    job_id = seed(data, MockPipeline(failed_windows=frozenset({"w0001"})))
    ranges = [
        {"unit_id": "chunk-40", "start_ms": 3598000, "end_ms": 3601000},
        {"unit_id": "chunk-41", "start_ms": 3625000, "end_ms": 3652000},
    ]
    preview = ResumePreview(
        available=True, from_stage="audio_review", external_requests_required=True,
        max_external_requests=2, unknown_audio_attempts=0, external_audio_ms=30000,
        external_scope="남은 음성 검수 구간", pending_audio=ranges,
        execute_units=[{"stage": "audio_review", "unit_id": r["unit_id"]} for r in ranges],
    )
    page.route("**/resume-plan", lambda route: route.fulfill(json=preview.model_dump(mode="json")))
    page.goto(str(api.base_url) + f"/jobs/{job_id}")
    page.locator("#check-resume").click()
    units = page.locator("#resume-execute li")
    expect(units.nth(0)).to_contain_text("00:59:58–01:00:01")
    expect(units.nth(1)).to_contain_text("01:00:25–01:00:52")
    expect(page.locator("#resume-external")).to_contain_text("2개 범위(30초)")


def test_browser_partial_failure_safe_text_and_narrow_layout(web):
    page, api, data = web
    filename = "<img src=x onerror=alert(1)>.wav"
    job_id = seed(data, MockPipeline(failed_windows=frozenset({"w0001"})), filename)
    page.goto(str(api.base_url) + f"/jobs/{job_id}")
    expect(page.locator("#job-state")).to_have_text("부분 성공")
    expect(page.locator("#job-partial")).to_be_visible()
    expect(page.locator("#job-filename")).to_have_text(filename)
    assert page.locator("h1 img").count() == 0
    job_id = seed(data, MockPipeline(failed_windows=frozenset({"w0001"})), "주간 회의 녹음.wav")
    page.goto(str(api.base_url) + f"/jobs/{job_id}")
    expect(page.locator("#job-state")).to_have_text("부분 성공")
    page.locator(".segments-panel summary").first.click()
    expect(page.locator("#segments-list")).to_contain_text("재전사 실패 · 원문 유지")
    original = api.get(f"/v1/jobs/{job_id}/segments").json()["segments"][1]
    assert original["text"] == original["local_text"]
    expect(page.locator("#transcript-text")).to_contain_text(original["text"])
    screenshot(page, "partial-desktop")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    screenshot(page, "result-narrow")
    page.goto(str(api.base_url))
    expect(page.locator(".filename-link")).to_have_text(["주간 회의 녹음.wav", filename])
    assert page.locator("td img").count() == 0
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    screenshot(page, "jobs-narrow")
    page.set_viewport_size({"width": 1440, "height": 1080})
    screenshot(page, "jobs-desktop")
    page.keyboard.press("Tab")
    expect(page.locator(".skip-link")).to_be_focused()


def test_browser_failure_not_found_and_read_recovery(web):
    page, api, data = web
    job_id = seed(data, MockPipeline(fail_stage="transcribe"))
    page.goto(str(api.base_url) + f"/jobs/{job_id}")
    expect(page.locator("#job-state")).to_have_text("실패")
    expect(page.locator("#job-failure")).to_contain_text("모의 로컬 전사에 실패")
    expect(page.locator("#download-txt")).to_be_hidden()
    page.goto(str(api.base_url) + f"/jobs/{uuid4()}")
    expect(page.locator("#job-filename")).to_have_text("작업을 찾을 수 없습니다")
    page.route("**/v1/jobs?*", lambda route: route.abort())
    page.goto(str(api.base_url))
    expect(page.locator("#jobs-error")).to_contain_text("목록을 갱신하지 못했습니다")
    page.unroute("**/v1/jobs?*")
    page.locator("#refresh-jobs").click()
    expect(page.locator(".filename-link")).to_have_text("회의 녹음.wav")
    expect(page.locator("#jobs-error")).to_be_hidden()


def test_browser_result_read_failure_is_retryable(web):
    page, api, data = web
    job_id = seed(data)
    page.route(
        "**/transcript",
        lambda route: route.fulfill(status=500, json={"error": {"message": "결과 조회 실패"}}),
    )
    page.goto(str(api.base_url) + f"/jobs/{job_id}")
    expect(page.locator("#transcript-error")).to_contain_text("결과 조회 실패")
    expect(page.locator("#job-state")).to_have_text("성공")
    expect(page.locator("#job-failure")).to_be_hidden()
    page.unroute("**/transcript")
    page.locator("#retry-transcript").click()
    expect(page.locator("#job-result")).to_be_visible()
    page.route(
        "**/transcript",
        lambda route: route.fulfill(status=500, json={"error": {"message": "재조회 실패"}}),
    )
    page.locator("#retry-job").click()
    expect(page.locator("#transcript-error")).to_contain_text("재조회 실패")
    page.unroute("**/transcript")
    page.locator("#retry-job").click()
    expect(page.locator("#transcript-error")).to_be_hidden()
    expect(page.locator("#job-result")).to_be_visible()


def test_segment_read_error_preserves_text_and_retries_only_segments(web):
    page, api, data = web
    job_id = seed(data)
    resource = f"/v1/jobs/{job_id}/transcript"
    expected = api.get(resource).json()["text"]
    reads = []
    page.on("request", lambda request: reads.append(request.url))
    page.route("**/segments", lambda route: route.abort())
    page.goto(str(api.base_url) + f"/jobs/{job_id}")
    expect(page.locator("#segments-error")).to_be_visible()
    expect(page.locator("#transcript-text")).to_have_text(expected)
    expect(page.locator("#copy-transcript")).to_be_enabled()
    with page.expect_download() as download:
        page.locator("#download-txt").click()
    assert Path(download.value.path()).read_text(encoding="utf-8").strip() == expected.strip()
    page.unroute("**/segments")
    page.locator("#retry-segments").click()
    expect(page.locator("#segments-error")).to_be_hidden()
    expect(page.locator("#segment-count")).not_to_be_empty()
    assert sum(url.endswith(resource) for url in reads) == 1


def test_browser_pagination_keeps_current_page_after_read_failure(web):
    page, api, data = web
    for index in range(21):
        seed(data, filename="지난회의_Archive.wav" if index == 0 else f"회의-{index:02d}.wav")
    page.goto(str(api.base_url))
    expect(page.locator(".filename-link")).to_have_count(20)
    expect(page.locator("#jobs-count")).to_have_text("총 21건")
    expect(page.locator("#next-page")).to_be_enabled()
    page.route("**/v1/jobs?limit=20&offset=20", lambda route: route.abort())
    page.locator("#next-page").click()
    expect(page.locator("#jobs-error")).to_be_visible()
    expect(page.locator("#page-label")).to_have_text("1 페이지")
    expect(page.locator(".filename-link")).to_have_count(20)
    page.unroute("**/v1/jobs?limit=20&offset=20")
    page.locator("#next-page").click()
    expect(page.locator("#page-label")).to_have_text("2 페이지")
    expect(page.locator(".filename-link")).to_have_count(1)
    expect(page.locator("#next-page")).to_be_disabled()
    page.locator("#previous-page").click()
    expect(page.locator("#page-label")).to_have_text("1 페이지")
    expect(page.get_by_role("link", name="지난회의_Archive.wav")).to_have_count(0)
    query = page.get_by_role("searchbox", name="파일명 검색")
    query.fill("archive")
    query.press("Enter")
    expect(page.locator("#jobs-count")).to_have_text("검색 결과 1건 · 전체 21건")
    expect(page.locator(".filename-link")).to_have_text("지난회의_Archive.wav")
    expect(page.locator("#next-page")).to_be_disabled()
    page.locator("#jobs-status-filter").select_option("success")
    expect(page.locator("#jobs-count")).to_have_text("검색 결과 1건 · 전체 21건")
    page.locator("#jobs-status-filter").select_option("failure")
    expect(page.locator("#jobs-count")).to_have_text("검색 결과 0건 · 전체 21건")
    expect(page.locator("#jobs-empty-title")).to_have_text("조건에 맞는 작업이 없습니다.")
    page.locator("#reset-jobs-filters").click()
    expect(page.locator("#jobs-count")).to_have_text("총 21건")
    expect(query).to_have_value("")
    expect(page.locator("#jobs-status-filter")).to_have_value("")
    query.fill(".wav")
    page.locator("#jobs-status-filter").select_option("success")
    page.locator("#next-page").click()
    expect(page.locator("#page-label")).to_have_text("2 페이지")
    saved_url = page.url
    assert all(part in saved_url for part in ["q=.wav", "status=success", "page=2"])
    page.locator(".filename-link").click()
    page.locator(".back-link").click()
    expect(page.locator("#page-label")).to_have_text("2 페이지")
    expect(page.locator(".filename-link")).to_have_text("지난회의_Archive.wav")
    expect(query).to_have_value(".wav")
    expect(page.locator("#jobs-status-filter")).to_have_value("success")
    assert page.url == saved_url
    expect(page.locator(".filename-link")).to_be_focused()
    page.reload()
    expect(page.locator("#page-label")).to_have_text("2 페이지")
    page.locator("#previous-page").click()
    expect(page.locator(".filename-link")).to_have_count(20)
    last = page.locator(".filename-link").last
    name = last.text_content()
    last.click()
    seed(data, filename="신규 회의.wav")
    page.go_back()
    expect(page.locator("#page-label")).to_have_text("2 페이지")
    restored = page.get_by_role("link", name=name, exact=True)
    expect(restored).to_be_focused()
    expect(restored).to_be_in_viewport()
    expect(query).to_have_value(".wav")
    expect(page.locator("#jobs-status-filter")).to_have_value("success")
    # Background refresh must not take focus again.
    query.focus()
    page.locator("#refresh-jobs").evaluate("button => button.click()")
    expect(query).to_be_focused()
    pending = api.post("/v1/jobs", files={"file": ("상태 변경.wav", wave_bytes())}).json()["job_id"]
    page.locator("#jobs-status-filter").select_option("queued")
    page.get_by_role("link", name="상태 변경.wav", exact=True).click()
    assert api.post(f"/v1/jobs/{pending}/cancel").is_success
    page.locator(".back-link").click()
    expect(page.locator("#jobs-heading")).to_be_focused()
    expect(page.locator("#jobs-status-filter")).to_have_value("queued")
    expect(page.locator("#jobs-empty-title")).to_have_text("조건에 맞는 작업이 없습니다.")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.skipif(
    os.environ.get("STT_TEST_DOCS") != "1", reason="opt-in: Swagger UI assets require Internet"
)
def test_browser_swagger_submit_status_result_and_txt(web):
    page, api, data = web
    page.goto(str(api.base_url) + "/docs")
    submit = page.locator(".opblock-post")
    submit.locator(".opblock-summary").click()
    submit.get_by_role("button", name="Try it out").click()
    submit.locator('input[type="file"]').set_input_files(
        {"name": "docs.wav", "mimeType": "audio/wav", "buffer": wave_bytes()}
    )
    with page.expect_response(
        lambda response: response.request.method == "POST" and response.url.endswith("/v1/jobs")
    ) as accepted:
        submit.get_by_role("button", name="Execute", exact=True).click()
    assert accepted.value.status == 202
    job_id = accepted.value.json()["job_id"]
    assert worker_command(data, "--once").returncode == 0
    for endpoint in ("/v1/jobs/{job_id}", "/v1/jobs/{job_id}/transcript"):
        operation = page.locator(".opblock-get").filter(
            has=page.locator(f'.opblock-summary-path[data-path="{endpoint}"]')
        )
        operation.locator(".opblock-summary").click()
        operation.get_by_role("button", name="Try it out").click()
        operation.locator('input[placeholder="job_id"]').fill(job_id)
        with page.expect_response(
            lambda response: response.url.endswith(
                endpoint.replace("{job_id}", job_id)
                + ("?format=json" if endpoint.endswith("transcript") else "")
            )
        ) as result:
            operation.get_by_role("button", name="Execute", exact=True).click()
        assert result.value.status == 200
        if endpoint.endswith("transcript"):
            assert "모의" in result.value.json()["text"]
            operation.locator("select").first.select_option("txt")
            with page.expect_response(lambda response: response.url.endswith("?format=txt")) as txt:
                operation.get_by_role("button", name="Execute", exact=True).click()
            assert txt.value.status == 200
            assert "모의" in txt.value.text()
        else:
            assert result.value.json()["outcome"] == "success"


def test_browser_local_mode_download_and_historical_mock(browser, tmp_path, monkeypatch):
    from test_media_integration import FFMPEG

    if not FFMPEG:
        pytest.skip("FFmpeg required for local normalization")
    path = tmp_path / "engine.json"
    path.write_text(profile(tmp_path, "many").model_dump_json(), encoding="utf-8")
    monkeypatch.setenv("STT_LOCAL_ENGINE_CONFIG", str(path))
    monkeypatch.setenv("STT_FFMPEG", FFMPEG)
    data = tmp_path / "data"
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        port = candidate.getsockname()[1]
    with live_server(data, port) as api:
        mock = api.post("/v1/jobs", files={"file": ("old-mock.wav", wave_bytes())}).json()["job_id"]
        context = browser.new_context(viewport={"width": 1440, "height": 1080}, locale="ko-KR")
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            page.goto(str(api.base_url) + "/settings")
            expect(page.locator("#local-provider option")).to_have_count(2)
            page.locator("#local-provider").select_option("v1")
            expect(page.locator("#cloud-provider")).to_have_value("none")
            expect(page.locator("#budget-percent")).to_be_disabled()
            page.locator("#save-settings").click()
            expect(page.locator("#settings-mode-tag")).to_have_text("LOCAL")
            page.goto(str(api.base_url))
            expect(page.locator("#mode-tag")).to_have_text("LOCAL")
            select_audio(page, "local-fixture.wav")
            page.locator("#submit-upload").click()
            page.wait_for_url("**/jobs/*")
            job_id = page.url.rsplit("/", 1)[1]
            assert worker_command(data, "--once").returncode == 0
            assert worker_command(data, "--once").returncode == 0
            expect(page.locator("#job-state")).to_have_text("성공", timeout=10000)
            expect(page.locator("#result-mode-tag")).to_have_text("LOCAL")
            expect(page.locator("#result-note")).to_contain_text("로컬 전사 원문")
            with page.expect_download() as result:
                page.locator("#download-txt").click()
            assert result.value.suggested_filename == f"{job_id}.local.txt"
            screenshot(page, "p6-local-result")
            page.goto(str(api.base_url) + f"/jobs/{mock}")
            expect(page.locator("#result-mode-tag")).to_have_text("MOCK")
            expect(page.locator("#mode-tag")).to_have_text("MOCK")
            assert errors == []
        finally:
            context.close()


def test_browser_selects_local_llm_and_shows_unicode_risk_spans(tmp_path, browser, monkeypatch):
    import httpx
    from conftest import StubInspector
    from test_llm import baseline, envelope, select, selected_client

    from stt_service.adapters.engines.llm import OllamaRiskAssessor
    from stt_service.adapters.engines.local import ConfiguredPipeline
    from stt_service.domain.llm import OllamaRiskConfig

    data = tmp_path / "data"
    config = RuntimeConfig(
        data_dir=data,
        local_engine=profile(tmp_path),
        local_llm=OllamaRiskConfig(model="TEST DOUBLE"),
    )
    pipeline = ConfiguredPipeline(
        config,
        risk_providers={
            "ollama": OllamaRiskAssessor(
                config.local_llm,
                transport=httpx.MockTransport(
                    lambda request: httpx.Response(200, json=envelope(request))
                ),
            )
        },
    )
    pipeline.local.process = baseline
    with selected_client(config) as client:
        select(client, "ollama")
        job_id = client.post("/v1/jobs", files={"file": ("fixture.wav", b"synthetic")}).json()[
            "job_id"
        ]
        with Worker(config, inspector=StubInspector(), pipeline=pipeline) as worker:
            assert worker.run_once()
    (data / "llm.json").write_text(config.local_llm.model_dump_json(), encoding="utf-8")
    engine_file = tmp_path / "engine.json"
    engine_file.write_text(config.local_engine.model_dump_json(), encoding="utf-8")
    monkeypatch.setenv("STT_LOCAL_ENGINE_CONFIG", str(engine_file))
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        port = candidate.getsockname()[1]
    context = browser.new_context()
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        with live_server(data, port) as api:
            page.goto(str(api.base_url))
            expect(page.locator("#upload-llm")).to_contain_text("로컬 LLM · Ollama")
            page.goto(str(api.base_url) + "/settings")
            expect(page.locator("#llm-provider")).to_have_value("ollama")
            expect(page.locator("#llm-provider")).to_be_enabled()
            expect(page.locator("#llm-mode-summary")).to_contain_text("로컬 LLM · Ollama")
            page.locator("#llm-provider").select_option("none")
            page.locator("#save-settings").click()
            expect(page.locator("#settings-success")).to_be_visible()
            assert api.get("/v1/admin/settings").json()["llm_provider"] == "none"
            page.go_back()
            expect(page.locator("#upload-llm")).to_contain_text("LLM: 사용 안 함")
            page.go_forward()
            expect(page.locator("#llm-provider")).to_have_value("none")
            page.locator("#llm-provider").select_option("ollama")
            page.locator("#save-settings").click()
            expect(page.locator("#llm-provider")).to_have_value("ollama")
            expect(page.locator("#settings-success")).to_be_visible()
            page.goto(str(api.base_url) + f"/jobs/{job_id}")
            expect(page.locator("#result-note")).to_contain_text("TEST DOUBLE")
            expect(page.locator("#job-llm-mode")).to_have_text("로컬 LLM · Ollama")
            expect(page.locator("#transcript-text")).to_have_text("😀원문 그대로")
            page.locator(".segments-panel > summary").click()
            details = page.locator("#segments-list details").filter(has_text="LLM 의심 위치")
            details.locator("summary").click()
            expect(details).to_contain_text("“원문” · 위험도 0.80")
            page.goto(str(api.base_url) + "/settings")
            page.locator("#local-provider").select_option("mock")
            expect(page.locator("#llm-provider")).to_have_value("none")
            expect(page.locator("#llm-provider")).to_be_disabled()
    finally:
        context.close()
    assert errors == []


def test_browser_ollama_position_filter_shows_ollama_and_span_text_labels(
    tmp_path, browser, monkeypatch
):
    import json

    import httpx
    from conftest import StubInspector
    from test_llm import baseline, select, selected_client

    from stt_service.adapters.engines.llm import OllamaRiskAssessor
    from stt_service.adapters.engines.local import ConfiguredPipeline
    from stt_service.domain.llm import OllamaRiskConfig

    data = tmp_path / "data"
    config = RuntimeConfig(
        data_dir=data,
        local_engine=profile(tmp_path),
        local_llm=OllamaRiskConfig(model="TEST DOUBLE"),
    )

    def respond(request):
        data_in = json.loads(json.loads(request.content)["messages"][1]["content"])
        sid = data_in["segments"][0]["id"]
        payload = {
            "items": [
                {
                    "id": sid,
                    "spans": [
                        {"span_text": "원문", "code": "P", "score": 0.9, "hint": "확인"},
                        {"span_text": "없는단어", "code": "C", "score": 0.7, "hint": "환각"},
                        {"span_text": "   ", "code": "N", "score": 0.6, "hint": ""},
                        {"span_text": 123, "code": "T", "score": 0.6, "hint": ""},
                    ],
                }
            ]
        }
        return httpx.Response(
            200,
            json={
                "done": True,
                "done_reason": "stop",
                "message": {"content": json.dumps(payload, ensure_ascii=False)},
            },
        )

    pipeline = ConfiguredPipeline(
        config,
        risk_providers={
            "ollama": OllamaRiskAssessor(config.local_llm, transport=httpx.MockTransport(respond))
        },
    )
    pipeline.local.process = baseline
    with selected_client(config) as client:
        select(client, "ollama")
        job_id = client.post("/v1/jobs", files={"file": ("fixture.wav", b"synthetic")}).json()[
            "job_id"
        ]
        with Worker(config, inspector=StubInspector(), pipeline=pipeline) as worker:
            assert worker.run_once()
    (data / "llm.json").write_text(config.local_llm.model_dump_json(), encoding="utf-8")
    engine_file = tmp_path / "engine.json"
    engine_file.write_text(config.local_engine.model_dump_json(), encoding="utf-8")
    monkeypatch.setenv("STT_LOCAL_ENGINE_CONFIG", str(engine_file))
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        port = candidate.getsockname()[1]
    context = browser.new_context()
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        with live_server(data, port) as api:
            page.goto(str(api.base_url) + f"/jobs/{job_id}")
            expect(page.locator("#job-state")).to_have_text("부분 성공")
            expect(page.locator("#job-partial")).to_contain_text(
                "Ollama 유효 위치 1곳 · 잘못된 위치 3곳 제외"
            )
            expect(page.locator("#job-partial")).not_to_contain_text("Gemini")
            expect(page.locator("#job-resume")).to_be_hidden()
            page.locator(".segments-panel > summary").click()
            summary = page.locator("#segments-list details > summary")
            expect(summary).to_contain_text("LLM 유효 위치 1곳 · 잘못된 위치 3곳 제외")
            summary.click()
            expect(page.get_by_text("“원문” · 위험도 0.90 · 발음오인식: 확인")).to_be_visible()
            expect(page.get_by_text("원문에서 찾을 수 없음 · 1곳")).to_be_visible()
            expect(page.get_by_text("빈 위치 문구 · 1곳")).to_be_visible()
            expect(page.get_by_text("문자열이 아닌 위치 값 · 1곳")).to_be_visible()
    finally:
        context.close()
    assert errors == []


@pytest.mark.parametrize("case", ["success", "failed", "mixed", "all_excluded", "empty"])
def test_browser_vertex_choice_and_reported_tokens_on_success_or_failure(
    tmp_path, browser, monkeypatch, case
):
    import httpx
    from test_llm import select, selected_client
    from test_vertex import (
        configured_worker,
        vertex_profile,
        vertex_response,
        vertex_with_positions,
    )

    data = tmp_path / "data"
    config = RuntimeConfig(
        data_dir=data, local_engine=profile(tmp_path), vertex_llm=vertex_profile()
    )

    def respond(request):
        value = vertex_response(request)
        if case == "failed":
            value.pop("candidates")
        if case in {"mixed", "all_excluded", "empty"}:
            offsets = {"mixed": [(0, 1), (0, 99)], "all_excluded": [(0, 99)], "empty": []}
            value = vertex_with_positions(request, [offsets[case]])
        if case == "empty":
            value["usageMetadata"].pop("thoughtsTokenCount")
        return httpx.Response(200, json=value)

    with selected_client(config) as client:
        select(client, "vertex_gemini")
        job_id = client.post("/v1/jobs", files={"file": ("fixture.wav", b"synthetic")}).json()[
            "job_id"
        ]
        with configured_worker(config, respond) as worker:
            assert worker.run_once()
    (data / "vertex.json").write_text(config.vertex_llm.model_dump_json(), encoding="utf-8")
    engine_file = tmp_path / "engine.json"
    engine_file.write_text(config.local_engine.model_dump_json(), encoding="utf-8")
    monkeypatch.setenv("STT_LOCAL_ENGINE_CONFIG", str(engine_file))
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        port = candidate.getsockname()[1]
    context = browser.new_context()
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        with live_server(data, port) as api:
            page.goto(str(api.base_url) + "/settings")
            expect(page.locator("#llm-provider")).to_have_value("vertex_gemini")
            expect(page.locator("#llm-mode-help")).to_contain_text("Google Cloud로 전송")
            page.locator("#llm-provider").select_option("none")
            page.locator("#save-settings").click()
            expect(page.locator("#settings-success")).to_be_visible()
            page.locator("#llm-provider").select_option("vertex_gemini")
            page.locator("#save-settings").click()
            expect(page.locator("#settings-success")).to_be_visible()
            assert api.get("/v1/admin/settings").json()["llm_provider"] == "vertex_gemini"
            page.goto(str(api.base_url) + f"/jobs/{job_id}")
            expect(page.locator("#job-llm-usage")).to_contain_text("요청 시도 1회")
            expect(page.locator("#job-llm-usage")).to_contain_text("gemini-test-double")
            expect(page.locator("#job-llm-usage")).to_contain_text("입력 토큰 42")
            expect(page.locator("#job-llm-usage")).to_contain_text("출력 토큰 12")
            expect(page.locator("#job-llm-usage")).to_contain_text(
                "추론 토큰 미보고" if case == "empty" else "추론 토큰 3"
            )
            expect(page.locator("#job-llm-usage")).to_contain_text("보고된 총 토큰 57")
            expect(page.locator("#job-llm-usage")).to_contain_text("크레딧 적용은 Google Cloud")
            if case == "failed":
                expect(page.locator("#job-state")).to_have_text("부분 성공")
                expect(page.locator("#job-failure")).to_be_hidden()
                expect(page.locator("#job-partial")).to_contain_text("LLM 판별에 실패")
                expect(page.locator("#job-partial")).to_contain_text(
                    "외부 재전사는 수행하지 않았습니다"
                )
                expect(page.locator("#transcript-text")).to_have_text("😀원문 그대로")
                with page.expect_download() as download:
                    page.locator("#download-txt").click()
                assert Path(download.value.path()).read_text(encoding="utf-8") == "😀원문 그대로"
                page.reload()
                expect(page.locator("#job-partial")).to_be_visible()
                expect(page.locator("#transcript-text")).to_have_text("😀원문 그대로")
                page.set_viewport_size({"width": 390, "height": 844})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                assert page.locator("#timings-table").evaluate(
                    "element => element.scrollWidth > element.clientWidth"
                )
                screenshot(page, "llm-failure-local-fallback")
            elif case in {"mixed", "all_excluded", "empty"}:
                expect(page.locator("#transcript-text")).to_have_text("😀원문 그대로")
                page.locator(".segments-panel > summary").click()
                if case == "mixed":
                    expect(page.locator("#segments-list mark")).to_have_text("😀")
                expect(page.locator("#job-resume")).to_be_hidden()
                if case == "empty":
                    expect(page.locator("#job-state")).to_have_text("성공")
                    expect(page.locator("#segments-list")).to_contain_text("의심 위치 없음")
                    expect(page.locator("#job-partial")).to_be_hidden()
                else:
                    kept = 1 if case == "mixed" else 0
                    expect(page.locator("#job-state")).to_have_text("부분 성공")
                    expect(page.locator("#job-partial")).to_contain_text(
                        f"유효 위치 {kept}곳 · 잘못된 위치 1곳 제외"
                    )
                    summary = page.locator("#segments-list details > summary")
                    if case == "all_excluded":
                        expect(summary).to_contain_text("반환된 위치를 모두 제외했습니다")
                    summary.click()
                    expect(page.get_by_text("원문에서 찾을 수 없음 · 1곳")).to_be_visible()
                    if case == "mixed":
                        expect(page.get_by_text("“😀” · 위험도")).to_be_visible()
                    assert not api.get(f"/v1/jobs/{job_id}/resume-plan").json()["available"]
                    page.reload()
                    expect(page.locator("#job-partial")).to_contain_text("잘못된 위치 1곳 제외")
            else:
                expect(page.locator("#transcript-text")).to_have_text("😀원문 그대로")
    finally:
        context.close()
    assert errors == []


def test_browser_shows_all_llm_modes_setup_status_and_180_minute_limit(web):
    page, api, _ = web
    page.goto(str(api.base_url))
    expect(page.locator("#upload-limits")).to_contain_text("최대 180분")
    expect(page.locator("#upload-llm")).to_contain_text("LLM: 사용 안 함")
    page.get_by_role("link", name="모드 설정", exact=True).click()
    expect(page.locator("#llm-provider option")).to_have_count(3)
    expect(page.locator('#llm-provider option[value="ollama"]')).to_have_attribute("disabled", "")
    expect(page.locator('#llm-provider option[value="vertex_gemini"]')).to_have_attribute(
        "disabled", ""
    )
    expect(page.locator("#llm-availability")).to_contain_text("로컬 LLM · Ollama")
    expect(page.locator("#llm-availability")).to_contain_text("외부 LLM · Vertex Gemini")
    expect(page.locator("#llm-availability")).to_contain_text("연결 설정이 필요")
    expect(page.locator("#llm-mode-help")).to_contain_text("Mock에서는 호출하지 않습니다")
    expect(page.locator("#settings-duration")).to_have_text("최대 180분")
    page.get_by_text("LLM 모드 준비 방법", exact=True).click()
    expect(page.get_by_text("var/llm.json", exact=True)).to_be_visible()
    screenshot(page, "settings-llm-unconfigured")


def test_browser_phase_timings_and_json_download_survive_reload(web):
    import json

    page, api, data = web
    job_id = seed(data)
    page.goto(str(api.base_url) + f"/jobs/{job_id}")
    expect(page.locator("#timings-body tr")).to_have_count(4)
    expect(page.locator("#timings-body")).to_contain_text("Mock 처리")
    expect(page.locator("#timings-body")).not_to_contain_text("로컬 전사")
    expect(page.locator("#timings-body")).not_to_contain_text("LLM 위험도 판별")
    expect(page.locator("#timing-worker")).not_to_have_text("미확인")
    timings = page.locator("details.timings-panel")
    assert not timings.evaluate("el => el.open")
    for width, height in [(1440, 900), (390, 844)]:
        page.set_viewport_size({"width": width, "height": height})
        text = page.locator("#transcript-text")
        expect(text).to_be_visible()
        assert text.bounding_box()["y"] < height
        assert text.bounding_box()["y"] < page.locator(".segments-panel").bounding_box()["y"]
        assert page.locator(".segments-panel").bounding_box()["y"] < timings.bounding_box()["y"]
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    timings.locator("summary").click()
    with page.expect_download() as download:
        page.locator("#download-timings").click()
    artifact = download.value
    assert artifact.suggested_filename == f"{job_id}.timings.json"
    recorded = json.loads(Path(artifact.path()).read_text(encoding="utf-8"))
    assert recorded["job_id"] == job_id
    assert recorded["timings"] == api.get(f"/v1/jobs/{job_id}").json()["timings"]
    page.reload()
    expect(page.locator("#timings-body tr")).to_have_count(4)
    screenshot(page, "job-phase-timings")


def test_browser_live_processing_stages_and_long_segment_timecodes(web):
    page, api, data = web
    job_id = seed(data)
    path = f"/v1/jobs/{job_id}"
    job = api.get(path).json()
    job.update(
        duration_ms=10_800_000,
        pipeline_mode="local",
        local_stt_provider="v2",
        llm_provider="vertex_gemini",
        status="running",
        outcome=None,
        progress_percent=None,
        timings=None,
        created_at="2026-11-26T17:32:47.099034Z",
    )
    page.route(f"**{path}", lambda route: route.fulfill(json=job))
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(str(api.base_url) + f"/jobs/{job_id}")
    title = page.locator("#processing-title")
    expect(title).to_have_text("작업을 처리하고 있습니다")
    stages = []
    for key, label in (
        ("local_transcription", "로컬 전사"),
        ("llm_risk", "Vertex Gemini 판별"),
        ("clova_retranscription", "CLOVA 구간 재전사"),
        ("result_save", "결과 파일·DB 저장"),
    ):
        stage = {"stage": key, "status": "running", "started_at": job["created_at"]}
        stages.append(stage)
        job["timings"] = {"stages": stages}
        expect(title).to_have_text(f"{label} 진행 중")
        assert page.locator("#processing-progress").get_attribute("value") is None
        progress_states = {
            "local_transcription": [("whisper", 16, 25, "64%"), ("recheck", 2, 3, "67%")],
            "llm_risk": [("llm", 0, 8, ""), ("llm", 24, 40, "60%")],
            "clova_retranscription": [("clova", 0, 1, ""), ("clova", 2, 3, "67%")],
        }
        for kind, done, total, percentage in progress_states.get(key, []):
            stage["progress"] = {"kind": kind, "completed": done, "total": total, "segments": 7}
            if kind == "llm":
                stage["progress"]["batches"] = 1 if total == 8 else 5
            page.reload()
            expect(page.locator("#processing-percent")).to_have_text(percentage)
            if percentage:
                expect(page.locator("#processing-progress")).to_have_attribute(
                    "value", percentage[:-1]
                )
            else:
                expect(page.locator("#processing-description")).to_contain_text("응답 대기")
                assert page.locator("#processing-progress").get_attribute("value") is None
            if kind == "llm" and percentage:
                expect(page.locator("#processing-description")).to_have_text(
                    "40구간 중 24구간 판별 완료"
                )
                screenshot(page, "job-progress-gemini", full_page=False)
        stage["status"] = "completed"
    segment = {
        "segment_id": "s1",
        "text": "결과",
        "local_text": "결과",
        "original_text": "결과",
        "source": "local",
    }
    page.route(f"**{path}/transcript", lambda route: route.fulfill(json={"text": "결과"}))
    page.route(
        f"**{path}/segments",
        lambda route: route.fulfill(
            json={
                "segments": [
                    segment | {"start_ms": 3_599_000, "end_ms": 3_600_000},
                    segment | {"segment_id": "s2", "start_ms": 3_912_000, "end_ms": 10_800_000},
                ]
            }
        ),
    )
    job.update(status="completed", outcome="success")
    expect(page.locator("#job-result")).to_be_visible()
    expect(page.locator("#job-created")).to_have_text("11. 27. 02:32")
    expect(page.locator("#timings-table th")).to_contain_text(
        ["단계", "상태", "시작 (KST)", "종료 (KST)", "소요 시간"]
    )
    expect(page.locator("#timings-body tr:first-child td:nth-child(3)")).to_have_text(
        "11. 27. 02:32:47"
    )
    assert page.locator("#timings-table").evaluate("el => el.scrollWidth <= el.clientWidth")
    page.locator(".segments-panel > summary").click()
    expect(page.locator(".segment-time")).to_have_text(
        ["00:59:59 – 01:00:00", "01:05:12 – 03:00:00"]
    )
