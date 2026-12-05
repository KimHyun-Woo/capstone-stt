"""Synthetic audio only. Every Vertex POST is intercepted by httpx.MockTransport."""

import base64
import hashlib
import json
import socket
import threading
import wave
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from conftest import wave_bytes
from fastapi.testclient import TestClient
from playwright.sync_api import expect
from test_audio_review import select_review
from test_browser import browser  # noqa: F401
from test_connections import admin, publish, row, save, vertex_config
from test_local_v2 import configuration
from test_long90_replay import raw_rows, sample
from test_media_integration import FFMPEG, FFPROBE, live_server

from stt_service.adapters.engines.long90_replay import request_digest
from stt_service.adapters.engines.long90_vertex import AudioPlan, review_live
from stt_service.domain.audio_review import AudioReviewProfile
from stt_service.domain.checkpoints import CheckpointStorageError, checkpoint_scope
from stt_service.domain.llm import ExternalLlmUsage, VertexRiskConfig
from stt_service.domain.transcript_v2 import V2Document
from stt_service.main import create_app
from stt_service.worker import Worker, WorkerStorageError


def echo(request, *, change=False):
    body = json.loads(request.content)
    clip, payload = body["contents"][0]["parts"]
    assert base64.b64decode(clip["inlineData"]["data"]).startswith(b"RIFF")
    slots = json.loads(payload["text"])["segments"]
    texts = [
        {"id": s["id"], "text": s["draft"] + ("." if change and s["draft"] else "")} for s in slots
    ]
    return httpx.Response(
        200,
        json={
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {
                        "parts": [
                            {"thought": True, "text": "ignore"},
                            {"text": json.dumps({"segments": texts})},
                        ]
                    },
                }
            ],
            "usageMetadata": {
                "promptTokenCount": 120,
                "promptTokensDetails": [{"modality": "AUDIO", "tokenCount": 98}],
                "candidatesTokenCount": 13,
                "thoughtsTokenCount": 2,
                "totalTokenCount": 135,
            },
        },
    )


class FakeSecrets:
    available = True

    def seal(self, data):
        return data

    def open(self, blob):
        return blob


@contextmanager
def service(tmp_path, handler, *, cap=8, mode="audio_review"):
    config = configuration(tmp_path, mode=mode)
    app = create_app(config)
    with TestClient(app, base_url="http://127.0.0.1") as api:
        connections = app.state.connections
        connections.transport = httpx.MockTransport(handler)
        connections.protector = FakeSecrets()
        admin(api)
        profile = vertex_config() | {
            "allow_text_export": False,
            "allow_job_audio_export": True,
            "audio_max_requests_per_job": cap,
        }
        connection = publish(api, row(save(api, config=profile)))
        selection = select_review(api, "vertex_gemini_live")
        assert selection.is_success, selection.text
        version = connection["active_version"]
        assert selection.json()["live_audio_profile"]["connection_revision"] == version
        yield api, connections, config, version


def submit(api, version, **kwargs):
    return api.post(
        "/v1/jobs",
        files={"file": ("synthetic.wav", wave_bytes(10))},
        data={"confirm_gemini_audio": "true", "confirm_vertex_version": version},
        **kwargs,
    )


def resume(api, path, plan, confirm=False):
    return api.post(
        path + "/resume",
        headers={"Idempotency-Key": str(uuid4())},
        json={
            "expected_plan_revision": plan["plan_revision"],
            "confirm_external_requests": confirm,
        },
    )


media = pytest.mark.skipif(not FFMPEG or not FFPROBE, reason="media tools required")


@media
def test_live_consent_permission_and_bound_version(tmp_path):
    calls = []

    def handler(req):
        calls.append(req)
        return echo(req, change=True)

    with service(tmp_path, handler) as (api, con, config, version):
        wav = {"file": ("synthetic.wav", wave_bytes(10))}
        for fields in (
            {},
            {"enable_gap_slots": "true"},
            {"confirm_vertex_version": version},
            {"confirm_gemini_audio": "true"},
            {"confirm_gemini_audio": "true", "confirm_vertex_version": str(uuid4())},
        ):
            assert (
                api.post("/v1/jobs", files=wav, data=fields).json()["error"]["code"]
                == "EXTERNAL_CONFIRMATION_REQUIRED"
            )
        headers = {"Idempotency-Key": str(uuid4())}
        accepted = submit(api, version, headers=headers)
        assert accepted.status_code == 202, accepted.text
        path = accepted.headers["location"]
        newer = publish(api, row(save(api, revision=2, config=vertex_config())))
        assert newer["active_version"] != version
        assert api.get("/v1/admin/settings").json()["audio_review_provider"] == "none"
        assert not select_review(api, "vertex_gemini_live").is_success
        assert submit(api, version, headers=headers).headers["idempotency-replayed"] == "true"
        assert not submit(api, version).is_success
        with Worker(config, connections=con) as worker:
            assert worker.run_once()
        job = api.get(path).json()
        assert job["outcome"] == "success", job
        assert job["audio_review_mode"] == "vertex_audio" and len(calls) == 2
        usage = job["cost"]["llm_usage"]["requests"]
        assert all(
            (r["prompt_tokens"], r["audio_tokens"], r["output_tokens"]) == (120, 98, 13)
            for r in usage
        )
        assert all(s["text"].endswith(".") for s in api.get(path + "/segments").json()["segments"])


