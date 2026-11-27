"""Multi-file submission and manual resume via real local pages; synthetic media only."""

import socket
from dataclasses import replace

import httpx
import pytest
from conftest import StubInspector, wave_bytes
from fastapi.testclient import TestClient
from playwright.sync_api import expect
from test_browser import browser as browser
from test_browser import screenshot
from test_browser import web as web
from test_llm import select, selected_client
from test_media_integration import FFPROBE, live_server
from test_resume import FailedPublish, failing_second, vertex_worker
from test_vertex import vertex_profile, vertex_response

from stt_service.config import RuntimeConfig
from stt_service.main import create_app
from stt_service.worker import Worker, WorkerStorageError

pytestmark = [pytest.mark.browser, pytest.mark.skipif(not FFPROBE, reason="ffprobe required")]


def audio(name, seconds):
    return dict(name=name, mimeType="audio/wav", buffer=wave_bytes(seconds))


def choose(page, api, files):
    page.goto(str(api.base_url))
    expect(page.locator("#upload-limits")).to_contain_text("WAV")
    page.locator("#audio-file").set_input_files(files)


def test_reselect_requires_original_name_and_size(web):
    page, api, _ = web
    original = audio("A.wav", 0.1)
    choose(page, api, [original])
    page.reload()
    row = page.locator(".upload-item")
    for wrong in [audio("B.wav", 0.1), audio("A.wav", 0.2)]:
        with page.expect_file_chooser() as picker:
            row.get_by_role("button", name="같은 파일 다시 선택").click()
        picker.value.set_files(wrong)
        expect(row).to_have_attribute("data-status", "needs_file")
        expect(page.locator("#upload-error")).to_contain_text("다른 파일")
        expect(page.locator("#submit-upload")).to_be_disabled()
    with page.expect_file_chooser() as picker:
        row.get_by_role("button", name="같은 파일 다시 선택").click()
    picker.value.set_files(original)
    page.locator("#submit-upload").click()
    page.wait_for_url("**/jobs/*")
    assert api.get("/v1/jobs").json()["items"][0]["original_filename"] == "A.wav"


def test_keyboard_remove_follows_remaining_files(web):
    page, api, _ = web
    choose(page, api, [audio(name, 0.1) for name in ["A.wav", "B.wav", "C.wav"]])
    buttons = page.locator("#upload-items [data-action=remove]")
    buttons.nth(1).press("Enter")
    expect(buttons.nth(1)).to_be_focused()
    expect(page.locator(".upload-item-name").nth(1)).to_have_text("2. C.wav")
    page.keyboard.press("Enter")
    expect(buttons.first).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator("#choose-file")).to_be_focused()


def test_clova_consent_expires_with_list_but_survives_receipt_replay(web):
    page, api, _ = web
    settings = api.get("/v1/admin/settings").json()
    settings.update(cloud_stt_provider="clova", budget_ratio=0.5)
    page.route("**/v1/admin/settings", lambda route: route.fulfill(json=settings))
    first, second = audio("A.wav", 0.1), audio("B.wav", 0.2)
    choose(page, api, [first])
    consent = page.locator("#confirm-clova-audio")
    submit = page.locator("#submit-upload")
    consent.check()
    page.locator("#audio-file").set_input_files(second)
    expect(consent).not_to_be_checked()
    consent.check()
    page.locator("#remove-file").click()
    page.locator("#audio-file").set_input_files(second)
    expect(submit).to_be_disabled()
    consent.check()
    attempts = []

    def lose_receipt(route):
        request = route.request
        attempts.append((request.headers["idempotency-key"], request.post_data_buffer))
        route.abort()

    page.route("**/v1/jobs", lose_receipt)
    submit.click()
    expect(page.locator("[data-status=uncertain]")).to_be_visible()
    page.reload()
    expect(page.locator("[data-status=needs_file]")).to_be_visible()
    page.locator("#audio-file").set_input_files(second)
    expect(consent).not_to_be_checked()
    submit.click()
    expect(page.locator("[data-status=uncertain]")).to_be_visible()
    assert len(attempts) == 2
    assert attempts[0][0] == attempts[1][0]
    assert all(b'name="confirm_clova_audio"\r\n\r\ntrue' in body for _, body in attempts)


