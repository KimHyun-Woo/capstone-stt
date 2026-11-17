"""Vertex tests use fake ADC headers and HTTP transports; no Google requests or keys."""

import json
from dataclasses import replace
from uuid import uuid4

import httpx
import pytest
from conftest import StubInspector
from google.auth.exceptions import DefaultCredentialsError
from test_llm import baseline, input_segment, select, selected_client
from test_local_v1 import profile

from stt_service.adapters.engines.vertex import AdcHeaders, VertexRiskAssessor, response_schema
from stt_service.config import RuntimeConfig
from stt_service.domain.llm import VertexRiskConfig
from stt_service.domain.models import ServiceError
from stt_service.worker import Worker


def vertex_profile(**changes):
    return VertexRiskConfig.model_validate(
        {
            "project_id": "test-project-id",
            "model": "gemini-test-double",
            "allow_text_export": True,
            "max_requests_per_job": 3,
            "max_output_tokens": 2048,
            **changes,
        }
    )


def fake_headers(url, project):
    assert url.startswith("https://") and project == "test-project-id"
    return {"Authorization": "Bearer TEST_ONLY", "x-goog-user-project": project}


def vertex_response(request):
    body = json.loads(request.content)
    assert request.url.host.endswith("aiplatform.googleapis.com")
    assert request.headers["Authorization"] == "Bearer TEST_ONLY"
    assert body["generationConfig"]["maxOutputTokens"] == 2048
    data = json.loads(body["contents"][0]["parts"][0]["text"])
    assert "audio" not in data and "media" not in body
    assessments = [
        {
            "segment_id": segment["segment_id"],
            "spans": [
                {"start_char": 1, "end_char": 3, "risk_score": 0.7, "reasons": ["context_mismatch"]}
            ],
        }
        for segment in data["segments"]
    ]
    return {
        "responseId": "TEST_RESPONSE_ID",
        "usageMetadata": {
            "promptTokenCount": 42,
            "candidatesTokenCount": 12,
            "thoughtsTokenCount": 3,
            "totalTokenCount": 57,
        },
        "candidates": [
            {
                "finishReason": "STOP",
                "content": {
                    "parts": [
                        {"text": "Not a transcript", "thought": True},
                        {"text": json.dumps({"assessments": assessments}, ensure_ascii=False)},
                    ]
                },
            }
        ],
    }


def assessor(config=None, handler=None):
    return VertexRiskAssessor(
        config or vertex_profile(),
        transport=httpx.MockTransport(
            handler or (lambda request: httpx.Response(200, json=vertex_response(request)))
        ),
        headers_factory=fake_headers,
    )


def test_vertex_global_request_schema_and_usage_are_normalized():
    states = []
    result = assessor().assess(uuid4(), [input_segment()], on_usage=states.append)
    assert result.run.provider == "vertex_gemini"
    assert result.response.assessments[0].spans[0].start_char == 1
    assert states[0].requests == []
    assert states[1].confirmed_request_count is None
    assert states[-1].confirmed_request_count == 1
    record = result.run.external_usage.requests[0]
    assert record.prompt_tokens == 42 and record.output_tokens == 12 and record.thoughts_tokens == 3
    assert record.total_tokens == 57 and record.response_id == "TEST_RESPONSE_ID"
    assert result.run.external_usage.estimated_amount is None
    assert result.run.external_usage.credit_applied is None
    schema = response_schema()
    assert schema["type"] == "OBJECT" and "$defs" not in json.dumps(schema)
    assert "additionalProperties" not in json.dumps(schema)


def test_regional_endpoint_and_profile_roundtrip():
    value = vertex_profile(location="us-central1")
    assert value.endpoint.startswith("https://us-central1-aiplatform.googleapis.com/")
    assert (
        VertexRiskConfig.model_validate_json(value.model_dump_json()).fingerprint
        == value.fingerprint
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"project_id": "../escape"},
        {"location": "evil.com/path"},
        {"model": "gemini-test/../other"},
        {"model": "claude-test"},
        {"allow_text_export": "yes"},
        {"max_requests_per_job": 0},
    ],
)
def test_vertex_profile_rejects_endpoint_and_limit_errors(changes):
    with pytest.raises(ValueError):
        vertex_profile(**changes)


@pytest.mark.parametrize("case", ["disabled", "request_limit", "oversized_input", "empty"])
def test_export_gate_and_limits_run_before_authentication_or_http(case):
    config = vertex_profile(
        allow_text_export=case != "disabled",
        batch_size=1,
        max_requests_per_job=1,
        max_input_chars=1000,
    )

    def forbidden(*_):
        pytest.fail("No authentication or HTTP expected")

    adapter = VertexRiskAssessor(
        config, transport=httpx.MockTransport(forbidden), headers_factory=forbidden
    )
    inputs = [] if case == "empty" else [input_segment()]
    if case == "request_limit":
        inputs.append(input_segment("s2"))
    if case == "oversized_input":
        inputs = [input_segment(text="가" * 1001)]
    if case == "empty":
        assert adapter.assess(uuid4(), inputs).run.request_count == 0
    else:
        with pytest.raises(ServiceError):
            adapter.assess(uuid4(), inputs)