@media
def test_live_plan_error_preserves_downloadable_whisper_draft(tmp_path):
    calls = []

    def handler(req):
        calls.append(req)
        return echo(req)

    with service(tmp_path, handler, mode="sub_ms_word") as (api, con, config, version):
        # 1) Whisper standalone succeeds on a <1ms word interval.
        assert select_review(api, "none").is_success
        standalone = api.post(
            "/v1/jobs",
            files={"file": ("subms.wav", wave_bytes(1))},
        )
        assert standalone.status_code == 202, standalone.text
        standalone_path = standalone.headers["location"]
        with Worker(config, connections=con) as worker:
            assert worker.run_once()
        assert api.get(standalone_path).json()["outcome"] == "success"
        assert api.get(standalone_path + "/transcript?format=txt").text == "짧은단어"

        # 2) Live Long90 preparation failure degrades to partial_success so the draft stays downloadable.
        assert select_review(api, "vertex_gemini_live").is_success
        live_job = api.post(
            "/v1/jobs",
            files={"file": ("subms.wav", wave_bytes(1))},
            data={
                "duplicate_policy": "create",
                "confirm_gemini_audio": "true",
                "confirm_vertex_version": version,
            },
        )
        assert live_job.status_code == 202, live_job.text
        live_path = live_job.headers["location"]
        with Worker(config, connections=con) as worker:
            assert worker.run_once()

        job = api.get(live_path).json()
        assert job["outcome"] == "partial_success", job
        assert job["error"] is None
        assert job["audio_review_mode"] == "vertex_audio"
        assert calls == []
        assert job["cost"]["llm_usage"]["requests"] == []
        assert [
            s["status"] for s in job["timings"]["stages"] if s["stage"] == "audio_review"
        ] == ["failed"]

        seg_data = api.get(live_path + "/segments").json()
        assert seg_data["audio_review_error"]["code"] == "ENGINE_CONTRACT_INVALID"
        assert seg_data.get("review_slots") is None
        assert len(seg_data["segments"]) == 1
        assert seg_data["segments"][0]["source"] == "local"
        assert seg_data["segments"][0]["text"] == "짧은단어"
        assert seg_data["segments"][0]["local_text"] == "짧은단어"

        transcript_json = api.get(live_path + "/transcript")
        assert transcript_json.status_code == 200
        assert transcript_json.json()["text"] == "짧은단어"
        transcript_txt = api.get(live_path + "/transcript?format=txt")
        assert transcript_txt.status_code == 200
        assert transcript_txt.content == "짧은단어".encode("utf-8")

        resume_plan = api.get(live_path + "/resume-plan")
        assert resume_plan.status_code == 200
        assert resume_plan.json()["available"] is False


@media
@pytest.mark.parametrize("crash", ["before_send", "after_send", "after_pieces"])
def test_worker_crash_resume_and_usage(tmp_path, monkeypatch, crash):
    calls = []

    def handler(req):
        calls.append(req)
        return echo(req)

    with service(tmp_path, handler, cap=4) as (api, con, config, version):
        parent = submit(api, version).headers["location"]
        with Worker(config, connections=con) as worker, monkeypatch.context() as patch:
            record = worker.store.record_external_usage
            persist = worker.store.record_checkpoint

            def interrupt_usage(job_id, owner, usage):
                if crash == "before_send" or (
                    crash == "after_send"
                    and any(r.state == "response_received" for r in usage.requests)
                ):
                    raise OSError("simulated disk failure")
                return record(job_id, owner, usage)

            def interrupt_checkpoint(ref, owner):
                if crash == "after_pieces" and ref.stage == "final_candidate":
                    raise OSError("simulated disk failure")
                return persist(ref, owner)

            patch.setattr(worker.store, "record_external_usage", interrupt_usage)
            patch.setattr(worker.store, "record_checkpoint", interrupt_checkpoint)
            with pytest.raises(WorkerStorageError):
                worker.run_once()
        original = api.get(parent).json()
        if crash == "after_pieces":

            def no_auth_for_saved_results(_version):
                pytest.fail("Completed audio receipts must not require provider credentials")

            monkeypatch.setattr(con, "resolve_vertex", no_auth_for_saved_results)
        preview = api.get(parent + "/resume-plan").json()
        assert original["outcome"] == "failure" and preview["available"], (original, preview)
        if crash == "after_pieces":
            assert preview["unknown_audio_attempts"] == preview["max_external_requests"] == 0
            assert len([r for r in preview["reused_units"] if r["stage"] == "audio_piece"]) == 2
            assert len(calls) == 2
        else:
            assert preview["external_requests_required"] and len(preview["pending_audio"]) == 2
            assert preview["unknown_audio_attempts"] == len(calls)
            if crash == "after_send":
                assert 1 <= len(calls) <= 2
            else:
                assert not calls
            assert (
                resume(api, parent, preview).json()["error"]["code"]
                == "EXTERNAL_CONFIRMATION_REQUIRED"
            )
        child = resume(api, parent, preview, preview["external_requests_required"])
        assert child.status_code == 202, child.text
        with Worker(config, connections=con) as worker:
            assert worker.run_once()
        job = api.get(child.headers["location"]).json()
        assert job["outcome"] == "success", job
        assert len(job["cost"]["llm_usage"]["requests"]) == (0 if crash == "after_pieces" else 2)
        assert len(calls) == 2 + preview["unknown_audio_attempts"]
        assert len((tmp_path / "calls.txt").read_text().splitlines()) == 1


def layout_for(tmp_path, case, cap):
    wav, raw = sample(tmp_path, case)
    profile = AudioReviewProfile(
        connection_revision="mock-connect",
        mode="vertex_audio",
        billing_policy="vertex-audio-tokens",
        max_external_requests=cap,
    )
    return wav, AudioPlan(wav, raw, profile, False, hashlib.sha256(wav.read_bytes()).hexdigest())