def test_multi_order_interleaving_and_per_file_settings(web):
    page, api, _ = web
    choose(page, api, [audio("Z.wav", 0.1), audio("A.wav", 0.2), audio("M.wav", 0.3)])
    records = page.evaluate("JSON.parse(sessionStorage.getItem('capstone.stt.uploads.v2'))")
    keys = [item["key"] for item in records]
    seen, accepted = [], []

    def send(route):
        seen.append(route.request.headers["idempotency-key"])
        response = route.fetch()
        assert response.status == 202
        accepted.append(response.json()["job_id"])
        if len(seen) == 1:
            interleaved = api.post("/v1/jobs", files={"file": ("X.wav", wave_bytes(0.4))})
            assert interleaved.status_code == 202
            assert (
                api.patch(
                    "/v1/admin/settings", json={"expected_revision": 1, "budget_ratio": 0.2}
                ).status_code
                == 200
            )
        route.fulfill(response=response)

    page.route("**/v1/jobs", send)
    page.locator("#submit-upload").click()
    expect(page.locator('.upload-item[data-status="accepted"]')).to_have_count(3)
    assert seen == keys
    expect(page.locator(".upload-item-name")).to_have_text(["1. Z.wav", "2. A.wav", "3. M.wav"])
    jobs = sorted(api.get("/v1/jobs").json()["items"], key=lambda x: x["queue_sequence"])
    assert [item["original_filename"] for item in jobs] == ["Z.wav", "X.wav", "A.wav", "M.wav"]
    assert [
        api.get(f"/v1/jobs/{identifier}").json()["settings_revision"] for identifier in accepted
    ] == [1, 2, 2]
    expect(page.locator("#upload-items")).to_contain_text("MOCK · LLM 사용 안 함")
    assert page.url.rstrip("/") == str(api.base_url).rstrip("/")
    screenshot(page, "multi-desktop")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    screenshot(page, "multi-narrow")
    page.reload()
    expect(page.locator('.upload-item[data-status="accepted"]')).to_have_count(3)
    assert page.locator('.upload-item [data-action="retry"]').count() == 0


def test_multi_invalid_and_duplicate_do_not_block_other_files(web):
    page, api, _ = web
    choose(
        page,
        api,
        [
            audio("first.wav", 0.1),
            dict(name="bad.txt", mimeType="text/plain", buffer=b"x"),
            audio("same.wav", 0.1),
            audio("last.wav", 0.2),
        ],
    )
    page.locator("#submit-upload").click()
    expect(page.locator('.upload-item[data-status="accepted"]')).to_have_count(2)
    expect(page.locator('.upload-item[data-status="invalid"]')).to_have_count(1)
    duplicate = page.locator('.upload-item[data-status="duplicate"]')
    expect(duplicate).to_have_count(1)
    assert len(api.get("/v1/jobs").json()["items"]) == 2
    duplicate.locator('[data-action="rerun"]').click()
    assert len(api.get("/v1/jobs").json()["items"]) == 2
    page.locator("#submit-upload").click()
    expect(page.locator('.upload-item[data-status="accepted"]')).to_have_count(3)
    assert len(api.get("/v1/jobs").json()["items"]) == 3


def test_restored_settings_revalidate_selected_files_and_flag_failed_receipts(web):
    page, api, _ = web
    page.route("**/v1/admin/settings", lambda route: route.abort())
    page.goto(str(api.base_url))
    expect(page.locator("#retry-upload-config")).to_be_visible()
    page.locator("#audio-file").set_input_files(
        [
            audio("good.wav", 0.1),
            dict(name="broken.wav", mimeType="audio/wav", buffer=b"synthetic invalid stream"),
        ]
    )
    expect(page.locator("#submit-upload")).to_be_disabled()
    page.unroute("**/v1/admin/settings")
    page.locator("#retry-upload-config").click()
    expect(page.locator("#submit-upload")).to_be_enabled()
    page.locator("#submit-upload").click()
    summary = page.locator("#upload-batch-summary")
    expect(summary).to_contain_text("접수 완료 1개 · 개별 확인 1개")
    row = page.locator(".upload-item").filter(has_text="broken.wav")
    expect(row).to_contain_text("음성 검사 실패")
    error_job = api.get("/v1/jobs", params={"q": "broken.wav"}).json()["items"][0]
    assert error_job["outcome"] == "failure"
    expect(row.locator("a")).to_have_attribute("href", "/jobs/" + error_job["job_id"])
    page.reload()
    expect(summary).to_contain_text("개별 확인 1개")


