import io
import json
import os
import socket
import wave
from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from conftest import wave_bytes
from fastapi.testclient import TestClient
from playwright.sync_api import expect
from test_browser import browser as browser_fixture
from test_connections import KEY, URL, admin, publish, row, save
from test_local_v2 import profile as v2_profile
from test_media_integration import FFMPEG, FFPROBE, live_server
from test_resident_engine import profile, requests
from test_vertex import assessor, vertex_profile, vertex_with_positions

from stt_service.adapters.engines.clova_web import ClovaStage
from stt_service.config import RuntimeConfig
from stt_service.domain.clova import ClovaTarget
from stt_service.main import create_app
from stt_service.worker import Worker

pytestmark = [
    pytest.mark.media,
    pytest.mark.skipif(
        os.name != "nt" or not FFMPEG or not FFPROBE, reason="Windows DPAPI and FFmpeg required"
    ),
]
browser = browser_fixture


def test_time_range_validation_keeps_original_window_without_a_call(tmp_path):
    wav = tmp_path / "short.wav"
    wav.write_bytes(wave_bytes(1))
    target = ClovaTarget(window_id="w0001", segment_id="s1", start_ms=500, end_ms=1100)
    from stt_service.domain.clova_batch import plan_clips

    (clip,) = plan_clips("individual", ["s1"], [target], ())
    result = ClovaStage._send(None, wav, target, clip)
    assert result.state == "mapping_failed" and result.attempt is None
    assert result.error.code == "CLOVA_MAPPING_FAILED"


def enable(api, *, budget=1, local_provider="resident"):
    admin(api)
    probe_only = row(save(api, provider="clova", invoke_url=URL), "clova")
    version = publish(api, probe_only, "clova")
    assert not version["pipeline_ready"]
    settings = api.get("/v1/admin/settings").json()
    patch = dict(
        expected_revision=settings["revision"],
        local_stt_provider=local_provider,
        cloud_stt_provider="clova",
        budget_ratio=budget,
    )
    assert api.patch("/v1/admin/settings", json=patch).status_code == 503
    allowed = row(
        save(
            api,
            provider="clova",
            revision=version["revision"],
            invoke_url=URL,
            config={"allow_job_audio_export": True},
        ),
        "clova",
    )
    allowed = publish(api, allowed, "clova")
    assert allowed["pipeline_ready"]
    assert api.patch("/v1/admin/settings", json=patch).status_code == 200
    return allowed


def submit(api, *, consent=True, request_key=None, seconds=90):
    return api.post(
        "/v1/jobs",
        headers={"Idempotency-Key": request_key or str(uuid4())},
        files={"file": ("fixture.wav", wave_bytes(seconds))},
        data={"confirm_clova_audio": "true" if consent else "false"},
    )


def worker(config, transport):
    result = Worker(config)
    result.connections.transport = httpx.MockTransport(transport)
    return result