def exercise(wav, layout, handler, sink=None):
    profile = layout.profile
    config = VertexRiskConfig.model_validate(
        vertex_config()
        | {
            "model": profile.model,
            "allow_job_audio_export": True,
            "audio_max_hedge_calls": profile.max_hedge_calls,
            "audio_max_requests_per_job": profile.max_external_requests,
        }
    )
    con = SimpleNamespace(
        transport=httpx.MockTransport(handler), resolve_vertex=lambda _: (config, lambda *_: {})
    )
    usage = ExternalLlmUsage(model=profile.model)
    receipts = {}
    with checkpoint_scope(lambda stage, unit, data, _: receipts.update({(stage, unit): data})):
        review = review_live(wav, layout, con, sink or (lambda _: None), None, usage)
    return review, usage.requests, receipts


def capture_progress(monkeypatch):
    updates = []
    monkeypatch.setattr(
        "stt_service.adapters.engines.long90_vertex.report_progress",
        lambda kind, completed, total: updates.append((kind, completed, total)),
    )
    return updates


def test_read_timeout_split_single_failed_half(tmp_path, monkeypatch):
    updates = capture_progress(monkeypatch)
    wav, layout = layout_for(tmp_path, "boundary", 12)
    calls = []

    def handler(req):
        body = json.loads(req.content)
        payload = json.loads(body["contents"][0]["parts"][1]["text"])
        calls.append(len(payload["segments"]))
        if len(payload["segments"]) == 3:
            raise httpx.ReadTimeout("test")
        if payload["context_after"]:
            return echo(req, change=True)
        return httpx.Response(
            200,
            json={
                "promptFeedback": {"blockReason": "SAFETY"},
                "usageMetadata": {"promptTokenCount": 17},
            },
        )

    review, attempts, receipts = exercise(wav, layout, handler)
    assert updates == [("audio_review", 0, 1), ("audio_review", 1, 1)]
    assert len(calls) == 4 and calls.count(3) == 1 and len(attempts) == 4
    assert attempts[0].http_status is None and sum(r.prompt_tokens == 17 for r in attempts) == 2
    assert ("audio_split", "chunk-000000") in receipts
    assert [s.half for s in review.slots] == [0, 1, 1]
    assert review.slots[0].text.endswith(".") and all(
        s.fallback_reason == "prompt_blocked:SAFETY" and s.text == s.local_text
        for s in review.slots[1:]
    )


def test_transient_retry_and_actual_request_digest(tmp_path):
    wav, layout = layout_for(tmp_path, "boundary", 2)
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(503) if len(calls) == 1 else echo(req)

    review, attempts, _ = exercise(wav, layout, handler)
    assert [r.http_status for r in attempts] == [503, 200]
    expected = layout.chunks[0].request(wav, layout.profile, layout.opts)
    assert {r.request_sha256 for r in attempts} == {request_digest(expected)}
    for req in calls:
        body = json.loads(req.content)
        assert body["systemInstruction"]["parts"] == [{"text": expected["system"]}]
        assert body["generationConfig"] == expected["generation"]
        audio, text_part = body["contents"][0]["parts"]
        assert json.loads(text_part["text"]) == expected["payload"]
        assert (
            hashlib.sha256(base64.b64decode(audio["inlineData"]["data"])).hexdigest()
            == expected["audio_sha256"]
        )
        assert req.url.path.endswith(f"/{expected['model']}:generateContent")
    assert not any(s.fallback_reason for s in review.slots)


@pytest.mark.parametrize("failure", ["cap", "auth", "storage"])
def test_concurrent_dispatch_never_exceeds_durable_reservations(tmp_path, failure):
    wav, layout = layout_for(tmp_path, "boundary", 20 if failure == "auth" else 6)
    raw = V2Document.model_validate(raw_rows([(i * 6, i * 6 + 1) for i in range(12)]))
    with wave.open(str(wav), "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", ""))
        stream.writeframes(bytes(68 * 32000))
    layout = AudioPlan(
        wav, raw, layout.profile, False, hashlib.sha256(wav.read_bytes()).hexdigest()
    )
    assert len(layout.chunks) == 12
    reserved, calls = set(), []
    barrier = threading.Barrier(6)

    def sink(usage):
        if failure == "storage":
            raise CheckpointStorageError("simulated storage failure")
        reserved.update(a.unit_id for a in usage.requests)

    def handler(req):
        payload = json.loads(json.loads(req.content)["contents"][0]["parts"][1]["text"])
        unit = next(
            c.unit
            for c in layout.chunks
            if c.slots[0].local_text == payload["segments"][0]["draft"]
        )
        assert unit in reserved
        calls.append(unit)
        if failure == "cap":
            barrier.wait(timeout=5)
        if failure == "auth":

            class UnreadableErrorBody(httpx.SyncByteStream):
                def __iter__(self):
                    raise httpx.ReadTimeout("after receiving 403 headers")

            return httpx.Response(403, stream=UnreadableErrorBody())
        return echo(req)

    if failure == "storage":
        with pytest.raises(CheckpointStorageError):
            exercise(wav, layout, handler, sink)
        assert not calls
        return
    result, usage, _ = exercise(wav, layout, handler, sink)
    assert len(calls) == len(usage)
    if failure == "auth":
        assert 1 <= len(calls) <= 6
    else:
        assert len(calls) == 6
    assert sum(bool(s.fallback_reason) for s in result.slots) == (12 if failure == "auth" else 6)