def test_multi_capacity_pause_keeps_remaining_files_and_never_auto_posts(web):
    page, api, data = web
    with TestClient(
        create_app(RuntimeConfig(data_dir=data), StubInspector()), base_url="http://127.0.0.1"
    ) as source:
        old = [
            source.post(
                "/v1/jobs", files={"file": (f"old-{i}.wav", f"synthetic-{i}".encode())}
            ).headers["location"]
            for i in range(9)
        ]
    choose(page, api, [audio("one.wav", 0.1), audio("two.wav", 0.2), audio("three.wav", 0.3)])
    page.locator("#submit-upload").click()
    expect(page.locator('.upload-item[data-status="accepted"]')).to_have_count(1)
    expect(page.locator("#upload-pause-note")).to_be_visible()
    count = len(api.get("/v1/jobs").json()["items"])
    page.wait_for_timeout(2200)
    assert len(api.get("/v1/jobs").json()["items"]) == count == 10
    assert page.locator(".upload-item").count() == 3
    for path in old[:2]:
        assert api.post(path + "/cancel").status_code == 200
    expect(page.locator("#submit-upload")).to_be_enabled()
    page.locator("#submit-upload").click()
    expect(page.locator('.upload-item[data-status="accepted"]')).to_have_count(3)
    assert api.get("/v1/queue").json()["queued_count"] == 10


def test_multi_user_pause_finishes_current_intake_and_preserves_later_order(web):
    page, api, _ = web
    choose(page, api, [audio("one.wav", 0.1), audio("two.wav", 0.2)])
    held = []
    page.route("**/v1/jobs", lambda route: held.append(route))
    page.locator("#submit-upload").click()
    expect(page.locator('.upload-item[data-status="sending"]')).to_have_count(1)
    page.locator("#pause-uploads").click()
    assert len(held) == 1
    held[0].continue_()
    expect(page.locator('.upload-item[data-status="accepted"]')).to_have_count(1)
    expect(page.locator('.upload-item[data-status="ready"]')).to_have_count(1)
    page.unroute("**/v1/jobs")
    page.locator("#submit-upload").click()
    expect(page.locator('.upload-item[data-status="accepted"]')).to_have_count(2)


def test_multi_lost_receipt_and_reload_reuse_each_key_without_audio_storage(web):
    page, api, _ = web
    files = [audio("one.wav", 0.1), audio("two.wav", 0.2)]
    choose(page, api, files)
    original = page.evaluate("JSON.parse(sessionStorage.getItem('capstone.stt.uploads.v2'))")

    def lose(route):
        assert route.fetch().status == 202
        route.abort()

    page.route("**/v1/jobs", lose)
    page.locator("#submit-upload").click()
    expect(page.locator('.upload-item[data-status="uncertain"]')).to_have_count(1)
    assert len(api.get("/v1/jobs").json()["items"]) == 1
    page.unroute("**/v1/jobs")
    page.reload()
    expect(page.locator('.upload-item[data-status="needs_file"]')).to_have_count(2)
    restored = page.evaluate("JSON.parse(sessionStorage.getItem('capstone.stt.uploads.v2'))")
    assert [x["key"] for x in restored] == [x["key"] for x in original]
    assert all("file" not in x and "buffer" not in x for x in restored)
    page.locator("#audio-file").set_input_files(files)
    page.locator("#submit-upload").click()
    expect(page.locator('.upload-item[data-status="accepted"]')).to_have_count(2)
    assert len(api.get("/v1/jobs").json()["items"]) == 2


