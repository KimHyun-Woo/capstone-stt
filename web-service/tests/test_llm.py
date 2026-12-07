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
    items = [
        {
            "id": item["id"],
            "spans": [
                {
                    "span_text": (item["text"][1:3] or item["text"]).strip() or item["text"],
                    "code": "C",
                    "score": 0.8,
                    "hint": "문맥",
                }
            ],
        }
        for item in data["segments"]
    ]
    return {
        "done": True,
        "done_reason": "stop",
        "message": {"content": json.dumps({"items": items}, ensure_ascii=False)},
    }


def test_local_assessor_batches_and_preserves_unicode_positions():
    calls = []

    def respond(request):
        calls.append(json.loads(request.content))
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
    assert calls[0]["think"] is False and calls[1]["think"] is False
    assert calls[0]["keep_alive"] == "30s" and calls[1]["keep_alive"] == 0
    assert result.run.profile_revision == config.fingerprint
    assert [a.segment_id for a in result.response.assessments] == ["s1", "s2"]
    assert inputs[0]["local_text"][1:3] == "원문"
    assert json.dumps(inputs) == original


@pytest.mark.parametrize(
    "mutation",
    [
        "duplicate",
        "unknown",
        "score",
        "code",
        "missing_span_text",
        "rewrite",
        "truncated",
        "duplicate_key",
        "nonstandard_number",
    ],
)
def test_invalid_llm_contract_is_selection_failure(mutation):
    def respond(request):
        value = envelope(request)
        body = json.loads(value["message"]["content"])
        item = body["items"][0]
        if mutation == "duplicate":
            body["items"].append(item)
        elif mutation == "unknown":
            item["id"] = "foreign"
        elif mutation == "score":
            item["spans"][0]["score"] = 1.5
        elif mutation == "code":
            item["spans"][0]["code"] = "Z"
        elif mutation == "missing_span_text":
            item["spans"][0].pop("span_text")
        elif mutation == "rewrite":
            item["corrected_text"] = "not permitted"
        elif mutation == "truncated":
            value["done_reason"] = "length"
        value["message"]["content"] = json.dumps(body, ensure_ascii=False)
        if mutation == "duplicate_key":
            value["message"]["content"] = '{"items":[],"items":[]}'
        elif mutation == "nonstandard_number":
            value["message"]["content"] = value["message"]["content"].replace(
                '"score": 0.8', '"score": NaN'
            )
        return httpx.Response(200, json=value)

    with pytest.raises(ServiceError) as raised:
        OllamaRiskAssessor(
            OllamaRiskConfig(model="TEST DOUBLE"), transport=httpx.MockTransport(respond)
        ).assess(uuid4(), [input_segment()])
    assert raised.value.info.code == "SELECTION_FAILED"


def test_local_assessor_filters_unmatched_spans_and_preserves_valid_ones(tmp_path):
    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        local_engine=profile(tmp_path),
        local_llm=OllamaRiskConfig(model="TEST DOUBLE"),
    )

    def respond(request):
        data = json.loads(json.loads(request.content)["messages"][1]["content"])
        sid = data["segments"][0]["id"]
        payload = {
            "items": [
                {
                    "id": sid,
                    "spans": [
                        {"span_text": "원문", "code": "P", "score": 0.9, "hint": "확인"},
                        {"span_text": "없는단어", "code": "C", "score": 0.7, "hint": "환각"},
                        {"span_text": "   ", "code": "N", "score": 0.6, "hint": ""},
                        {"span_text": True, "code": "T", "score": 0.6, "hint": ""},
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
    with selected_client(config) as api:
        select(api, "ollama")
        location = api.post("/v1/jobs", files={"file": ("fixture.wav", b"synthetic")}).headers[
            "location"
        ]
        with Worker(config, inspector=StubInspector(), pipeline=pipeline) as worker:
            assert worker.run_once()
        job = api.get(location).json()
        assert job["outcome"] == "partial_success" and job["warnings"] == []
        segments = api.get(location + "/segments").json()
        assert segments["llm"]["position_filter"]["policy_version"] == "span-text-filter-v2"
        reasons = {
            r["code"]: r["count"] for r in segments["llm"]["position_filter"]["segments"][0]["reasons"]
        }
        assert reasons == {
            "offset_out_of_bounds": 1,
            "offset_empty_or_reversed": 1,
            "offset_not_integer": 1,
        }
        span = segments["segments"][0]["llm_assessment"]["spans"][0]
        assert (span["start_char"], span["end_char"]) == (1, 3)
        assert span["reasons"] == ["발음오인식: 확인"]
        assert not api.get(location + "/resume-plan").json()["available"]


def test_compact_parser_multi_occurrence_overlap_dedup_and_sparse_omission():
    def respond(_request):
        payload = {
            "items": [
                {
                    "id": "s1",
                    "spans": [
                        {"span_text": "프리에", "code": "T", "score": 0.7, "hint": "짧음"},
                        {
                            "span_text": "프리에 트랜스포이",
                            "code": "T",
                            "score": 0.9,
                            "hint": "푸리에 변환",
                        },
                        {"span_text": "사과", "code": "P", "score": 0.6, "hint": "첫째"},
                        {"span_text": "사과", "code": "P", "score": 0.8, "hint": "둘째"},
                        {"span_text": "사과", "code": "P", "score": 0.8, "hint": "중복무시"},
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

    text = "프리에 트랜스포이 사과 그리고 사과"
    result = OllamaRiskAssessor(
        OllamaRiskConfig(model="TEST DOUBLE"), transport=httpx.MockTransport(respond)
    ).assess(uuid4(), [input_segment("s1", text), input_segment("s2", "정상 문장")])
    assert result.run.position_filter is None
    s1, s2 = result.response.assessments
    assert s2.segment_id == "s2" and s2.spans == []
    extracted = [(text[sp.start_char : sp.end_char], sp.reasons) for sp in s1.spans]
    assert extracted == [
        ("프리에 트랜스포이", ["전문용어깨짐: 푸리에 변환"]),
        ("사과", ["발음오인식: 첫째"]),
        ("사과", ["발음오인식: 둘째"]),
    ]
    assert s1.spans[1].start_char < s1.spans[2].start_char


def test_ollama_config_keep_alive_and_think_controls():
    calls = []

    def respond(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, json=envelope(request))

    config = OllamaRiskConfig(
        model="TEST DOUBLE",
        batch_size=1,
        think=None,
        keep_alive="2m",
        unload_after_job=False,
    )
    OllamaRiskAssessor(config, transport=httpx.MockTransport(respond)).assess(
        uuid4(), [input_segment("s1"), input_segment("s2")]
    )
    assert all("think" not in body for body in calls)
    assert [body["keep_alive"] for body in calls] == ["2m", "2m"]
    with pytest.raises(ValueError):
        OllamaRiskConfig(model="TEST DOUBLE", keep_alive=True)
    with pytest.raises(ValueError):
        OllamaRiskConfig(model="TEST DOUBLE", keep_alive=-1)
    with pytest.raises(ValueError):
        OllamaRiskConfig(model="TEST DOUBLE", keep_alive="   ")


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