def test_opt_in_hedge_joins_same_chunk_and_counts_both_attempts(tmp_path, monkeypatch):
    from stt_service.adapters.engines import long90_vertex

    monkeypatch.setattr(long90_vertex, "HEDGE_DELAY", 0.02)
    wav, layout = layout_for(tmp_path, "boundary", 2)
    layout.profile = layout.profile.model_copy(update={"max_hedge_calls": 1})
    calls = []
    duplicate = threading.Event()
    updates = capture_progress(monkeypatch)

    def handler(req):
        calls.append(req)
        if len(calls) == 1:
            assert duplicate.wait(timeout=5)
            return httpx.Response(503)
        duplicate.set()
        return echo(req, change=True)

    review, attempts, receipts = exercise(wav, layout, handler)
    assert updates == [("audio_review", 0, 1), ("audio_review", 1, 1)]
    assert [a.hedge for a in attempts] == [False, True]
    assert len({a.request_sha256 for a in attempts}) == 1
    assert len([k for k in receipts if k[0] == "audio_piece"]) == 1
    assert all(s.text.endswith(".") for s in review.slots)


def test_lpt_schedules_heaviest_chunks_first(tmp_path):
    wav, layout = layout_for(tmp_path, "boundary", 2)
    raw = V2Document.model_validate(raw_rows([(0, 2), (10, 20), (30, 50)]))
    with wave.open(str(wav), "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", ""))
        stream.writeframes(bytes(55 * 32000))
    layout = AudioPlan(
        wav, raw, layout.profile, False, hashlib.sha256(wav.read_bytes()).hexdigest()
    )
    assert len(layout.chunks) == 3
    review, attempts, _ = exercise(wav, layout, lambda req: echo(req, change=True))
    assert [a.unit_id for a in attempts] == ["chunk-000002", "chunk-000001"]
    assert [s.chunk for s in review.slots] == [0, 1, 2]
    assert review.slots[0].fallback_reason == "request_limit"
    assert review.slots[1].text.endswith(".") and review.slots[2].text.endswith(".")


def test_negative_hedges_and_limit_never_send_or_hedge(tmp_path, monkeypatch):
    import time as time_mod

    from stt_service.adapters.engines import long90_vertex

    monkeypatch.setattr(long90_vertex, "HEDGE_DELAY", 0.01)
    wav, layout = layout_for(tmp_path, "boundary", 4)
    layout.profile = layout.profile.model_copy(update={"max_hedge_calls": 1})
    config = VertexRiskConfig.model_validate(
        vertex_config()
        | {
            "model": layout.profile.model,
            "allow_job_audio_export": True,
            "audio_max_hedge_calls": layout.profile.max_hedge_calls,
            "audio_max_requests_per_job": layout.profile.max_external_requests,
        }
    )

    def slow_echo(req):
        time_mod.sleep(0.05)
        return echo(req, change=True)

    con = SimpleNamespace(
        transport=httpx.MockTransport(slow_echo), resolve_vertex=lambda _: (config, lambda *_: {})
    )
    # Case A: previous_audio_hedges exceeds profile cap -> must clamp to 0, never hedge.
    runtime_neg_hedge = SimpleNamespace(
        payloads={},
        plan=SimpleNamespace(
            external_confirmed=True,
            external_history_count=0,
            max_external_requests=4,
            previous_audio_hedges=5,
        ),
        notice=lambda *_: None,
    )
    usage_a = ExternalLlmUsage(model=layout.profile.model)
    with checkpoint_scope(lambda *_: None):
        review_a = review_live(wav, layout, con, lambda _: None, runtime_neg_hedge, usage_a)
    assert len(usage_a.requests) == 1 and not usage_a.requests[0].hedge
    assert all(s.text.endswith(".") for s in review_a.slots)

    # Case B: external_history_count exceeds profile cap -> must clamp limit to 0, zero requests.
    runtime_neg_limit = SimpleNamespace(
        payloads={},
        plan=SimpleNamespace(
            external_confirmed=True,
            external_history_count=10,
            max_external_requests=4,
            previous_audio_hedges=0,
        ),
        notice=lambda *_: None,
    )
    usage_b = ExternalLlmUsage(model=layout.profile.model)
    with checkpoint_scope(lambda *_: None):
        review_b = review_live(wav, layout, con, lambda _: None, runtime_neg_limit, usage_b)
    assert not usage_b.requests
    assert all(s.fallback_reason == "request_limit" for s in review_b.slots)


def test_default_audio_max_requests_covers_long_recordings():
    cfg = VertexRiskConfig(
        project_id="test-project",
        model="gemini-test",
        max_requests_per_job=8,
        max_output_tokens=2048,
    )
    assert cfg.audio_max_requests_per_job == 160