@pytest.mark.parametrize(
    ("local_provider", "legacy"), [("resident", False), ("v2", False), ("v2", True)]
)
def test_clova_confirm_pin_replace_empty_unknown_and_on_budget_resume(
    tmp_path, local_provider, legacy, monkeypatch
):
    if legacy:
        # Persist the original selection and per-window result formats.
        from stt_service.adapters.engines import clova_web
        from stt_service.domain.clova_plan import ClovaPlan
        from stt_service.domain.clova_receipt import ClovaReceipt
        from stt_service.domain.models import ExecutionSettings

        monkeypatch.setattr(ExecutionSettings, "for_new_jobs", lambda settings: settings)
        write = clova_web.checkpoint
        groups = {}

        def old_writer(stage, unit, value):
            if stage == "clova_plan":
                groups.update(
                    {
                        key: (clip, members)
                        for key, clip, members in ClovaPlan.model_validate(value).requests()
                    }
                )
                value = {
                    key: entry
                    for key, entry in value.items()
                    if key not in {"clips", "transfer_mode", "selection_policy"}
                }
            if stage == "clova_result":
                receipt = ClovaReceipt.model_validate(value)
                (window,) = receipt.project(*groups[unit])
                value = window.model_dump(mode="json", exclude={"request_id"})
            return write(stage, unit, value)

        monkeypatch.setattr(clova_web, "checkpoint", old_writer)
    engine_profile = v2_profile if local_provider == "v2" else profile
    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        local_engine=engine_profile(tmp_path, "clova_many").model_copy(
            update={"max_duration_ms": 120000}
        ),
        ffmpeg=FFMPEG,
        ffprobe=FFPROBE,
    )
    calls = []

    def provider(request):
        assert request.url.path.endswith("/recognizer/upload")
        assert request.headers["X-CLOVASPEECH-API-KEY"] == KEY
        with wave.open(io.BytesIO(request.content[request.content.index(b"RIFF") :]), "rb") as clip:
            assert clip.getframerate() == 16000 and clip.getnframes() == 12800
        calls.append(request)
        if len(calls) == 2:
            return httpx.Response(200, json={"result": "COMPLETED", "segments": []})
        if len(calls) == 3:
            return httpx.Response(503)
        if len(calls) == 4:
            raise httpx.ReadTimeout("PRIVATE_PROVIDER_TEXT", request=request)
        return httpx.Response(200, json={"result": "COMPLETED", "text": "CLOVA 교체"})

    with TestClient(create_app(config), base_url="http://127.0.0.1") as api:
        connection = enable(api, local_provider=local_provider)
        assert (
            submit(api, consent=False).json()["error"]["code"] == "EXTERNAL_CONFIRMATION_REQUIRED"
        )
        key = str(uuid4())
        upload = submit(api, request_key=key)
        assert upload.status_code == 202, upload.text
        assert submit(api, request_key=key, consent=False).status_code == 409
        parent = upload.headers["location"]
        second = row(
            save(
                api,
                provider="clova",
                revision=connection["revision"],
                key=KEY + "_SECOND",
                invoke_url=URL,
                config={"allow_job_audio_export": True},
            ),
            "clova",
        )
        publish(api, second, "clova")
        with worker(config, provider) as service:
            assert service.run_once()
        assert len(calls) == 4, api.get(parent).json()
        result = api.get(parent + "/segments").json()
        assert [item["state"] for item in result["clova"]["windows"]] == [
            "replaced",
            "empty",
            "failed",
            "unconfirmed",
        ]
        assert connection["active_version"] not in json.dumps(result)
        assert "audio_sha256" not in json.dumps(result)
        assert [item["local_text"] for item in result["segments"]] == ["합성 문장 확인"] * 4
        assert api.get(parent + "/transcript?format=txt").text.splitlines() == [
            "CLOVA 교체",
            "합성 문장 확인",
            "합성 문장 확인",
            "합성 문장 확인",
        ]
        assert api.get(parent).json()["outcome"] == "partial_success"
        assert api.get(parent).json()["cost"]["actual_external_request_count"] is None
        assert "PRIVATE_PROVIDER_TEXT" not in json.dumps(result)
        plan = api.get(parent + "/resume-plan").json()
        assert plan["available"] and plan["from_stage"] == "clova_retranscription"
        assert plan["external_segment_ids"] == ["4"]
        assert plan["max_external_requests"] == 1 and plan["external_audio_ms"] == 800
        body = {"expected_plan_revision": plan["plan_revision"]}
        headers = {"Idempotency-Key": str(uuid4())}
        assert api.post(parent + "/resume", json=body, headers=headers).status_code == 409
        retry = api.post(
            parent + "/resume", json=body | {"confirm_external_requests": True}, headers=headers
        )
        assert retry.status_code == 202, retry.text
        with worker(config, provider) as service:
            assert service.run_once()
        child = retry.headers["location"]
        assert len(calls) == 5
        if local_provider == "v2":
            assert len((tmp_path / "calls.txt").read_text().splitlines()) == 1
            original = api.get(parent + "/transcription-v2").json()["transcription"]
            after = api.get(child + "/transcription-v2").json()["transcription"]
            assert after == original
            assert len(after["vad_regions"]) == 4
        else:
            assert len(requests(tmp_path)) == 1
        resumed = api.get(child + "/segments").json()["clova"]
        assert resumed["previous_attempts"] == 4
        assert [item["reused"] for item in resumed["windows"]] == [True, True, False, True]
        assert resumed["windows"][2]["state"] == "replaced"
        assert not api.get(child + "/resume-plan").json()["available"]
        assert api.get(parent + "/segments").json() == result
    with TestClient(create_app(config), base_url="http://127.0.0.1") as api:
        assert api.get(child + "/transcript?format=txt").text.splitlines()[2] == "CLOVA 교체"


