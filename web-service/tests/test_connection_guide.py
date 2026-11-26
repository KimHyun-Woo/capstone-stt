"""Guided provider setup using fake credentials, local checks and HTTP doubles only."""

import socket
from urllib.parse import urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from playwright.sync_api import expect
from test_browser import browser as browser
from test_browser import screenshot
from test_browser import web as web
from test_connections import KEY, URL
from test_local_v2 import profile as v2_profile
from test_media_integration import FFPROBE, live_server

from stt_service.config import RuntimeConfig
from stt_service.main import create_app

pytestmark = [pytest.mark.browser, pytest.mark.skipif(not FFPROBE, reason="ffprobe required")]


@pytest.fixture(autouse=True)
def isolated_adc(monkeypatch, tmp_path):
    # Never inspect the developer's real ADC while exercising the missing-login guide.
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(tmp_path / "absent-adc.json"))


def open_guide(page, api, provider="vertex", auth="api_key"):
    page.goto(str(api.base_url) + "/settings")
    expect(page.locator("#connections-message")).to_contain_text("저장·설정 검사")
    expect(page.locator("#connection-guide")).not_to_be_visible()
    page.locator("#start-connection-guide").click()
    expect(page.locator("#guide-next")).to_be_disabled()
    page.locator(f'input[name="guide-provider"][value="{provider}"]').check()
    page.locator("#guide-next").click()
    if provider == "vertex":
        expect(page.locator("#guide-next")).to_be_disabled()
        page.locator(f'input[name="guide-auth"][value="{auth}"]').check()


def enter_profile(page, provider="vertex", auth="api_key", *, allow_clova_jobs=False):
    page.locator("#guide-next").click()
    expect(page.locator("#connection-guide")).to_have_attribute("data-step", "3")
    if provider == "vertex":
        page.locator("#vertex-model").fill("gemini-test")
        if auth == "api_key":
            page.locator("#vertex-secret").fill(KEY)
        else:
            page.locator("#vertex-project").fill("test-project")
        page.locator("#vertex-export").check()
    else:
        page.locator("#clova-url").fill(URL)
        page.locator("#clova-secret").fill(KEY)
        page.locator("#clova-export").check()
        expect(page.locator("#clova-job-export")).not_to_be_checked()
        if allow_clova_jobs:
            page.locator("#clova-job-export").check()
    expect(page.locator("#guide-next")).to_be_disabled()
    page.locator(f"#{provider}-save").click()
    expect(page.locator(f"#{provider}-version option")).to_have_count(1)
    expect(page.locator(f"#{provider}-secret")).to_have_value("")
    expect(page.locator("#guide-next")).to_be_enabled()


def local_check(page, provider="vertex"):
    page.locator("#guide-next").click()
    expect(page.locator("#guide-next")).to_be_disabled()
    page.locator(f"#{provider}-check").click()
    expect(page.locator("#guide-check-result")).to_contain_text("로컬 검사 통과")
    expect(page.locator("#guide-next")).to_be_enabled()