@media
def test_resume_one_failed_half_keeps_correction_and_prices_each_run_once(tmp_path):
    calls = []
    recover = False

    def handler(req):
        payload = json.loads(json.loads(req.content)["contents"][0]["parts"][1]["text"])
        calls.append(payload)
        result = echo(req, change=True).json()
        if len(payload["segments"]) == 3:
            result["candidates"] = [{"finishReason": "SAFETY"}]
        elif len(payload["segments"]) == 2 and not recover:
            return httpx.Response(403, json={"usageMetadata": result["usageMetadata"]})
        return httpx.Response(200, json=result)

    with service(tmp_path, handler, cap=4) as (api, con, config, version):
        pricing = {
            "currency": "KRW",
            "effective_date": "2026-12-04",
            "clova_unit_price": "5",
            "vertex_input_per_1m": "1000",
            "vertex_output_per_1m": "2000",
        }
        assert api.put("/v1/admin/settings/pricing", json=pricing).is_success
        accepted = api.post(
            "/v1/jobs",
            files={"file": ("half.wav", wave_bytes(10))},
            data={
                "confirm_gemini_audio": "true",
                "confirm_vertex_version": version,
                "enable_gap_slots": "true",
            },
        )
        path = accepted.headers["location"]
        with Worker(config, connections=con) as worker:
            assert worker.run_once()
        assert api.get(path).json()["outcome"] == "partial_success"
        preview = api.get(path + "/resume-plan").json()
        assert preview["available"], preview
        assert preview["enable_gap_slots"] is True
        assert preview["external_history_count"] == 3 and preview["max_external_requests"] == 1
        assert len(preview["pending_audio"]) == 1 and preview["pending_audio"][0][
            "unit_id"
        ].endswith("-half-1")
        assert preview["external_audio_ms"] < 10000
        recover = True
        child = resume(api, path, preview, True)
        assert child.status_code == 202, child.text
        with Worker(config, connections=con) as worker:
            assert worker.run_once()
        child_path = child.headers["location"]
        job = api.get(child_path).json()
        assert job["outcome"] == "success" and len(calls) == 4
        assert calls[-1]["context_after"] == ""
        assert len(job["cost"]["llm_usage"]["requests"]) == 1
        # Each of four HTTP attempts reported 120 input tokens (including 98 audio)
        # and 13 + 2 output tokens. Reused corrections have no new charge.
        assert float(api.get(child_path + "/comparison").json()["cost"]["llm"]) == pytest.approx(
            0.6
        )
        audit = api.get(child_path + "/comparison").json()["audio"]
        assert audit["reused_pieces"] == 1 and not audit["reused_final"]
        assert (audit["current"]["requests"], audit["cumulative"]["requests"]) == (1, 4)
        assert float(audit["current"]["amount"]) == pytest.approx(0.15)
        assert (
            audit["cumulative"]["prompt_tokens"] == 480
            and audit["cumulative"]["audio_tokens"] == 392
        )
        assert not api.get(path + "/resume-plan").json()["available"]

        assert api.delete("/v1/admin/settings/pricing").is_success
        no_rates = api.get(child_path + "/comparison").json()
        assert no_rates["cost"]["savings"] is None
        assert no_rates["audio"]["cumulative"]["known_amount"] is None
        assert no_rates["audio"]["cumulative"]["prompt_tokens"] == 480

        parent_id, child_id = path.split("/")[-1], child_path.split("/")[-1]
        directory = config.data_dir / "jobs" / child_id
        basis = {
            "job_id": child_id,
            "result_sha256": hashlib.sha256((directory / "result.json").read_bytes()).hexdigest(),
            "currency": "KRW",
            "effective_date": "2026-12-04",
            "unit_ms": 15000,
            "unit_price": 5,
            "runs": {
                parent_id: {"clova_units": 0, "llm_amount": None},
                child_id: {"clova_units": 0, "llm_amount": "0.12"},
            },
        }
        (directory / "comparison-pricing.json").write_text(json.dumps(basis), encoding="utf-8")
        bound = api.get(child_path + "/comparison").json()
        assert bound["cost"]["source"] == "job" and bound["cost"]["savings"] is None
        assert float(bound["audio"]["current"]["amount"]) == pytest.approx(0.12)
        assert bound["audio"]["cumulative"]["amount"] is None
        assert float(bound["audio"]["cumulative"]["known_amount"]) == pytest.approx(0.12)


@media
@pytest.mark.browser
@pytest.mark.parametrize("interrupt_save", [False, True])
def test_browser_live_versioned_consent_and_review(tmp_path, browser, monkeypatch, interrupt_save):  # noqa: F811
    calls = []

    def handler(req):
        calls.append(req)
        return echo(req)

    with service(tmp_path, handler) as (_, con, config, _version):
        profile = tmp_path / "v2-profile.json"
        profile.write_text(config.local_engine.model_dump_json(), encoding="utf-8")
        monkeypatch.setenv("STT_LOCAL_ENGINE_CONFIG", str(profile))
        monkeypatch.setenv("STT_FFMPEG", FFMPEG)
        with socket.socket() as candidate:
            candidate.bind(("127.0.0.1", 0))
            port = candidate.getsockname()[1]
        with live_server(config.data_dir, port) as api:
            page = browser.new_page()
            try:
                page.goto(str(api.base_url) + "/settings")
                expect(page.locator("#audio-review-provider")).to_have_value("vertex_gemini_live")
                page.goto(str(api.base_url))
                page.locator("#audio-file").set_input_files(
                    {"name": "synthetic.wav", "mimeType": "audio/wav", "buffer": wave_bytes(10)}
                )
                consent = page.get_by_role("checkbox", name="최대 8회", exact=False)
                expect(consent).not_to_be_checked()
                expect(page.locator("#submit-upload")).to_be_disabled()
                gaps = page.get_by_label("놓친 말소리 구간도 추가 검수")
                consent.check()
                gaps.check()
                expect(consent).not_to_be_checked()
                expect(page.locator("#submit-upload")).to_be_disabled()
                gaps.uncheck()
                consent.check()
                page.locator("#submit-upload").click()
                page.wait_for_url("**/jobs/*")
                with Worker(config, connections=con) as worker:
                    if interrupt_save:

                        def fail_publish(_result):
                            raise OSError("simulated interruption after final checkpoint")

                        monkeypatch.setattr(worker.files, "publish", fail_publish)
                        with pytest.raises(WorkerStorageError):
                            worker.run_once()
                    else:
                        assert worker.run_once()
                page.reload()
                expect(page.locator("#job-llm-mode")).to_contain_text("Vertex")
                expect(page.locator("#job-llm-usage")).to_contain_text("요청 시도 2회")
                if interrupt_save:
                    original_url = page.url
                    page.locator("#check-resume").click()
                    expect(page.locator("#resume-external")).to_contain_text("추가 최대 0회")
                    expect(page.locator("#resume-external")).to_contain_text(
                        "이전 2회 중 응답 미확인 0회"
                    )
                    expect(page.locator("#resume-start-stage")).to_contain_text(
                        "누락 구간 추가 검수 끔"
                    )
                    expect(page.locator("#resume-consent")).to_be_hidden()
                    page.locator("#submit-resume").click()
                    page.wait_for_url(lambda url: url != original_url and "/jobs/" in url)
                    with Worker(config, connections=con) as worker:
                        assert worker.run_once()
                    page.reload()
                    expect(page.locator("#job-llm-usage")).to_contain_text("요청 시도 0회")
                    page.locator("#timings-heading").click()
                    page.locator("#open-comparison").click()
                    expect(page.locator("#comparison-amounts")).to_contain_text(
                        "신규 요청 시도 0회"
                    )
                    expect(page.locator("#comparison-amounts")).to_contain_text("최종 결과 재사용")
                    expect(page.locator("#comparison-amounts")).to_contain_text("비용 없음 · 요청 0회")
                assert len(calls) == 2
            finally:
                page.close()