@pytest.mark.parametrize(
    ("fixture", "seconds", "units", "count", "interrupt"),
    [
        ("two_six", 6, 1, 2, None),
        ("four_ten", 10, 3, 4, "after_receipt"),
        ("four_ten", 10, 3, 4, "before_receipt"),
    ],
)
def test_concatenated_request_rounding_and_recovery(
    tmp_path, monkeypatch, fixture, seconds, units, count, interrupt
):
    from stt_service.domain.clova_receipt import ClovaReceipt

    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        local_engine=v2_profile(tmp_path, fixture),
        ffmpeg=FFMPEG,
        ffprobe=FFPROBE,
    )
    calls = []

    def provider(request):
        calls.append(1)
        with wave.open(io.BytesIO(request.content[request.content.index(b"RIFF") :]), "rb") as clip:
            assert clip.getnframes() == seconds * count * 16000
        if interrupt == "before_receipt":
            raise SystemExit("lost response")
        return httpx.Response(
            200,
            json={
                "result": "COMPLETED",
                "segments": [
                    {
                        "start": index * seconds * 1000,
                        "end": (index + 1) * seconds * 1000,
                        "text": f"교체 {index}",
                    }
                    for index in range(count)
                ],
            },
        )

    with TestClient(create_app(config), base_url="http://127.0.0.1") as api:
        enable(api, local_provider="v2")

        def mode(value):
            revision = api.get("/v1/admin/settings").json()["revision"]
            assert (
                api.patch(
                    "/v1/admin/settings",
                    json={"expected_revision": revision, "clova_transfer_mode": value},
                ).status_code
                == 200
            )

        mode("concatenated")
        path = submit(api, seconds=60).headers["location"]
        mode("individual")
        if interrupt:

            def stop(*args):
                raise SystemExit("after receipt but before mapping")

            with monkeypatch.context() as patch:
                if interrupt == "after_receipt":
                    patch.setattr(ClovaReceipt, "project", stop)
                with worker(config, provider) as service, pytest.raises(SystemExit):
                    service.run_once()
            with worker(config, lambda _: pytest.fail("unexpected upload")):
                pass
            plan = api.get(path + "/resume-plan").json()
            assert plan["available"] and not plan["external_requests_required"], plan
            stages = [unit["stage"] for unit in plan["execute_units"]]
            assert ("clova_mapping" in stages) == (interrupt == "after_receipt")
            assert plan["external_audio_ms"] == 0 and plan["external_history_count"] == 1
            child = api.post(
                path + "/resume",
                headers={"Idempotency-Key": str(uuid4())},
                json={"expected_plan_revision": plan["plan_revision"]},
            )
            assert child.status_code == 202, child.text
            path = child.headers["location"]
        with worker(config, provider) as service:
            assert service.run_once()
        assert calls == [1]
        assert len((tmp_path / "calls.txt").read_text().splitlines()) == 1
        result = api.get(path + "/segments").json()
        run = result["clova"]
        assert run["transfer_mode"] == "concatenated"
        assert run["new_attempts"] == (0 if interrupt else 1)
        assert run["previous_estimated_units"] + run["new_estimated_units"] == units
        assert api.get(path).json()["cost"]["estimated_billable_seconds"] == (
            0 if interrupt else units * 15
        )
        timing = api.get(path).json()["timings"]
        progress = next(
            s["progress"] for s in timing["stages"] if s["stage"] == "clova_retranscription"
        )
        assert progress["total"] == progress["completed"] == 1
        assert progress["segments"] == count
        operations = timing["clova_operations"]
        if interrupt:
            assert "provider_call" not in operations and "render_wav" not in operations
            assert timing["max_clova_wav_bytes"] is None
        else:
            assert operations["provider_call"]["calls"] == operations["render_wav"]["calls"] == 1
            assert timing["max_clova_wav_bytes"] == 44 + seconds * count * 32000
        if interrupt != "before_receipt":
            assert operations["assign_response"]["calls"] == 1
        else:
            assert not operations
        assert all(item["elapsed_ms"] >= 0 for item in operations.values())
        pricing = api.put(
            "/v1/admin/settings/pricing",
            json={"currency": "KRW", "effective_date": "2026-11-28", "clova_unit_price": "20"},
        )
        assert pricing.status_code == 200
        estimate = api.get(path + "/comparison").json()["cost"]["clova"]
        if interrupt == "before_receipt":
            assert estimate is None
        else:
            assert Decimal(estimate) == units * 20
        assert {w["request_id"] for w in run["windows"]} == {"w0001"}
        if interrupt == "before_receipt":
            assert all(w["state"] == "unconfirmed" for w in run["windows"])
            assert all(s["local_text"] == s["text"] for s in result["segments"])
        else:
            assert [s["text"] for s in result["segments"]] == [f"교체 {i}" for i in range(count)]


