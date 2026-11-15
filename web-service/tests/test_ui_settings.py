from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from test_local_v1 import profile
from test_vertex import vertex_profile

from stt_service.domain.llm import OllamaRiskConfig
from stt_service.domain.models import MediaInfo, MediaInspection
from stt_service.main import create_app


def test_unconfigured_llm_modes_are_described_but_not_selectable(client):
    settings = client.get("/v1/admin/settings").json()
    assert settings["supported_providers"]["llm"] == ["none"]
    options = {option["provider"]: option for option in settings["llm_options"]}
    assert set(options) == {"none", "ollama", "vertex_gemini"}
    assert options["none"]["selectable"]
    assert not options["ollama"]["selectable"] and not options["vertex_gemini"]["selectable"]
    assert "연결 설정" in options["vertex_gemini"]["reason"]


def test_vertex_export_gate_and_ready_local_llm_are_distinguished(config, tmp_path):
    from conftest import StubInspector

    config = replace(
        config,
        local_engine=profile(tmp_path),
        local_llm=OllamaRiskConfig(model="TEST DOUBLE"),
        vertex_llm=vertex_profile(allow_text_export=False),
    )
    with TestClient(create_app(config, StubInspector()), base_url="http://127.0.0.1") as client:
        settings = client.get("/v1/admin/settings").json()
        options = {option["provider"]: option for option in settings["llm_options"]}
        assert options["ollama"]["selectable"] and not options["vertex_gemini"]["selectable"]
        assert "외부 전송 허용" in options["vertex_gemini"]["reason"]
        assert "project_id" not in client.get("/v1/admin/settings").text


@pytest.mark.parametrize("extra_ms, status", [(0, 202), (1, 201)])
def test_default_180_minute_limit_matches_advertisement_and_intake(config, extra_ms, status):
    class Inspector:
        def inspect(self, *_):
            return MediaInspection(
                media=MediaInfo(format_name="wav", duration_ms=180 * 60000 + extra_ms)
            )

    with TestClient(create_app(config, Inspector()), base_url="http://127.0.0.1") as client:
        assert client.get("/v1/admin/settings").json()["limits"]["max_duration_ms"] == 10800000
        result = client.post("/v1/jobs", files={"file": ("synthetic.wav", b"fixture")})
        assert result.status_code == status
        if extra_ms:
            assert result.json()["error"]["code"] == "DURATION_LIMIT_EXCEEDED"


def test_static_assets_revalidate_after_updates(client):
    response = client.get("/static/settings.js")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-cache"
    cached = client.get("/static/settings.js", headers={"If-None-Match": response.headers["etag"]})
    assert cached.status_code == 304 and cached.headers["cache-control"] == "no-cache"