@media
@pytest.mark.browser
def test_browser_review_progress_partial_cost_and_historical_result(tmp_path, browser, monkeypatch):  # noqa: F811
    release_first, release_second = threading.Event(), threading.Event()

    def handler(req):
        payload = json.loads(json.loads(req.content)["contents"][0]["parts"][1]["text"])
        if payload["context_after"]:
            assert release_first.wait(30)
            return echo(req, change=True)
        assert release_second.wait(30)
        return httpx.Response(403)

    with service(tmp_path, handler) as (client, con, config, version):
        assert client.put(
            "/v1/admin/settings/pricing",
            json={
                "currency": "KRW",
                "effective_date": "2026-12-04",
                "clova_unit_price": "5",
                "vertex_input_per_1m": "1000",
                "vertex_output_per_1m": "2000",
            },
        ).is_success
        path = submit(client, version).headers["location"]
        profile = tmp_path / "engine.json"
        profile.write_text(config.local_engine.model_dump_json(), encoding="utf-8")
        monkeypatch.setenv("STT_LOCAL_ENGINE_CONFIG", str(profile))
        monkeypatch.setenv("STT_FFMPEG", FFMPEG)
        with socket.socket() as candidate:
            candidate.bind(("127.0.0.1", 0))
            port = candidate.getsockname()[1]
        with live_server(config.data_dir, port) as api, ThreadPoolExecutor(1) as pool:
            base = str(api.base_url)
            url = base + path.removeprefix("/v1")
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))

            def work():
                with Worker(config, connections=con) as worker:
                    return worker.run_once()

            future = pool.submit(work)
            try:
                page.goto(url)
                expect(page.locator("#processing-title")).to_have_text("Gemini 음성 검수 0/2")
                release_first.set()
                expect(page.locator("#processing-title")).to_have_text("Gemini 음성 검수 1/2")
                expect(page.locator("#processing-progress")).to_have_attribute("value", "50")
                page.goto(base)
                expect(page.get_by_role("progressbar", name="Gemini 음성 검수 1/2")).to_be_visible()
                release_second.set()
                assert future.result(15)
                page.get_by_role("link", name="synthetic.wav").click()
                expect(page.locator("#job-state")).to_have_text("부분 성공")
                page.locator("#review-warning").click()
                fallback = page.locator("#segments-list > li:visible")
                expect(fallback).to_have_count(1)
                expect(fallback).to_contain_text("원문 복구")
                expect(page.locator("#timeline-review .failed")).to_have_count(1)
                page.locator('[data-filter="local"]').click()
                page.locator("#review-query").fill("찾을 수 없는 단어")
                expect(page.locator("#review-matches")).to_have_text("검색 결과 0개")
                page.locator("#timeline-review .applied").click()
                expect(page.locator("#review-query")).to_be_empty()
                expect(page.locator("#segments-list > li:focus")).to_contain_text("Gemini 교정")
                expected = client.get(path + "/transcript").json()["text"]
                with page.expect_download() as downloaded:
                    page.locator("#download-txt").click()
                assert downloaded.value.path().read_bytes().decode() == expected
                assert publish(client, row(save(client, revision=2, config=vertex_config())))
                page.reload()
                expect(page.locator("#transcript-text")).to_have_text(expected)
                page.locator("#timings-heading").click()
                expect(page.locator("#job-audio-scope")).to_contain_text("전사된 발화의 음성")
                page.locator("#open-comparison").click()
                amounts = page.locator("#comparison-amounts")
                expect(amounts).to_contain_text("토큰 사용량 미확인 1회")
                expect(amounts).to_contain_text("0.15원 + α")
                expect(amounts).to_contain_text("확인된 토큰만의 예상액0.15원")
                expect(page.locator("#comparison-cost")).to_have_text("예상 비용 0.15원 + α")
                expect(page.locator("#comparison-cost-note")).to_contain_text("토큰 미확인 1/2회")
                expect(page.locator("#job-cost")).to_have_text("0.15원 + α")
                expect(page.locator("#comparison-quality")).to_contain_text("CER 미측정")
                audit = client.get(path + "/comparison").json()
                assert (
                    audit["cost"]["savings"] is None and audit["audio"]["current"]["amount"] is None
                )
                assert audit["audio"]["current"]["audio_tokens"] == 98
                assert "audio_tokens" in audit["audio"]["current"]["partial_token_fields"]
                assert not errors
            finally:
                release_first.set()
                release_second.set()
                page.close()