@pytest.mark.parametrize(
    ("budget", "sent_ms", "billed"), [(0.25, [], 0), (0.5, [15390], 2), (1, [31636], 3)]
)
def test_long_v2_segments_share_true_word_boundary(tmp_path, budget, sent_ms, billed):
    from stt_service.domain.models import CURRENT_CLOVA_SELECTION

    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        local_engine=v2_profile(tmp_path, "long_adjacent"),
        ffmpeg=FFMPEG,
        ffprobe=FFPROBE,
    )
    calls = []

    def provider(request):
        with wave.open(io.BytesIO(request.content[request.content.index(b"RIFF") :]), "rb") as clip:
            calls.append(clip.getnframes() // 16)
        chunks = [{"start": 0, "end": 15390, "text": "첫 구간"}]
        if calls[-1] > 15390:
            chunks.append({"start": 15390, "end": 31636, "text": "둘째 구간"})
        body = {"result": "COMPLETED", "segments": chunks}
        if len(chunks) == 1:
            body["text"] = "첫 구간 전체"
        return httpx.Response(200, json=body)

    with TestClient(create_app(config), base_url="http://127.0.0.1") as api:
        enable(api, budget=budget, local_provider="v2")
        settings = api.get("/v1/admin/settings").json()
        assert settings["clova_selection_policy"] == CURRENT_CLOVA_SELECTION
        api.patch(
            "/v1/admin/settings",
            json={"expected_revision": settings["revision"], "clova_transfer_mode": "concatenated"},
        ).raise_for_status()
        path = submit(api, seconds=60).headers["location"]
        with worker(config, provider) as service:
            service.run_once()
        job = api.get(path).json()
        assert job["outcome"] == "success", job
        assert calls == sent_ms
        assert job["cost"]["estimated_billable_seconds"] == billed * 15
        collection = api.get(path + "/segments").json()
        a, b = collection["segments"]
        assert a["end_ms"] - b["start_ms"] == 1
        windows = collection["clova"]["windows"]
        if budget == 0.5:
            assert a["text"] == "첫 구간 전체"
        if budget == 1:
            assert [a["text"], b["text"]] == ["첫 구간", "둘째 구간"]
            assert windows[0]["target"]["end_ms"] == windows[1]["target"]["start_ms"] == 15390
        assert len(windows) == {0.25: 0, 0.5: 1, 1: 2}[budget]


def test_resume_uses_duration_v2_boundaries_after_sample_policy_upgrade(tmp_path, monkeypatch):
    from stt_service.domain.clova_receipt import ClovaReceipt
    from stt_service.domain.models import DURATION_CLOVA_SELECTION, ExecutionSettings

    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        local_engine=v2_profile(tmp_path, "sample_ties"),
        ffmpeg=FFMPEG,
        ffprobe=FFPROBE,
    )

    def fail_projection(*args):
        raise SystemExit("interrupted after response")

    with TestClient(create_app(config), base_url="http://127.0.0.1") as api:
        enable(api, local_provider="v2")
        revision = api.get("/v1/admin/settings").json()["revision"]
        api.patch(
            "/v1/admin/settings",
            json={"expected_revision": revision, "clova_transfer_mode": "concatenated"},
        ).raise_for_status()
        with monkeypatch.context() as patch:
            patch.setattr(
                ExecutionSettings,
                "for_new_jobs",
                lambda s: s.model_copy(update={"clova_selection_policy": DURATION_CLOVA_SELECTION}),
            )
            path = submit(api, seconds=60).headers["location"]
        with monkeypatch.context() as patch:
            patch.setattr(ClovaReceipt, "project", fail_projection)
            with (
                worker(
                    config,
                    lambda _: httpx.Response(
                        200,
                        json={
                            "result": "COMPLETED",
                            "segments": [
                                {"start": 0, "end": 15001, "text": "첫째"},
                                {"start": 15001, "end": 30001, "text": "둘째"},
                            ],
                        },
                    ),
                ) as service,
                pytest.raises(SystemExit),
            ):
                service.run_once()

        def offline(_):
            pytest.fail("resume must not upload")

        with worker(config, offline):
            pass
        plan = api.get(path + "/resume-plan").json()
        assert plan["available"] and not plan["external_requests_required"]
        child = api.post(
            path + "/resume",
            headers={"Idempotency-Key": str(uuid4())},
            json={"expected_plan_revision": plan["plan_revision"]},
        )
        child.raise_for_status()
        with worker(config, offline) as service:
            service.run_once()
        collection = api.get(child.headers["location"] + "/segments").json()
        a, b = collection["clova"]["windows"]
        assert (a["target"]["start_ms"], a["target"]["end_ms"]) == (501, 15502)
        assert a["reused"] and b["reused"] and a["state"] == "replaced"