@pytest.mark.parametrize(
    "failure",
    [
        "timeout",
        "status",
        "redirect",
        "blocked",
        "truncated",
        "invalid_json",
        "outside",
        "missing_usage",
        "oversize",
    ],
)
def test_failure_keeps_attempts_and_reported_usage_without_retry(failure):
    calls, states = [], []

    def respond(request):
        calls.append(request)
        if failure == "timeout":
            raise httpx.ReadTimeout("PRIVATE_TOKEN", request=request)
        if failure == "status":
            return httpx.Response(403, text="PRIVATE_TOKEN")
        if failure == "redirect":
            return httpx.Response(307, headers={"Location": "https://example.invalid"})
        if failure == "oversize":
            return httpx.Response(200, content=b"x" * 300000)
        body = vertex_response(request)
        if failure == "blocked":
            body.pop("candidates")
        if failure == "truncated":
            body["candidates"][0]["finishReason"] = "MAX_TOKENS"
        if failure == "invalid_json":
            body["candidates"][0]["content"]["parts"] = [{"text": "invalid"}]
        if failure == "outside":
            body["candidates"][0]["content"]["parts"] = [
                {
                    "text": json.dumps(
                        {
                            "assessments": [
                                {
                                    "segment_id": "s1",
                                    "spans": [
                                        {
                                            "start_char": 0,
                                            "end_char": 999,
                                            "risk_score": 0.5,
                                            "reasons": ["x"],
                                        }
                                    ],
                                }
                            ]
                        }
                    )
                }
            ]
        if failure == "missing_usage":
            body.pop("usageMetadata")
        return httpx.Response(200, json=body)

    adapter = assessor(handler=respond)
    if failure == "missing_usage":
        result = adapter.assess(uuid4(), [input_segment()], on_usage=states.append)
        assert result.run.external_usage.requests[0].total_tokens is None
    else:
        with pytest.raises(ServiceError) as raised:
            adapter.assess(uuid4(), [input_segment()], on_usage=states.append)
        assert raised.value.info.code == "SELECTION_FAILED"
        assert "PRIVATE_TOKEN" not in raised.value.info.message
        assert states[-1].requests[0].state == "failed"
    assert len(calls) == 1
    if failure == "timeout":
        assert states[-1].confirmed_request_count is None
    else:
        assert states[-1].confirmed_request_count == 1
    if failure in {"blocked", "truncated", "invalid_json", "outside"}:
        assert states[-1].requests[0].total_tokens == 57


def test_missing_adc_is_not_an_external_model_request():
    states = []

    def no_auth(*_):
        raise DefaultCredentialsError("PRIVATE_PATH")

    adapter = VertexRiskAssessor(
        vertex_profile(),
        headers_factory=no_auth,
        transport=httpx.MockTransport(
            lambda _: pytest.fail("Auth failure must precede model request")
        ),
    )
    with pytest.raises(ServiceError) as raised:
        adapter.assess(uuid4(), [input_segment()], on_usage=states.append)
    assert raised.value.info.code == "LLM_AUTH_FAILED"
    assert "PRIVATE_PATH" not in raised.value.info.message
    assert states[-1].confirmed_request_count == 0


def test_usage_storage_failure_blocks_model_request():
    def unavailable(_usage):
        raise OSError("Test-only storage failure")

    adapter = assessor(handler=lambda _: pytest.fail("No model request after storage failure"))
    with pytest.raises(OSError):
        adapter.assess(uuid4(), [input_segment()], on_usage=unavailable)


def test_adc_headers_use_project_quota_and_reuse_credentials(monkeypatch):
    resolved = []

    class Credentials:
        def before_request(self, _request, method, url, headers):
            assert method == "POST" and url.startswith("https://")
            headers["authorization"] = "Bearer TEST_ONLY"

    def default(**kwargs):
        resolved.append(kwargs)
        return Credentials(), "ignored-other-project"

    monkeypatch.setattr("stt_service.adapters.engines.vertex.google.auth.default", default)
    headers = AdcHeaders()
    assert (
        headers("https://aiplatform.googleapis.com", "test-project-id")["authorization"]
        == "Bearer TEST_ONLY"
    )
    headers("https://aiplatform.googleapis.com", "test-project-id")
    assert len(resolved) == 1 and resolved[0]["quota_project_id"] == "test-project-id"


def configured_worker(config, handler):
    worker = Worker(config, inspector=StubInspector())
    worker.processor.pipeline.local.process = baseline
    worker.processor.pipeline.risk_providers["vertex_gemini"] = assessor(config.vertex_llm, handler)
    return worker