@media
@pytest.mark.browser
def test_browser_word_diff_highlights_word_and_minor_changes(tmp_path, browser, monkeypatch):  # noqa: F811
    def handler(req):
        body = json.loads(req.content)
        payload = json.loads(body["contents"][0]["parts"][1]["text"])
        slots = payload["segments"]
        # First chunk: real word change; second chunk: punctuation/spacing-only change
        texts = []
        for s in slots:
            if payload["context_after"]:
                texts.append({"id": s["id"], "text": s["draft"].replace("회의를", "안건을")})
            else:
                texts.append({"id": s["id"], "text": s["draft"].replace(" ", "")})
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {"parts": [{"text": json.dumps({"segments": texts})}]},
                    }
                ],
                "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 10},
            },
        )

    with service(tmp_path, handler) as (client, con, config, version):
        path = submit(client, version).headers["location"]
        with Worker(config, connections=con) as worker:
            assert worker.run_once()
        profile = tmp_path / "engine.json"
        profile.write_text(config.local_engine.model_dump_json(), encoding="utf-8")
        monkeypatch.setenv("STT_LOCAL_ENGINE_CONFIG", str(profile))
        monkeypatch.setenv("STT_FFMPEG", FFMPEG)
        with socket.socket() as candidate:
            candidate.bind(("127.0.0.1", 0))
            port = candidate.getsockname()[1]
        with live_server(config.data_dir, port) as api:
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            try:
                page.goto(str(api.base_url) + path.removeprefix("/v1"))
                page.locator("summary", has_text="구간 검수").click()
                items = page.locator("#segments-list > li")
                expect(items).to_have_count(2)
                # First slot: word substitution uses diff-del and diff-ins
                expect(items.nth(0).locator(".diff-del")).to_have_text("회의를")
                expect(items.nth(0).locator(".diff-ins")).to_have_text("안건을")
                expect(items.nth(0).locator(".segment-comparison p").nth(0)).to_have_text(
                    "오늘 회의를"
                )
                expect(items.nth(0).locator(".segment-comparison p").nth(1)).to_have_text(
                    "오늘 안건을"
                )
                # Second slot: spacing-only change uses diff-minor, not del/ins
                expect(items.nth(1).locator(".diff-del")).to_have_count(0)
                expect(items.nth(1).locator(".diff-ins")).to_have_count(0)
                expect(items.nth(1).locator(".diff-minor")).to_have_count(2)
                # Comparison page also highlights changed words
                page.locator("#timings-heading").click()
                page.locator("#open-comparison").click()
                expect(page.locator("#comparison-changes .diff-del")).to_have_text("회의를")
                expect(page.locator("#comparison-changes .diff-ins")).to_have_text("안건을")
                assert not errors
            finally:
                page.close()


@media
@pytest.mark.browser
def test_browser_pure_filler_toggle_filters_view_and_txt_without_touching_diff(
    tmp_path, browser, monkeypatch  # noqa: F811
):
    def handler(req):
        body = json.loads(req.content)
        payload = json.loads(body["contents"][0]["parts"][1]["text"])
        slots = payload["segments"]
        texts = []
        for s in slots:
            if payload["context_after"]:
                texts.append(
                    {"id": s["id"], "text": "어, 오늘 음... 그 이제 회의를 시작합니다."}
                )
            else:
                texts.append(
                    {"id": s["id"], "text": "아, 어? 아! \"음\" 오늘 회의를 마칩니다."}
                )
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {"parts": [{"text": json.dumps({"segments": texts})}]},
                    }
                ],
                "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 15},
            },
        )

    with service(tmp_path, handler) as (client, con, config, version):
        path = submit(client, version).headers["location"]
        with Worker(config, connections=con) as worker:
            assert worker.run_once()
        profile = tmp_path / "engine.json"
        profile.write_text(config.local_engine.model_dump_json(), encoding="utf-8")
        monkeypatch.setenv("STT_LOCAL_ENGINE_CONFIG", str(profile))
        monkeypatch.setenv("STT_FFMPEG", FFMPEG)
        with socket.socket() as candidate:
            candidate.bind(("127.0.0.1", 0))
            port = candidate.getsockname()[1]
        with live_server(config.data_dir, port) as api:
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            try:
                page.goto(str(api.base_url) + path.removeprefix("/v1"))
                raw_expected = (
                    '어, 오늘 음... 그 이제 회의를 시작합니다.\n아, 어? 아! "음" 오늘 회의를 마칩니다.'
                )
                clean_expected = (
                    '오늘 그 이제 회의를 시작합니다.\n어? 아! "음" 오늘 회의를 마칩니다.'
                )
                # Default OFF: raw text preserved, count shows 3 pure hesitations (어, 음... 아,)
                expect(page.locator("#filler-filter-bar")).to_be_visible()
                expect(page.locator("#hide-pure-fillers")).not_to_be_checked()
                expect(page.locator("#filler-filter-count")).to_have_text("(3개 감지)")
                expect(page.locator("#transcript-text")).to_have_text(raw_expected)
                with page.expect_download() as dl_raw:
                    page.locator("#download-txt").click()
                assert dl_raw.value.suggested_filename == "synthetic.txt"
                assert dl_raw.value.path().read_bytes().decode("utf-8") == raw_expected

                # Toggle ON: pure hesitations hidden; homographs/questions/exclamations/quotes kept
                page.locator("#hide-pure-fillers").check()
                expect(page.locator("#transcript-text")).to_have_text(clean_expected)
                expect(page.locator("#transcript-notice")).to_contain_text("순수 망설임 3개")
                with page.expect_download() as dl_clean:
                    page.locator("#download-txt").click()
                assert dl_clean.value.suggested_filename == "synthetic_망설임제외.txt"
                assert dl_clean.value.path().read_bytes().decode("utf-8") == clean_expected

                # Segment Diff view remains completely unmodified (raw text preserved)
                page.locator("#job-review > summary").click()
                expect(page.locator("#segments-list")).to_contain_text("어, 오늘 음...")
                expect(page.locator("#segments-list")).to_contain_text("아, 어? 아!")

                # Toggle OFF: raw text restored identically
                page.locator("#hide-pure-fillers").uncheck()
                expect(page.locator("#transcript-text")).to_have_text(raw_expected)
                assert not errors
            finally:
                page.close()