def test_offline_plan_from_local_only_v2_result_with_long_segments(tmp_path, capsys):
    from test_local_v2 import select_v2

    from stt_service.clova_batch_compare import main

    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        local_engine=v2_profile(tmp_path, "long_adjacent"),
        ffmpeg=FFMPEG,
        ffprobe=FFPROBE,
    )
    with TestClient(create_app(config), base_url="http://127.0.0.1") as api:
        select_v2(api)
        path = submit(api, seconds=60, consent=False).headers["location"]
        with Worker(config) as service:
            service.run_once()
        assert api.get(path).json()["outcome"] == "success"
    result = config.data_dir / "jobs" / path.rsplit("/", 1)[1] / "result.json"
    assert main([str(result), "--budget", "1", "--unit-price-krw", "5"]) == 0
    report = capsys.readouterr().out
    assert "개별 전송\t2\t31.636\t4\t20" in report
    assert "선택 구간 연결\t1\t31.636\t3\t15" in report


@pytest.mark.parametrize("quota_left", [False, True])
def test_batch_retry_uses_rounded_budget_and_lists_all_members(tmp_path, quota_left):
    fixture = "two_six" if quota_left else "four_ten"
    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        local_engine=v2_profile(tmp_path, fixture),
        ffmpeg=FFMPEG,
        ffprobe=FFPROBE,
    )
    with TestClient(create_app(config), base_url="http://127.0.0.1") as api:
        enable(api, local_provider="v2")
        revision = api.get("/v1/admin/settings").json()["revision"]
        assert (
            api.patch(
                "/v1/admin/settings",
                json={"expected_revision": revision, "clova_transfer_mode": "concatenated"},
            ).status_code
            == 200
        )
        path = submit(api, seconds=60).headers["location"]
        with worker(config, lambda _: httpx.Response(503)) as service:
            service.run_once()
        plan = api.get(path + "/resume-plan").json()
        assert plan["available"] == quota_left
        if quota_left:
            assert plan["external_segment_ids"] == ["1", "2"]
            assert plan["external_audio_ms"] == 12000 and plan["max_external_requests"] == 1
            confirmed = api.post(
                path + "/resume",
                headers={"Idempotency-Key": str(uuid4())},
                json={
                    "expected_plan_revision": plan["plan_revision"],
                    "confirm_external_requests": True,
                },
            )
            path = confirmed.headers["location"]
            with worker(
                config,
                lambda _: httpx.Response(200, json={"result": "COMPLETED", "text": "시각 없음"}),
            ) as service:
                service.run_once()
            windows = api.get(path + "/segments").json()["clova"]["windows"]
            assert all(w["state"] == "mapping_failed" and w["attempted"] for w in windows)
            remap = api.get(path + "/resume-plan").json()
            assert remap["available"] and not remap["external_requests_required"]
            child = api.post(
                path + "/resume",
                headers={"Idempotency-Key": str(uuid4())},
                json={"expected_plan_revision": remap["plan_revision"]},
            )
            with worker(config, lambda _: pytest.fail("remap must be offline")) as service:
                service.run_once()
            run = api.get(child.headers["location"] + "/segments").json()["clova"]
            assert run["previous_attempts"] == 2 and run["new_attempts"] == 0
            assert all(w["reused"] and w["state"] == "mapping_failed" for w in run["windows"])


