"""No real model or external API: Ollama is replaced with an HTTP transport fixture."""

import json
from dataclasses import replace
from uuid import uuid4

import httpx
import pytest
from conftest import StubInspector
from fastapi.testclient import TestClient
from test_local_v1 import profile

from stt_service.adapters.engines.llm import OllamaRiskAssessor
from stt_service.adapters.engines.local import ConfiguredPipeline
from stt_service.config import RuntimeConfig
from stt_service.domain.llm import OllamaRiskConfig, RiskResponse
from stt_service.domain.models import ServiceError
from stt_service.domain.results import (
    Cost,
    LocalProvenance,
    Metrics,
    PipelineResult,
    Review,
    Segment,
)
from stt_service.domain.timing import TimingRecorder
from stt_service.main import create_app
from stt_service.worker import Worker


def input_segment(segment_id="s1", text="😀원문 그대로"):
    return {
        "segment_id": segment_id,
        "local_text": text,
        "confidence": None,
        "context_before": None,
        "context_after": None,
    }


def envelope(request):
    body = json.loads(request.content)
    assert request.url.path == "/api/chat" and body["stream"] is False
    assert isinstance(body["format"], dict)
    data = json.loads(body["messages"][1]["content"])
    assessments = [
        {
            "segment_id": item["segment_id"],
            "spans": [
                {"start_char": 1, "end_char": 3, "risk_score": 0.8, "reasons": ["context_mismatch"]}
            ],
        }
        for item in data["segments"]
    ]
    return {
        "done": True,
        "done_reason": "stop",
        "message": {"content": json.dumps({"assessments": assessments}, ensure_ascii=False)},
    }


def test_local_assessor_batches_and_preserves_unicode_positions():
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(200, json=envelope(request))

    config = OllamaRiskConfig(model="TEST DOUBLE", batch_size=1)
    inputs = [input_segment("s1"), input_segment("s2")]
    original = json.dumps(inputs)
    recorder = TimingRecorder(lambda _: None)
    with recorder.bind():
        result = OllamaRiskAssessor(config, transport=httpx.MockTransport(respond)).assess(
            uuid4(), inputs
        )
    progress = recorder.report.stages[-1].progress
    assert (progress.completed, progress.total, progress.batches) == (2, 2, 2)
    assert len(calls) == result.run.request_count == 2
    assert result.run.profile_revision == config.fingerprint
    assert [a.segment_id for a in result.response.assessments] == ["s1", "s2"]
    assert inputs[0]["local_text"][1:3] == "원문"
    assert json.dumps(inputs) == original


@pytest.mark.parametrize(
    "mutation",
    [
        "missing",
        "duplicate",
        "unknown",
        "outside",
        "bool",
        "score",
        "rewrite",
        "truncated",
        "duplicate_key",
    ],
)
def test_invalid_llm_contract_is_selection_failure(mutation):
    def respond(request):
        value = envelope(request)
        body = json.loads(value["message"]["content"])
        item = body["assessments"][0]
        if mutation == "missing":
            body["assessments"] = []
        elif mutation == "duplicate":
            body["assessments"].append(item)
        elif mutation == "unknown":
            item["segment_id"] = "foreign"
        elif mutation == "outside":
            item["spans"][0]["end_char"] = 100
        elif mutation == "bool":
            item["spans"][0]["start_char"] = True
        elif mutation == "score":
            item["spans"][0]["risk_score"] = 1.5
        elif mutation == "rewrite":
            item["corrected_text"] = "not permitted"
        elif mutation == "truncated":
            value["done_reason"] = "length"
        value["message"]["content"] = json.dumps(body)
        if mutation == "duplicate_key":
            value["message"]["content"] = '{"assessments":[],"assessments":[]}'
        return httpx.Response(200, json=value)

    with pytest.raises(ServiceError) as raised:
        OllamaRiskAssessor(
            OllamaRiskConfig(model="TEST DOUBLE"), transport=httpx.MockTransport(respond)
        ).assess(uuid4(), [input_segment()])
    assert raised.value.info.code == "SELECTION_FAILED"