def test_vertex_selection_snapshot_usage_persistence_and_original_text(tmp_path):
    config = RuntimeConfig(
        data_dir=tmp_path / "data", local_engine=profile(tmp_path), vertex_llm=vertex_profile()
    )
    with selected_client(config) as api:
        select(api, "vertex_gemini")
        assert api.get("/v1/admin/settings").json()["billing_policy_version"] == "vertex-llm-v1"
        location = api.post("/v1/jobs", files={"file": ("fixture.wav", b"synthetic")}).headers[
            "location"
        ]
        select(api, "none")
        with configured_worker(
            config, lambda request: httpx.Response(200, json=vertex_response(request))
        ) as worker:
            assert worker.run_once()
        job = api.get(location).json()
        assert job["outcome"] == "success" and job["cost"]["actual_external_request_count"] == 1
        assert job["cost"]["llm_usage"]["requests"][0]["total_tokens"] == 57
        assert job["cost"]["hybrid_estimated_amount"] is None
        assert api.get(location + "/transcript").json()["text"] == "😀원문 그대로"
    with selected_client(config) as api:
        assert api.get(location).json() == job


def test_failed_vertex_job_still_exposes_saved_usage(tmp_path):
    config = RuntimeConfig(
        data_dir=tmp_path / "data", local_engine=profile(tmp_path), vertex_llm=vertex_profile()
    )

    def blocked(request):
        value = vertex_response(request)
        value.pop("candidates")
        return httpx.Response(200, json=value)

    with selected_client(config) as api:
        select(api, "vertex_gemini")
        location = api.post("/v1/jobs", files={"file": ("fixture.wav", b"synthetic")}).headers[
            "location"
        ]
        with configured_worker(config, blocked) as worker:
            assert worker.run_once()
        job = api.get(location).json()
        assert job["outcome"] == "partial_success" and job["error"] is None
        assert job["warnings"][0]["error"]["code"] == "SELECTION_FAILED"
        assert job["cost"]["llm_usage"]["requests"][0]["total_tokens"] == 57
        assert job["cost"]["actual_external_request_count"] == 1


def test_crash_after_prepared_usage_is_preserved_and_not_replayed(tmp_path):
    config = RuntimeConfig(
        data_dir=tmp_path / "data", local_engine=profile(tmp_path), vertex_llm=vertex_profile()
    )
    calls = []
    with selected_client(config) as api:
        select(api, "vertex_gemini")
        location = api.post("/v1/jobs", files={"file": ("fixture.wav", b"synthetic")}).headers[
            "location"
        ]

        def crash(request):
            calls.append(request)
            assert api.get(location).json()["cost"]["actual_external_request_count"] is None
            raise SystemExit("Simulate worker death after request preparation")

        with configured_worker(config, crash) as worker:
            with pytest.raises(SystemExit):
                worker.run_once()
        with configured_worker(config, crash) as worker:
            assert not worker.run_once()
        job = api.get(location).json()
        assert len(calls) == 1 and job["error"]["code"] == "WORKER_INTERRUPTED"
        assert job["cost"]["actual_external_request_count"] is None
        assert job["cost"]["llm_usage"]["requests"][0]["state"] == "prepared"


def test_disabled_and_changed_vertex_configuration_cannot_be_used(tmp_path):
    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        local_engine=profile(tmp_path),
        vertex_llm=vertex_profile(allow_text_export=False),
    )
    with selected_client(config) as api:
        assert api.get("/v1/admin/settings").json()["supported_providers"]["llm"] == ["none"]
        assert (
            api.patch(
                "/v1/admin/settings", json={"expected_revision": 1, "llm_provider": "vertex_gemini"}
            ).status_code
            == 503
        )
    enabled = replace(config, vertex_llm=vertex_profile())
    with selected_client(enabled) as api:
        select(api, "vertex_gemini")
        location = api.post("/v1/jobs", files={"file": ("fixture.wav", b"synthetic")}).headers[
            "location"
        ]
        changed = replace(enabled, vertex_llm=vertex_profile(location="us-central1"))
        with configured_worker(changed, lambda _: pytest.fail("No changed-project call")) as worker:
            worker.processor.pipeline.local.process = lambda _: pytest.fail(
                "Check profile before inference"
            )
            assert worker.run_once()
        assert api.get(location).json()["error"]["code"] == "LLM_CONFIGURATION_CHANGED"


def test_vertex_check_defaults_to_review_without_auth_or_model_calls(tmp_path, monkeypatch, capsys):
    from stt_service.vertex_check import main

    path = tmp_path / "vertex.json"
    path.write_text(vertex_profile(allow_text_export=False).model_dump_json(), encoding="utf-8")

    def forbidden(*_args, **_kwargs):
        pytest.fail("Plan must not authenticate or send")

    monkeypatch.setattr(VertexRiskAssessor, "assess", forbidden)
    assert main(["--config", str(path)]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["sending"] is False and plan["max_requests"] == 1
    assert plan["max_output_tokens"] == 512 and plan["credit_eligibility"] == "not_verified"


def test_vertex_check_preserves_export_gate(tmp_path, capsys):
    from stt_service.vertex_check import main

    path = tmp_path / "vertex.json"
    path.write_text(vertex_profile(allow_text_export=False).model_dump_json(), encoding="utf-8")
    assert main(["--config", str(path), "--allow-billable-request"]) == 1
    assert "LLM_EXPORT_DISABLED" in capsys.readouterr().err