def test_v2_clova_quota_stops_remaining_uploads_and_keeps_whisper(tmp_path):
    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        local_engine=v2_profile(tmp_path, "clova_many"),
        ffmpeg=FFMPEG,
        ffprobe=FFPROBE,
    )
    calls = []

    def provider(request):
        calls.append(request)
        return httpx.Response(200, json={"result": "FAILED", "message": "quota exceeded"})

    with TestClient(create_app(config), base_url="http://127.0.0.1") as api:
        enable(api, local_provider="v2")
        upload = submit(api, seconds=60)
        assert upload.status_code == 202, upload.text
        with worker(config, provider) as service:
            assert service.run_once()
        path = upload.headers["location"]
        result = api.get(path + "/segments").json()
        assert len(calls) == 1
        assert api.get(path).json()["outcome"] == "partial_success"
        assert [w["state"] for w in result["clova"]["windows"]] == [
            "failed",
            "not_sent",
            "not_sent",
            "not_sent",
        ]
        assert all(
            w["error"]["code"] == "PROVIDER_QUOTA_EXCEEDED" for w in result["clova"]["windows"]
        )
        assert all(segment["text"] == segment["local_text"] for segment in result["segments"])


def test_zero_budget_never_sends_audio_and_requires_no_consent(tmp_path):
    config = RuntimeConfig(
        data_dir=tmp_path / "data", local_engine=profile(tmp_path), ffmpeg=FFMPEG, ffprobe=FFPROBE
    )
    with TestClient(create_app(config), base_url="http://127.0.0.1") as api:
        enable(api, budget=0)
        upload = submit(api, consent=False, seconds=1)
        assert upload.status_code == 202
        with worker(config, lambda _: pytest.fail("zero budget")) as service:
            service.run_once()
        path = upload.headers["location"]
        assert api.get(path).json()["outcome"] == "success"
        assert api.get(path + "/segments").json()["clova"]["windows"] == []


def test_prepared_attempt_survives_interruption_and_is_not_sent_again(tmp_path):
    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        local_engine=profile(tmp_path, "clova_many"),
        ffmpeg=FFMPEG,
        ffprobe=FFPROBE,
    )
    with TestClient(create_app(config), base_url="http://127.0.0.1") as api:
        enable(api)
        parent = submit(api, seconds=59).headers["location"]
        seen = []

        def interrupt(request):
            seen.append(request)
            raise SystemExit("synthetic process interruption after attempt reservation")

        with worker(config, interrupt) as service, pytest.raises(SystemExit):
            service.run_once()
        with worker(config, lambda _: pytest.fail("no automatic retry")):
            pass
        plan = api.get(parent + "/resume-plan").json()
        assert plan["available"] and plan["external_segment_ids"] == ["3", "4", "5"]
        assert plan["external_history_count"] == 1 and plan["max_external_requests"] == 3
        resume = api.post(
            parent + "/resume",
            headers={"Idempotency-Key": str(uuid4())},
            json={
                "expected_plan_revision": plan["plan_revision"],
                "confirm_external_requests": True,
            },
        )
        assert resume.status_code == 202, resume.text

        def completed(request):
            seen.append(request)
            return httpx.Response(200, json={"result": "COMPLETED", "text": "교체"})

        with worker(config, completed) as service:
            service.run_once()
        child = resume.headers["location"]
        windows = api.get(child + "/segments").json()["clova"]["windows"]
        assert len(seen) == 4 and len(requests(tmp_path)) == 1
        assert [w["state"] for w in windows] == ["unconfirmed", "replaced", "replaced", "replaced"]
        assert windows[0]["reused"] is True


