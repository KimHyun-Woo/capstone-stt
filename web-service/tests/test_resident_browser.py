import socket

import pytest
from playwright.sync_api import expect
from test_browser import browser as browser_fixture
from test_media_integration import FFPROBE, live_server
from test_resident_engine import profile

from stt_service.domain.llm import OllamaRiskConfig

pytestmark = [pytest.mark.browser, pytest.mark.skipif(not FFPROBE, reason="ffprobe required")]
browser = browser_fixture


def test_resident_setting_allows_llm_and_persists_selected_provider(tmp_path, browser, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    engine = tmp_path / "resident.json"
    engine.write_text(profile(tmp_path).model_dump_json(), encoding="utf-8")
    (data / "llm.json").write_text(OllamaRiskConfig(model="TEST DOUBLE").model_dump_json())
    monkeypatch.setenv("STT_LOCAL_ENGINE_CONFIG", str(engine))
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        port = candidate.getsockname()[1]
    context = browser.new_context(viewport={"width": 1280, "height": 900}, locale="ko-KR")
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        with live_server(data, port) as api:
            page.goto(str(api.base_url) + "/settings")
            page.locator("#local-provider").select_option("resident")
            expect(page.locator("#local-provider option:checked")).to_have_text(
                "로컬 STT · 상주 워커"
            )
            expect(page.locator("#llm-provider")).to_be_enabled()
            page.locator("#llm-provider").select_option("ollama")
            page.locator("#save-settings").click()
            expect(page.locator("#settings-success")).to_be_visible()
            assert api.get("/v1/admin/settings").json()["local_stt_provider"] == "resident"
            page.reload()
            expect(page.locator("#local-provider")).to_have_value("resident")
            expect(page.locator("#llm-provider")).to_have_value("ollama")
            page.locator("#local-provider").select_option("mock")
            expect(page.locator("#llm-provider")).to_be_disabled()
            expect(page.locator("#llm-provider")).to_have_value("none")
    finally:
        context.close()
    assert errors == []