@pytest.mark.parametrize("failure", ["timeout", "status", "redirect", "oversize"])
def test_http_failure_and_limits_do_not_retry_or_publish_private_output(failure):
    calls = []

    def respond(request):
        calls.append(request)
        if failure == "timeout":
            raise httpx.ReadTimeout("PRIVATE PATH", request=request)
        if failure == "status":
            return httpx.Response(500, text="PRIVATE PATH")
        if failure == "redirect":
            return httpx.Response(307, headers={"Location": "https://example.invalid"})
        return httpx.Response(200, content=b"x" * 2048)

    with pytest.raises(ServiceError) as raised:
        OllamaRiskAssessor(
            OllamaRiskConfig(model="TEST DOUBLE", max_response_bytes=1024),
            transport=httpx.MockTransport(respond),
        ).assess(uuid4(), [input_segment()])
    assert len(calls) == 1
    assert raised.value.info.code == "SELECTION_FAILED"
    assert "PRIVATE PATH" not in raised.value.info.message


def test_empty_transcript_skips_llm_and_oversized_input_fails_before_call():
    def forbidden(_request):
        pytest.fail("No network expected")

    assessor = OllamaRiskAssessor(
        OllamaRiskConfig(model="TEST DOUBLE", max_input_chars=1000),
        transport=httpx.MockTransport(forbidden),
    )
    assert assessor.assess(uuid4(), []).run.request_count == 0
    with pytest.raises(ServiceError):
        assessor.assess(uuid4(), [input_segment(text="가" * 1001)])


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com",
        "http://localhost:11434/path",
        "http://user@localhost:11434",
        "http://localhost:11434/?key=secret",
    ],
)
def test_local_profile_does_not_accept_remote_or_credential_urls(url):
    with pytest.raises(ValueError):
        OllamaRiskConfig(model="TEST DOUBLE", base_url=url)


def baseline(context):
    return PipelineResult(
        schema_version="web-result-0.2",
        job_id=context.job_id,
        pipeline_mode="local",
        settings_revision=context.settings_revision,
        duration_ms=context.duration_ms,
        outcome="success",
        windows=[],
        segments=[
            Segment(
                segment_id="s1",
                start_ms=0,
                end_ms=context.duration_ms,
                original_text="😀원문 그대로",
                local_text="😀원문 그대로",
                text="😀원문 그대로",
                retranscribed_text=None,
                source="local",
                confidence=None,
                error=None,
                review=Review(required=False, reasons=[]),
            )
        ],
        metrics=Metrics(retranscription_ratio=0, successful_retranscription_ratio=0),
        cost=Cost(kind="unavailable", estimated_billable_seconds=0),
        producer="v1-local-pipeline-v1",
        local_engine=LocalProvenance(
            request_id=uuid4(),
            model_version="TEST DOUBLE",
            config_version="fixture-v1",
            engine_revision=context.settings.local_engine_revision,
            source_duration_ms=context.duration_ms,
            normalized_duration_ms=context.duration_ms,
        ),
    )


def selected_client(config):
    return TestClient(create_app(config, StubInspector()), base_url="http://127.0.0.1")


def select(client, provider):
    revision = client.get("/v1/admin/settings").json()["revision"]
    response = client.patch(
        "/v1/admin/settings",
        json={"expected_revision": revision, "local_stt_provider": "v1", "llm_provider": provider},
    )
    assert response.status_code == 200, response.text


def test_selected_llm_is_pinned_for_queued_jobs_and_persisted_with_original_text(tmp_path):
    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        local_engine=profile(tmp_path),
        local_llm=OllamaRiskConfig(model="TEST DOUBLE"),
    )
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(200, json=envelope(request))

    pipeline = ConfiguredPipeline(
        config,
        risk_providers={
            "ollama": OllamaRiskAssessor(config.local_llm, transport=httpx.MockTransport(respond))
        },
    )
    pipeline.local.process = baseline
    with selected_client(config) as api:
        assert api.get("/v1/admin/settings").json()["supported_providers"]["llm"] == [
            "none",
            "ollama",
        ]
        select(api, "ollama")
        first = api.post("/v1/jobs", files={"file": ("fixture.wav", b"synthetic")}).headers[
            "location"
        ]
        select(api, "none")
        assert api.get(first).json()["llm_provider"] == "ollama"
        second = api.post("/v1/jobs", files={"file": ("fixture.wav", b"synthetic")}).headers[
            "location"
        ]
        with Worker(config, inspector=StubInspector(), pipeline=pipeline) as worker:
            assert worker.run_once() and worker.run_once()
        assert len(calls) == 1
        result = api.get(first + "/segments").json()
        assert result["llm"]["model"] == "TEST DOUBLE"
        segment = result["segments"][0]
        assert segment["text"] == segment["original_text"] == "😀원문 그대로"
        assert segment["llm_assessment"]["spans"][0]["start_char"] == 1
        assert api.get(second + "/segments").json()["llm"] is None
        assert api.get(first + "/transcript?format=txt").content == "😀원문 그대로".encode()
    with selected_client(config) as api:
        assert api.get(first + "/segments").json() == result