def test_resume_after_llm_failure_confirms_clova_before_any_audio_is_sent(tmp_path):
    from test_llm import envelope

    from stt_service.adapters.engines.llm import OllamaRiskAssessor
    from stt_service.domain.llm import OllamaRiskConfig

    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        local_engine=profile(tmp_path),
        local_llm=OllamaRiskConfig(model="TEST DOUBLE"),
        ffmpeg=FFMPEG,
        ffprobe=FFPROBE,
    )
    with TestClient(create_app(config), base_url="http://127.0.0.1") as api:
        enable(api)
        revision = api.get("/v1/admin/settings").json()["revision"]
        response = api.patch(
            "/v1/admin/settings", json={"expected_revision": revision, "llm_provider": "ollama"}
        )
        assert response.status_code == 200
        upload = submit(api, seconds=16)
        path = upload.headers["location"]
        with worker(config, lambda _: pytest.fail("CLOVA cannot run after failed LLM")) as service:
            service.processor.pipeline.risk_providers["ollama"] = OllamaRiskAssessor(
                config.local_llm, transport=httpx.MockTransport(lambda _: httpx.Response(503))
            )
            service.run_once()
        assert api.get(path).json()["warnings"]
        plan = api.get(path + "/resume-plan").json()
        assert plan["available"] and plan["from_stage"] == "llm_risk"
        assert plan["external_requests_required"] and plan["clova_after_requests"] == 2
        body = {"expected_plan_revision": plan["plan_revision"]}
        headers = {"Idempotency-Key": str(uuid4())}
        assert api.post(path + "/resume", json=body, headers=headers).status_code == 409
        child = api.post(
            path + "/resume", json=body | {"confirm_external_requests": True}, headers=headers
        )
        assert child.status_code == 202, child.text
        with worker(
            config, lambda _: httpx.Response(200, json={"result": "COMPLETED", "text": "CLOVA"})
        ) as service:
            service.processor.pipeline.risk_providers["ollama"] = OllamaRiskAssessor(
                config.local_llm,
                transport=httpx.MockTransport(lambda req: httpx.Response(200, json=envelope(req))),
            )
            service.run_once()
        assert api.get(child.headers["location"] + "/transcript").json()["text"] == "CLOVA"
        assert len(requests(tmp_path)) == 1