def test_transcript_download_filename_sanitization_and_rfc5987():
    from urllib.parse import quote

    from stt_service.api.jobs import _transcript_content_disposition, _transcript_download_name

    fallback = "11111111-1111-1111-1111-111111111111"
    assert _transcript_download_name("C02189.wav", fallback) == "C02189.txt"
    assert _transcript_download_name("2026.12.05.wav", fallback) == "2026.12.05.txt"
    assert _transcript_download_name("사회학 1강.m4a", fallback) == "사회학 1강.txt"
    assert _transcript_download_name("../../강의:1장?.wav", fallback) == "강의_1장_.txt"
    assert _transcript_download_name("CON.wav", fallback) == "CON_transcript.txt"
    assert _transcript_download_name("....wav", fallback) == f"{fallback}.txt"
    assert len(_transcript_download_name("가" * 180 + ".wav", fallback)) <= 124

    ascii_cd = _transcript_content_disposition("C02189.wav", fallback)
    assert ascii_cd == 'attachment; filename="C02189.txt"'
    kr_cd = _transcript_content_disposition("사회학 1강.wav", fallback)
    assert kr_cd.isascii()
    assert f'filename="{fallback}.txt"' in kr_cd
    assert f"filename*=UTF-8''{quote('사회학 1강.txt', safe='')}" in kr_cd


@media
@pytest.mark.browser
def test_browser_upload_settings_new_tab_and_consent_blocker_navigation(
    tmp_path, browser, monkeypatch  # noqa: F811
):
    with service(tmp_path, lambda req: echo(req)) as (client, con, config, _version):
        profile = tmp_path / "engine.json"
        profile.write_text(config.local_engine.model_dump_json(), encoding="utf-8")
        monkeypatch.setenv("STT_LOCAL_ENGINE_CONFIG", str(profile))
        monkeypatch.setenv("STT_FFMPEG", FFMPEG)
        with socket.socket() as candidate:
            candidate.bind(("127.0.0.1", 0))
            port = candidate.getsockname()[1]
        with live_server(config.data_dir, port) as api:
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            try:
                page.goto(str(api.base_url))
                expect(page.locator("#upload-transfer-badge")).to_have_text(
                    "외부 전송 · 파일별 동의 필요"
                )
                mode_link = page.locator("#open-mode-settings")
                nav_settings = page.locator('aside.sidebar a[href="/settings"]')
                expect(mode_link).not_to_have_attribute("target", "_blank")
                expect(nav_settings).not_to_have_attribute("target", "_blank")
                expect(page.locator("#settings-newtab-hint")).to_be_hidden()

                page.locator("#audio-file").set_input_files(
                    [
                        {
                            "name": f"lecture-{i}.wav",
                            "mimeType": "audio/wav",
                            "buffer": wave_bytes(10 + i),
                        }
                        for i in range(3)
                    ]
                )
                expect(mode_link).to_have_attribute("target", "_blank")
                expect(nav_settings).to_have_attribute("target", "_blank")
                expect(page.locator("#settings-newtab-hint")).to_be_visible()

                consents = page.locator('#upload-items input[data-consent="gemini"]')
                expect(consents).to_have_count(3)
                expect(page.locator("#upload-blocker")).to_have_text(
                    "3개 중 3개 파일의 전송 동의가 필요합니다"
                )
                for idx in range(3):
                    consents.nth(idx).check()
                expect(page.locator("#upload-blocker")).to_be_hidden()
                expect(page.locator("#submit-upload")).to_be_enabled()

                # Toggling additional-review option on 2nd file clears consent + explains why
                second_row = page.locator("#upload-items > li").nth(1)
                second_row.get_by_label("놓친 말소리 구간도 추가 검수").check()
                expect(consents.nth(1)).not_to_be_checked()
                expect(second_row.locator(".consent-reason")).to_have_text(
                    "추가 검수 옵션을 변경해 전송 범위를 다시 확인해 주세요."
                )
                expect(page.locator("#submit-upload")).to_be_disabled()
                expect(page.locator("#upload-blocker")).to_have_text(
                    "3개 중 1개 파일의 전송 동의가 필요합니다"
                )
                page.locator("#upload-blocker").click()
                expect(consents.nth(1)).to_be_focused()

                # Re-consenting clears the inline reason and blocker
                consents.nth(1).check()
                expect(second_row.locator(".consent-reason")).to_be_hidden()
                expect(page.locator("#upload-blocker")).to_be_hidden()
                expect(page.locator("#submit-upload")).to_be_enabled()
                assert not errors
            finally:
                page.close()
