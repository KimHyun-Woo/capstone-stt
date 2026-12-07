"""Connection settings UI. Fake keys; explicit probes are forwarded to HTTP doubles."""

from urllib.parse import urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from playwright.sync_api import expect
from test_browser import browser as browser
from test_browser import screenshot
from test_browser import web as web
from test_connections import KEY, URL
from test_media_integration import FFPROBE

from stt_service.config import RuntimeConfig
from stt_service.main import create_app

pytestmark = [pytest.mark.browser, pytest.mark.skipif(not FFPROBE, reason="ffprobe required")]


@pytest.mark.parametrize("provider", ["vertex", "clova"])
def test_edited_connection_must_be_registered_before_apply(web, provider):
    page, api, _ = web
    page.goto(str(api.base_url) + "/settings")
    page.locator(f"#{provider}-tab").click()
    if provider == "vertex":
        page.locator("#vertex-auth").select_option("api_key")
        page.locator("#vertex-model").fill("gemini-original")
        permission = page.locator("#vertex-export")
    else:
        page.locator("#clova-url").fill(URL)
        permission = page.locator("#clova-job-export")
    page.locator(f"#{provider}-secret").fill(KEY)
    permission.check()
    page.locator(f"#{provider}-save").click()
    versions = page.locator(f"#{provider}-version option")
    expect(versions).to_have_count(1)
    permission.uncheck()
    if provider == "vertex":
        page.locator("#vertex-model").fill("gemini-edited")
    publish = page.locator(f"#{provider}-publish")
    expect(publish).to_be_disabled()
    expect(page.locator(f"#{provider}-apply-target")).to_contain_text("새 버전 등록")
    page.locator(f"#{provider}-reuse").check()
    page.locator(f"#{provider}-save").click()
    expect(versions).to_have_count(2)
    page.locator(f"#{provider}-check").click()
    expect(page.locator(f"#{provider}-check-state")).to_have_text("로컬 검사 통과")
    expect(page.locator(f"#{provider}-apply-target")).to_contain_text("전송 차단")
    publish.click()
    expect(page.locator(f"#{provider}-apply-state")).to_have_text("이 버전 적용 중")
    page.reload()
    page.locator(f"#{provider}-tab").click()
    expect(versions).to_have_count(2)
    expect(permission).not_to_be_checked()
    if provider == "vertex":
        expect(page.locator("#vertex-model")).to_have_value("gemini-edited")


def test_connection_ui_registers_checks_rotates_and_never_returns_secrets(web):
    page, api, _ = web
    page.goto(str(api.base_url) + "/settings")
    expect(page.locator("#connections-message")).to_contain_text(
        "저장·설정 검사는 모델을 호출하지 않습니다"
    )
    page.locator("#vertex-auth").select_option("api_key")
    expect(page.locator("#vertex-project")).to_be_disabled()
    page.locator("#vertex-model").fill("gemini-test")
    page.locator("#vertex-secret").fill(KEY)
    page.locator("#vertex-export").check()
    page.locator("#vertex-save").click()
    expect(page.locator("#vertex-version option")).to_have_count(1)
    expect(page.locator("#connections-message")).to_contain_text("연결 버전을 등록했습니다")
    expect(page.locator("#vertex-secret")).to_have_value("")
    expect(page.locator("#vertex-connection-state")).to_contain_text("등록·미검증")
    page.locator("#vertex-check").click()
    expect(page.locator("#connections-message")).to_contain_text("권한 검증은 수행하지 않았습니다")
    page.locator("#vertex-publish").click()
    expect(page.locator("#vertex-version option")).to_contain_text("적용 중")
    expect(page.locator("#connections-message")).to_contain_text("연결 버전을 적용했습니다")
    assert KEY not in page.locator("body").inner_text()
    page.reload()
    expect(page.locator("#vertex-version option")).to_have_count(1)
    expect(page.locator("#vertex-secret")).to_have_value("")
    page.locator("#vertex-secret").fill(KEY + "_NEW")
    page.locator("#vertex-save").click()
    expect(page.locator("#vertex-version option")).to_have_count(2)
    page.locator("#vertex-disable").click()
    expect(page.locator("#connections-message")).to_contain_text("연결 사용을 중지했습니다")
    expect(page.locator("#clova-panel")).to_be_hidden()
    page.locator("#vertex-tab").press("ArrowRight")
    expect(page.locator("#clova-tab")).to_be_focused()
    expect(page.locator("#clova-tab")).to_have_attribute("aria-selected", "true")
    expect(page.locator("#vertex-panel")).to_be_hidden()
    expect(page.locator("#clova-panel")).to_be_visible()
    page.locator("#clova-url").fill(URL)
    page.locator("#clova-secret").fill(KEY)
    page.locator("#clova-export").check()
    page.locator("#clova-save").click()
    expect(page.locator("#clova-version option")).to_have_count(1)
    expect(page.locator("#clova-url")).to_have_value("")
    expect(page.locator("#clova-secret")).to_have_value("")
    expect(page.locator("#clova-job-export")).not_to_be_checked()
    expect(page.locator("#connections-message")).to_contain_text("작업 음성 전송을 허용한 버전")
    expect(page.locator("#clova-connection-state")).to_contain_text("적용한 연결 버전 없음")
    expect(page.locator("#clova-connection-hint")).to_contain_text(
        "작업 음성 전송을 허용한 연결 버전"
    )
    assert KEY not in page.content() and URL not in page.content()
    screenshot(page, "connections-desktop")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    screenshot(page, "connections-narrow")


def test_connection_ui_requires_probe_consent_and_keeps_one_request_after_reload(web):
    page, api, data = web
    page.goto(str(api.base_url) + "/settings")
    expect(page.locator("#connections-message")).to_contain_text("저장·설정 검사")
    page.locator("#vertex-auth").select_option("api_key")
    page.locator("#vertex-model").fill("gemini-test")
    page.locator("#vertex-secret").fill(KEY)
    page.locator("#vertex-export").check()
    page.locator("#vertex-save").click()
    expect(page.locator("#vertex-version option")).to_have_count(1)
    page.locator("#vertex-connection .connection-probe summary").click()
    expect(page.locator("#vertex-probe")).to_be_disabled()
    calls = []
    config = RuntimeConfig(data_dir=data)
    app = create_app(config)

    def respond(request):
        calls.append(request)
        assert request.headers["x-goog-api-key"] == KEY
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": "OK"}]}}],
                "usageMetadata": {"totalTokenCount": 3},
            },
        )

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
        expect(page.locator("#vertex-probe-state")).to_contain_text("response_received")
        assert len(calls) == 1
        page.locator("#vertex-probe").click()
        expect(page.locator("#reload-connections")).to_be_enabled()
        assert len(calls) == 1
        page.reload()
        expect(page.locator("#vertex-version option")).to_have_count(1)
        page.locator("#vertex-connection .connection-probe summary").click()
        page.locator("#vertex-probe-export").check()
        page.locator("#vertex-probe-cost").check()
        page.locator("#vertex-probe").click()
        expect(page.locator("#vertex-probe-state")).to_contain_text("response_received")
        assert len(calls) == 1
        assert KEY not in page.evaluate("JSON.stringify(sessionStorage)")
        page.locator("#vertex-new-probe").click()
        expect(page.locator("#vertex-probe")).to_be_disabled()
        assert len(calls) == 1
        screenshot(page, "connection-probe-confirmation")