@pytest.mark.browser
@pytest.mark.parametrize("gemini, clova_status", [(False, 200), (True, 200), (False, 400)])
def test_browser_requires_upload_confirmation_and_compares_clova_with_local(
    tmp_path, browser, monkeypatch, gemini, clova_status
):
    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        local_engine=v2_profile(tmp_path),
        ffmpeg=FFMPEG,
        ffprobe=FFPROBE,
    )
    engine = tmp_path / "engine.json"
    engine.write_text(config.local_engine.model_dump_json(), encoding="utf-8")
    monkeypatch.setenv("STT_LOCAL_ENGINE_CONFIG", str(engine))
    if gemini:
        config = replace(config, vertex_llm=vertex_profile())
        vertex = tmp_path / "vertex.json"
        vertex.write_text(config.vertex_llm.model_dump_json(), encoding="utf-8")
        monkeypatch.setenv("STT_VERTEX_CONFIG", str(vertex))
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        port = candidate.getsockname()[1]
    context = browser.new_context(accept_downloads=True)
    context.grant_permissions(["clipboard-read", "clipboard-write"])
    page = context.new_page()
    try:
        with live_server(config.data_dir, port) as api:
            enable(api, local_provider="v2")
            if gemini:
                settings = api.get("/v1/admin/settings").json()
                response = api.patch(
                    "/v1/admin/settings",
                    json={
                        "expected_revision": settings["revision"],
                        "llm_provider": "vertex_gemini",
                        "clova_transfer_mode": "concatenated",
                    },
                )
                assert response.status_code == 200, response.text
            page.goto(str(api.base_url))
            expect(page.locator("#clova-upload-confirmation")).to_be_visible()
            expect(page.locator("#upload-llm")).to_contain_text("로컬 STT · v2")
            expect(page.locator("#upload-llm")).to_contain_text("CLOVA Speech 예산 100%")
            mode = page.locator("#mode-description")
            expect(mode).to_contain_text("CLOVA Speech · 동의한 작업의 선택 음성 구간")
            if gemini:
                expect(mode).to_contain_text("Vertex Gemini · 전사 텍스트와 문맥")
            page.locator("#audio-file").set_input_files(
                {"name": "fixture.wav", "mimeType": "audio/wav", "buffer": wave_bytes(1)}
            )
            expect(page.locator("#submit-upload")).to_be_disabled()
            page.locator("#confirm-clova-audio").check()
            page.locator("#submit-upload").click()
            page.wait_for_url("**/jobs/*")
            job_id = page.url.rsplit("/", 1)[-1]
            settings = api.get("/v1/admin/settings").json()
            updated = api.patch(
                "/v1/admin/settings",
                json={
                    "expected_revision": settings["revision"],
                    "cloud_stt_provider": "none",
                    "llm_provider": "none",
                },
            )
            assert updated.status_code == 200, updated.text
            expect(mode).to_contain_text("CLOVA Speech")
            if gemini:
                expect(mode).to_contain_text("Vertex Gemini")
            with worker(
                config,
                lambda _: httpx.Response(
                    clova_status, json={"result": "COMPLETED", "text": "CLOVA 결과"}
                ),
            ) as service:
                if gemini:
                    service.processor.pipeline.risk_providers["vertex_gemini"] = assessor(
                        config.vertex_llm,
                        lambda request: httpx.Response(
                            200, json=vertex_with_positions(request, [[(0, 1), (0, 99)]])
                        ),
                    )
                assert service.run_once()
            expected_text = "CLOVA 결과" if clova_status == 200 else "오늘 회의를"
            expect(page.locator("#transcript-text")).to_have_text(expected_text)
            expect(page.locator("#v2-summary")).to_have_text(
                "Whisper v2 원본 · VAD 구간 1개 · 단어 2개"
            )
            expect(page.locator("#job-quality")).to_be_hidden()
            page.locator("#copy-transcript").click()
            expect(page.locator("#copy-transcript-status")).to_have_text(
                "최종 전사문을 복사했습니다."
            )
            assert page.evaluate("navigator.clipboard.readText()") == expected_text
            page.locator(".segments-panel > summary").click()
            if clova_status == 200:
                expect(page.get_by_text("CLOVA 결과 채택")).to_be_visible()
                comparison = page.locator(".segment-comparison")
                expect(comparison.locator("h3")).to_have_text(["Whisper 원문", "최종문"])
                expect(comparison.locator("p")).to_have_text(["오늘 회의를", "CLOVA 결과"])
            else:
                expect(page.locator("#job-ratio")).to_have_text("0%")
                expect(page.locator("#job-attempt-ratio")).not_to_have_text("0%")
                expect(page.locator("#job-failed-count")).to_have_text("1구간")
            if gemini:
                expect(page.get_by_text("LLM 유효 위치 1곳 · 잘못된 위치 1곳 제외")).to_be_visible()
                expect(page.locator(".segment-comparison mark")).to_have_text("오")
                page.locator("#timings-heading").click()
                expect(page.locator("#clova-operation-timings")).to_contain_text("CLOVA 요청 1회")
                expect(page.locator("#hybrid-new-attempts")).to_have_text(
                    "선택 구간 연결 · 원본 1구간 · 이번 실행 요청 1회 · 예상 1단위"
                )
            with page.expect_download() as pending:
                page.locator("#download-txt").click()
            assert pending.value.path().read_text(encoding="utf-8") == expected_text
            page.goto(str(api.base_url))
            expect(mode).not_to_contain_text("CLOVA Speech")
            listing = page.get_by_role("row").filter(
                has=page.locator(f'a[href^="/jobs/{job_id}?"]')
            )
            badges = ["로컬 STT · v2", "CLOVA Speech"]
            if gemini:
                badges.insert(1, "외부 LLM · Vertex Gemini")
            expect(listing.locator(".job-engine")).to_have_text(badges)
            if clova_status == 400:
                expect(listing.locator('[data-field="ratio"]')).to_have_text("0%")
    finally:
        context.close()