def test_resume_ui_lost_receipt_reload_and_publish_only(web):
    page, api, data = web
    config = RuntimeConfig(data_dir=data)
    with TestClient(create_app(config, StubInspector()), base_url="http://127.0.0.1") as source:
        parent = source.post("/v1/jobs", files={"file": ("failed.wav", b"synthetic")}).headers[
            "location"
        ]
        with Worker(config, inspector=StubInspector(), files=FailedPublish(data)) as worker:
            with pytest.raises(WorkerStorageError):
                worker.run_once()
    before = api.get(parent).json()
    page.goto(str(api.base_url) + parent.replace("/v1/jobs/", "/jobs/"))
    page.locator("#check-resume").click()
    expect(page.locator("#resume-reuse")).to_contain_text("검증된 최종 후보")
    expect(page.locator("#resume-external")).to_contain_text("추가 외부 요청이 없습니다")
    expect(page.locator("#resume-consent")).to_be_hidden()
    screenshot(page, "resume-save-desktop")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    screenshot(page, "resume-save-narrow")
    keys = []

    def lose(route):
        keys.append(route.request.headers["idempotency-key"])
        assert route.fetch().status == 202
        route.abort()

    page.route("**/resume", lose)
    page.locator("#submit-resume").click()
    expect(page.locator("#resume-pending-note")).to_be_visible()
    expect(page.locator("#resume-error")).to_be_visible()
    page.unroute("**/resume")
    page.reload()
    expect(page.locator("#submit-resume")).to_have_text("이전 재개 요청 확인·재전송")
    seen = []
    page.on(
        "request",
        lambda request: (
            seen.append(request.headers["idempotency-key"])
            if request.method == "POST" and request.url.endswith("/resume")
            else None
        ),
    )
    page.locator("#submit-resume").click()
    page.wait_for_url("**/jobs/*")
    expect(page.locator("#job-state")).to_have_text("대기")
    assert seen == keys
    child_path = "/v1/jobs/" + page.url.rsplit("/", 1)[-1]
    assert api.get(child_path).json()["parent_job_id"] == before["job_id"]
    with Worker(config, inspector=StubInspector()) as worker:
        worker.processor.pipeline.process = lambda _: pytest.fail("Saved candidate must be reused")
        worker.run_once()
    expect(page.locator("#job-state")).to_have_text("성공", timeout=10000)
    assert api.get(parent).json() == before


def test_vertex_resume_ui_requires_explicit_scope_consent(tmp_path, browser, monkeypatch):
    base, pipeline, _ = failing_second(tmp_path)
    config = replace(
        base, local_llm=None, vertex_llm=vertex_profile(batch_size=1, max_requests_per_job=8)
    )
    calls = []

    def respond(request):
        calls.append(request)
        return (
            httpx.Response(200, json=vertex_response(request))
            if len(calls) == 1
            else httpx.Response(503)
        )

    with selected_client(config) as source:
        select(source, "vertex_gemini")
        path = source.post("/v1/jobs", files={"file": ("fixture.wav", b"synthetic")}).headers[
            "location"
        ]
        with vertex_worker(config, pipeline.local.process, respond) as worker:
            worker.run_once()
    for field, variable in (
        ("local_engine", "STT_LOCAL_ENGINE_CONFIG"),
        ("vertex_llm", "STT_VERTEX_CONFIG"),
    ):
        target = tmp_path / f"{field}.json"
        target.write_text(getattr(config, field).model_dump_json(), encoding="utf-8")
        monkeypatch.setenv(variable, str(target))
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        port = candidate.getsockname()[1]
    context = browser.new_context(viewport={"width": 1440, "height": 1080})
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        with live_server(config.data_dir, port) as api:
            page.goto(str(api.base_url) + path.replace("/v1/jobs/", "/jobs/"))
            page.locator("#check-resume").click()
            expect(page.locator("#resume-external")).to_contain_text("추가 Vertex 시도 최대 2회")
            expect(page.locator("#resume-external")).to_contain_text("추가 금액 미확인")
            expect(page.locator("#submit-resume")).to_be_disabled()
            assert len(calls) == 2
            page.locator("#confirm-resume-external").check()
            expect(page.locator("#submit-resume")).to_be_enabled()
            screenshot(page, "resume-vertex-desktop")
            page.set_viewport_size({"width": 390, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            screenshot(page, "resume-vertex-narrow")
            page.locator("#submit-resume").click()
            page.wait_for_url("**/jobs/*")
            expect(page.locator("#job-state")).to_have_text("대기")
            assert len(api.get("/v1/jobs").json()["items"]) == 2 and len(calls) == 2
        assert errors == []
    finally:
        context.close()
