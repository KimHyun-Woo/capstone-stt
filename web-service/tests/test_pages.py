import json
from pathlib import Path
from uuid import uuid4

import pytest

from stt_service.domain.llm import VertexRiskConfig


@pytest.mark.parametrize("path", ["/", "/settings", f"/jobs/{uuid4()}"])
def test_web_shell_and_same_api(client, path):
    response = client.get(path)
    assert response.status_code == 200
    assert 'lang="ko"' in response.text
    if path.startswith("/jobs/"):
        assert "작업의 실행 모드를 확인하고 있습니다" in response.text
    else:
        assert "모의 전사 모드" in response.text
        assert "실제 음성 인식 결과가 아닙니다" in response.text
    assert "/static/app.js" in response.text
    assert 'aria-label="주 메뉴"' in response.text
    assert client.get("/docs").status_code == 200
    assert "/settings" not in client.get("/openapi.json").json()["paths"]


def test_invalid_job_address_is_html_404(client):
    response = client.get("/jobs/not-a-uuid")
    assert response.status_code == 404
    assert "작업을 찾을 수 없습니다" in response.text
    assert "text/html" in response.headers["content-type"]


@pytest.mark.parametrize(
    "asset",
    ["app.js", "common.js", "comparison.js", "jobs.js", "job.js", "settings.js", "style.css"],
)
def test_web_assets_are_served(client, asset):
    response = client.get(f"/static/{asset}")
    assert response.status_code == 200
    if asset.endswith(".js"):
        assert "javascript" in response.headers["content-type"]
        assert ".innerHTML" not in response.text


def test_vertex_defaults_support_thinking_models_and_longer_audio(client):
    example_path = Path(__file__).resolve().parents[1] / "vertex.example.json"
    raw = json.loads(example_path.read_text(encoding="utf-8"))
    assert raw["max_requests_per_job"] == 12
    assert raw["max_output_tokens"] == 16384
    validated = VertexRiskConfig.model_validate(
        raw | {"project_id": "test-project-id", "model": "gemini-test-model"}
    )
    assert validated.max_requests_per_job == 12
    assert validated.max_output_tokens == 16384

    settings_html = client.get("/settings").text
    assert 'id="vertex-max-requests" type="number" min="1" max="10000" value="12"' in settings_html
    assert 'id="vertex-max-output" type="number" min="1" max="65536" value="16384"' in settings_html
    assert 'id="pricing-form"' in settings_html
    assert 'id="pricing-clova-price"' in settings_html
    assert 'id="pricing-clova-preset"' in settings_html
    assert 'id="pricing-vertex-preset"' in settings_html
    assert 'id="apply-pricing-preset"' in settings_html
    assert 'id="pricing-fx-rate"' in settings_html
    assert 'id="fetch-fx-rate"' in settings_html
    assert "https://www.ncloud.com/product/aiService/clovaSpeech" in settings_html
    assert "https://cloud.google.com/vertex-ai/generative-ai/pricing" in settings_html