@pytest.mark.parametrize("viewport", [(1280, 720), (390, 844), (844, 390)])
def test_guide_long_content_scrolls_inside_viewport_with_controls_visible(web, viewport):
    page, api, _ = web
    width, height = viewport
    page.set_viewport_size({"width": width, "height": height})
    open_guide(page, api, auth="adc")
    dialog = page.locator("#connection-guide")
    body = dialog.locator(".guide-body")
    for selector in ("#connection-guide", "#close-connection-guide", ".guide-footer"):
        bounds = page.locator(selector).bounding_box()
        assert bounds is not None
        assert 0 <= bounds["y"] and bounds["y"] + bounds["height"] <= height
        assert 0 <= bounds["x"] and bounds["x"] + bounds["width"] <= width
    assert body.evaluate("node => node.scrollHeight > node.clientHeight")
    body.evaluate("node => node.scrollTop = node.scrollHeight")
    assert body.evaluate("node => node.scrollTop > 0")
    # Scrolling beyond the dialog must not scroll the settings page behind it.
    page_scroll = page.evaluate("scrollY")
    page.mouse.move(2, 2)
    page.mouse.wheel(0, 600)
    page.evaluate("new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
    assert page.evaluate("scrollY") == page_scroll
    assert dialog.evaluate("node => node.scrollHeight <= node.clientHeight")
    screenshot(page, f"guide-contained-{width}x{height}", full_page=False)
    page.locator("#guide-next").click()
    expect(dialog).to_have_attribute("data-step", "3")
    assert body.evaluate("node => node.scrollTop") == 0
    page.keyboard.press("Escape")
    expect(dialog).not_to_be_visible()
    expect(page.locator("#start-connection-guide")).to_be_focused()
    page.mouse.move(width // 2, height // 2)
    page.mouse.wheel(0, 600)
    page.wait_for_function("before => scrollY > before", arg=page_scroll)


def test_guide_explains_both_auth_paths_without_requests_and_restores_dom(web):
    page, api, _ = web
    posts = []
    page.on("request", lambda request: posts.append(request.url) if request.method == "POST" else None)
    open_guide(page, api, auth="adc")
    expect(page.locator('[data-guide-path="vertex-adc"]')).to_contain_text("서버 PC")
    expect(page.locator("#guide-adc-command")).to_contain_text("application-default login")
    for link in page.locator('[data-guide-path="vertex-adc"] a').all():
        assert link.get_attribute("href").startswith("https://")
        assert "noopener" in link.get_attribute("rel")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.locator("#connection-guide").evaluate("node => node.scrollWidth <= node.clientWidth")
    screenshot(page, "guide-adc-narrow")
    page.locator('input[name="guide-auth"][value="api_key"]').check()
    expect(page.locator('[data-guide-path="vertex-api_key"]')).to_contain_text("AI Studio")
    expect(page.locator("#guide-google-cost")).to_contain_text("$300")
    page.keyboard.press("Escape")
    expect(page.locator("#connection-guide")).not_to_be_visible()
    expect(page.locator("#start-connection-guide")).to_be_focused()
    for prefix in ("vertex", "clova"):
        expect(page.locator(f".connections-panel #{prefix}-connection")).to_have_count(1)
    assert posts == []


def test_guide_vertex_requires_registration_and_local_check_but_probe_is_optional(web):
    page, api, _ = web
    before = api.get("/v1/admin/settings").json()
    calls = []
    page.on("request", lambda request: calls.append(request.url) if request.method == "POST" else None)
    open_guide(page, api)
    enter_profile(page)
    page.locator("#vertex-model").fill("gemini-edited")
    expect(page.locator("#guide-next")).to_be_disabled()
    page.locator("#vertex-model").fill("gemini-test")
    local_check(page)
    expect(page.locator("#guide-test-policy")).to_contain_text("실제 API 시험은 선택")
    expect(page.locator("#guide-check-result")).to_contain_text("권한은 미검증")
    screenshot(page, "guide-local-check-desktop")
    page.locator("#guide-next").click()
    expect(page.locator("#guide-finish")).to_be_disabled()
    page.locator("#vertex-publish").click()
    expect(page.locator("#guide-apply-result")).to_contain_text("로컬 STT 실행체 설정이 필요")
    expect(page.locator("#guide-finish")).to_be_enabled()
    screenshot(page, "guide-vertex-applied-desktop")
    page.locator("#guide-open-processing").click()
    expect(page.locator("#connection-guide")).not_to_be_visible()
    expect(page.locator("#local-provider")).to_be_focused()
    assert api.get("/v1/admin/settings").json()["llm_provider"] == before["llm_provider"]
    assert len(calls) == 3 and not any(url.endswith("/probe") for url in calls)
    assert KEY not in page.content()
    assert KEY not in page.evaluate("JSON.stringify(sessionStorage) + JSON.stringify(localStorage)")
    # Reopening uses the original form, with no duplicated request handlers or secret fields.
    page.locator("#start-connection-guide").click()
    page.locator('input[name="guide-provider"][value="vertex"]').check()
    page.locator("#guide-next").click()
    page.locator('input[name="guide-auth"][value="api_key"]').check()
    page.locator("#guide-next").click()
    expect(page.locator("#guide-next")).to_be_enabled()
    page.locator("#vertex-secret").fill(KEY + "_UNSAVED")
    expect(page.locator("#guide-next")).to_be_disabled()
    page.locator("#close-connection-guide").click()
    expect(page.locator("#vertex-secret")).to_have_value("")
    expect(page.locator(".connections-panel #vertex-connection")).to_have_count(1)
    assert len(calls) == 3


def test_guide_adc_failure_blocks_apply_and_explains_registering_after_login(web):
    page, api, _ = web
    open_guide(page, api, auth="adc")
    enter_profile(page, auth="adc")
    page.locator("#guide-next").click()
    page.locator("#vertex-check").click()
    expect(page.locator("#guide-check-result")).to_contain_text("로컬 검사 실패")
    expect(page.locator("#guide-next")).to_be_disabled()
    expect(page.locator("#guide-trouble-text")).to_contain_text("새 연결 버전")
    page.locator("#guide-troubleshooting").evaluate("node => node.open = true")
    screenshot(page, "guide-adc-failed-desktop")
    page.locator("#guide-back").click()
    page.locator("#guide-back").click()
    page.locator('input[name="guide-auth"][value="api_key"]').check()
    page.locator("#guide-next").click()
    page.locator("#vertex-secret").fill(KEY)
    page.locator("#vertex-save").click()
    expect(page.locator("#vertex-version option")).to_have_count(2)
    local_check(page)


def test_guide_clova_designates_connection_without_enabling_regular_stt(web):
    page, api, _ = web
    open_guide(page, api, provider="clova")
    expect(page.locator('[data-guide-path="clova"]')).to_contain_text("설정 → 연동 정보")
    expect(page.locator("#guide-auth-choices")).not_to_be_visible()
    enter_profile(page, provider="clova")
    expect(page.locator("#clova-url")).to_have_value("")
    local_check(page, provider="clova")
    page.locator("#guide-next").click()
    page.locator("#clova-publish").click()
    expect(page.locator("#guide-apply-result")).to_contain_text("일반 작업에서 CLOVA")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.locator("#connection-guide").evaluate("node => node.scrollWidth <= node.clientWidth")
    screenshot(page, "guide-clova-complete-narrow")
    page.locator("#guide-open-processing").click()
    expect(page.locator("#connection-guide")).not_to_be_visible()
    expect(page.locator("#cloud-provider")).to_be_disabled()
    assert api.get("/v1/admin/settings").json()["cloud_stt_provider"] == "mock"
    assert KEY not in page.content() and URL not in page.content()


def test_guide_clova_v2_processing_link_and_budget_warning(browser, tmp_path, monkeypatch):
    profile = tmp_path / "engine.json"
    profile.write_text(v2_profile(tmp_path).model_dump_json(), encoding="utf-8")
    monkeypatch.setenv("STT_LOCAL_ENGINE_CONFIG", str(profile))
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        port = candidate.getsockname()[1]
    context = browser.new_context()
    page = context.new_page()
    try:
        with live_server(tmp_path / "data", port) as api:
            initial = api.patch(
                "/v1/admin/settings", json={"expected_revision": 1, "budget_ratio": 0}
            )
            assert initial.status_code == 200, initial.text
            open_guide(page, api, provider="clova")
            enter_profile(page, provider="clova", allow_clova_jobs=True)
            local_check(page, provider="clova")
            page.locator("#guide-next").click()
            page.locator("#clova-publish").click()
            expect(page.locator("#guide-apply-result")).to_contain_text("v2 또는 상주 워커와 CLOVA")
            original = api.get("/v1/admin/settings").json()
            assert original["cloud_stt_provider"] == "mock"
            page.locator("#guide-open-processing").click()
            expect(page.locator("#connection-guide")).not_to_be_visible()
            page.locator("#local-provider").select_option("v2")
            page.locator("#cloud-provider").select_option("clova")
            expect(page.locator("#clova-budget-warning")).to_contain_text(
                "CLOVA를 호출하지 않습니다"
            )
            page.locator("#save-settings").click()
            expect(page.locator("#settings-success")).to_contain_text(
                "0%여서 CLOVA는 호출하지 않습니다"
            )
            saved = api.get("/v1/admin/settings").json()
            assert saved["cloud_stt_provider"] == "clova" and saved["budget_ratio"] == 0
            page.locator("#budget-percent").fill("29.1")
            expect(page.locator("#clova-budget-warning")).to_be_hidden()
            page.locator("#save-settings").click()
            expect(page.locator("#settings-success")).to_contain_text("설정을 저장했습니다")
            assert api.get("/v1/admin/settings").json()["budget_ratio"] == 0.291
            expect(page.locator("#budget-percent")).to_have_value("29.1")
    finally:
        context.close()


def test_guide_blocks_escape_and_duplicate_actions_during_local_check(web):
    page, api, _ = web
    open_guide(page, api)
    enter_profile(page)
    page.locator("#guide-next").click()
    pending = []
    page.route("**/v1/admin/connections/vertex_gemini/*/check", lambda route: pending.append(route))
    page.locator("#vertex-check").click()
    expect(page.locator("#close-connection-guide")).to_be_disabled()
    expect(page.locator("#vertex-check")).to_be_disabled()
    expect(page.locator("#guide-back")).to_be_disabled()
    page.keyboard.press("Escape")
    expect(page.locator("#connection-guide")).to_be_visible()
    assert len(pending) == 1
    pending[0].continue_()
    expect(page.locator("#guide-check-result")).to_contain_text("로컬 검사 통과")
    page.keyboard.press("Escape")
    expect(page.locator("#connection-guide")).not_to_be_visible()


def test_guide_probe_failure_is_explicit_optional_and_reuses_request_key(web):
    page, api, data = web
    open_guide(page, api)
    enter_profile(page)
    local_check(page)
    page.locator("#vertex-connection .connection-probe summary").click()
    expect(page.locator("#vertex-probe")).to_be_disabled()
    calls = []
    app = create_app(RuntimeConfig(data_dir=data))

    def respond(request):
        calls.append(request)
        return httpx.Response(403)

    app.state.connections.transport = httpx.MockTransport(respond)
    with TestClient(app, base_url=str(api.base_url)) as source:

        def forward(route):
            incoming = route.request
            full = incoming.all_headers()
            headers = {
                name: full[name]
                for name in ("content-type", "origin", "cookie", "x-stt-csrf", "idempotency-key")
                if name in full
            }
            result = source.post(
                urlsplit(incoming.url).path, content=incoming.post_data_buffer, headers=headers
            )
            route.fulfill(
                status=result.status_code, body=result.content, content_type="application/json"
            )

        page.route("**/v1/admin/connections/vertex_gemini/*/probe", forward)
        page.locator("#vertex-probe-export").check()
        expect(page.locator("#vertex-probe")).to_be_disabled()
        page.locator("#vertex-probe-cost").check()
        page.locator("#vertex-probe").click()
        expect(page.locator("#guide-check-result")).to_contain_text("최근 실제 시험: failed")
        expect(page.locator("#guide-next")).to_be_enabled()
        assert len(calls) == 1
        page.locator("#vertex-probe").click()
        expect(page.locator("#close-connection-guide")).to_be_enabled()
        assert len(calls) == 1
        page.locator("#guide-next").click()
        page.locator("#vertex-publish").click()
        expect(page.locator("#guide-finish")).to_be_enabled()