def test_changed_llm_profile_fails_before_transcription_or_network(tmp_path):
    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        local_engine=profile(tmp_path),
        local_llm=OllamaRiskConfig(model="first-model"),
    )
    with selected_client(config) as api:
        select(api, "ollama")
        location = api.post("/v1/jobs", files={"file": ("fixture.wav", b"synthetic")}).headers[
            "location"
        ]
        changed = replace(config, local_llm=OllamaRiskConfig(model="different-model"))
        pipeline = ConfiguredPipeline(changed)
        pipeline.local.process = lambda _: pytest.fail("Profile must be checked first")
        with Worker(changed, inspector=StubInspector(), pipeline=pipeline) as worker:
            assert worker.run_once()
        assert api.get(location).json()["error"]["code"] == "LLM_CONFIGURATION_CHANGED"


def test_unconfigured_llm_is_not_selectable_and_mock_does_not_call_it(config, tmp_path):
    with selected_client(config) as api:
        assert api.get("/v1/admin/settings").json()["supported_providers"]["llm"] == ["none"]
        assert (
            api.patch(
                "/v1/admin/settings", json={"expected_revision": 1, "llm_provider": "ollama"}
            ).status_code
            == 503
        )
    configured = replace(config, local_llm=OllamaRiskConfig(model="TEST DOUBLE"))
    with selected_client(configured) as api:
        assert (
            api.patch(
                "/v1/admin/settings", json={"expected_revision": 1, "llm_provider": "ollama"}
            ).status_code
            == 422
        )


def test_profile_loading_and_revision_are_stable(tmp_path, monkeypatch):
    folder = tmp_path / "var"
    folder.mkdir()
    value = OllamaRiskConfig(model="TEST DOUBLE")
    (folder / "llm.json").write_text(value.model_dump_json(), encoding="utf-8")
    monkeypatch.setenv("STT_DATA_DIR", str(folder))
    monkeypatch.delenv("STT_LLM_CONFIG", raising=False)
    assert RuntimeConfig.from_env().local_llm == value
    assert RuntimeConfig.from_env().local_llm.fingerprint == value.fingerprint
    assert (
        value.fingerprint == value.model_copy(update={"base_url": value.base_url + "/"}).fingerprint
    )


@pytest.mark.parametrize("failure", ["invalid_json", "wrong_job_id"])
def test_failed_llm_stage_publishes_unchanged_local_partial_result(tmp_path, failure):
    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        local_engine=profile(tmp_path),
        local_llm=OllamaRiskConfig(model="TEST DOUBLE"),
    )
    assessor = OllamaRiskAssessor(
        config.local_llm,
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json={"done": True, "message": {"content": "invalid"}})
        ),
    )
    if failure == "wrong_job_id":
        valid = OllamaRiskAssessor(
            config.local_llm,
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json=envelope(request))
            ),
        )

        class WrongJobAssessor:
            def assess(self, job_id, inputs):
                return valid.assess(job_id, inputs).model_copy(update={"transcript_id": uuid4()})

        assessor = WrongJobAssessor()
    pipeline = ConfiguredPipeline(config, risk_providers={"ollama": assessor})
    pipeline.local.process = baseline
    with selected_client(config) as api:
        select(api, "ollama")
        location = api.post("/v1/jobs", files={"file": ("fixture.wav", b"synthetic")}).headers[
            "location"
        ]
        with Worker(config, inspector=StubInspector(), pipeline=pipeline) as worker:
            assert worker.run_once()
        job = api.get(location).json()
        assert job["outcome"] == "partial_success" and job["error"] is None
        assert job["warnings"][0]["error"]["code"] == "SELECTION_FAILED"
        llm_time = next(t for t in job["timings"]["stages"] if t["stage"] == "llm_risk")
        assert llm_time["elapsed_ms"] >= 0
        transcript = api.get(location + "/transcript").json()
        assert transcript["outcome"] == "partial_success" and transcript["text"] == "😀원문 그대로"


def test_common_risk_contract_rejects_extra_correction_fields():
    with pytest.raises(ValueError):
        RiskResponse.model_validate({"assessments": [], "corrected_text": "not supported"})
