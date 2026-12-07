import copy
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from conftest import wave_bytes
from fastapi.testclient import TestClient
from pydantic import ValidationError
from test_media_integration import FFMPEG, FFPROBE
from test_worker_process import wait_for
from v2_fixture import document

from stt_service.adapters.db.store import Store
from stt_service.adapters.engines.llm import OllamaRiskAssessor
from stt_service.adapters.engines.local import ConfiguredPipeline
from stt_service.adapters.engines.v2 import V2Transcriber
from stt_service.config import RuntimeConfig
from stt_service.domain.llm import OllamaRiskConfig
from stt_service.domain.local_engine import V2EngineConfig, load_engine_config
from stt_service.domain.models import ServiceError
from stt_service.domain.results import PipelineResult
from stt_service.domain.transcript_v2 import V2Document
from stt_service.main import create_app
from stt_service.worker import Worker


def profile(tmp_path, mode="success", **overrides):
    return V2EngineConfig(
        command=(
            sys.executable,
            "-u",
            str(Path(__file__).with_name("v2_fixture.py")),
            mode,
            str(tmp_path / "calls.txt"),
        ),
        working_directory=tmp_path,
        max_duration_ms=60000,
        code_revision="a" * 40,
        assets_revision="b" * 64,
        **overrides,
    )


def configuration(tmp_path, **overrides):
    return RuntimeConfig(
        data_dir=tmp_path / "data",
        local_engine=profile(tmp_path, **overrides),
        ffmpeg=FFMPEG,
        ffprobe=FFPROBE,
    )


def select_v2(client, llm="none"):
    settings = client.get("/v1/admin/settings").json()
    assert settings["supported_providers"]["local_stt"] == ["mock", "v2"]
    response = client.patch(
        "/v1/admin/settings",
        json={
            "expected_revision": settings["revision"],
            "local_stt_provider": "v2",
            "llm_provider": llm,
        },
    )
    assert response.status_code == 200, response.text


def submit(client):
    response = client.post(
        "/v1/jobs",
        files={"file": ("한글 공백.wav", wave_bytes(1))},
        data={"duplicate_policy": "create"},
    )
    assert response.status_code == 202, response.text
    return response.headers["location"]


@pytest.mark.skipif(not FFMPEG or not FFPROBE, reason="media tools required")
def test_v2_progress_is_readable_while_job_is_running(tmp_path):
    config = configuration(tmp_path, mode="progress")

    def process():
        with Worker(config) as worker:
            assert worker.run_once()

    with TestClient(create_app(config), base_url="http://127.0.0.1") as api:
        select_v2(api)
        path = submit(api)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(process)
            for kind, done, total in [("whisper", 16, 25), ("recheck", 2, 3)]:

                def observed():
                    job = api.get(path).json()
                    stages = (job.get("timings") or {}).get("stages", [])
                    if job["status"] != "running" or not stages:
                        return False
                    p = stages[-1].get("progress") or {}
                    return (p.get("kind"), p.get("completed"), p.get("total")) == (
                        kind,
                        done,
                        total,
                    )

                try:
                    wait_for(observed)
                finally:
                    (tmp_path / ("calls." + kind)).touch()
            future.result(timeout=10)
        job = api.get(path).json()
        assert job["outcome"] == "success"
        progress = next(
            s["progress"] for s in job["timings"]["stages"] if s["stage"] == "local_transcription"
        )
        assert (progress["kind"], progress["completed"], progress["total"]) == ("recheck", 3, 3)


@pytest.mark.parametrize("mode", ["success", "fragmented", "stderr_flood", "silence", "vad_only"])
def test_session_reuses_process_and_drains_both_pipes(tmp_path, mode, caplog):
    client = V2Transcriber(profile(tmp_path, mode))
    try:
        first = client.transcribe(tmp_path / "한글 음성.wav", tmp_path / "first.json", 1000)
        pid = client.process.pid
        second = client.transcribe(tmp_path / "other.wav", tmp_path / "second.json", 1000)
        assert first == second
        assert client.process.pid == pid
        calls = [line.split() for line in (tmp_path / "calls.txt").read_text().splitlines()]
        assert calls[0][0] == calls[1][0]  # Windows venv may have a launcher parent PID.
        assert [c[1] for c in calls] == ["1", "2"]
        if mode == "vad_only":
            assert first.vad_regions and not first.segments
        assert "FAKE_PRIVATE" not in caplog.text
    finally:
        client.close()


@pytest.mark.parametrize(
    "mode,code",
    [
        ("bad_reference", "ENGINE_CONTRACT_INVALID"),
        ("outside_time", "ENGINE_CONTRACT_INVALID"),
        ("missing_vad", "ENGINE_CONTRACT_INVALID"),
        ("missing_output", "ENGINE_CONTRACT_INVALID"),
        ("bad_ack", "ENGINE_CONTRACT_INVALID"),
        ("log_stdout", "ENGINE_CONTRACT_INVALID"),
        ("lost_ack", "ENGINE_RESULT_UNCONFIRMED"),
        ("timeout", "ENGINE_TIMEOUT"),
        ("output_limit", "ENGINE_OUTPUT_LIMIT"),
    ],
)
def test_bad_or_unacknowledged_output_is_never_accepted(tmp_path, mode, code):
    output = tmp_path / "result.json"
    client = V2Transcriber(
        profile(
            tmp_path,
            mode,
            timeout_seconds=0.4 if mode == "timeout" else 5,
            max_result_bytes=1024 if mode == "output_limit" else 65536,
        )
    )
    try:
        with pytest.raises(ServiceError) as error:
            client.transcribe(tmp_path / "a.wav", output, 1000)
        assert error.value.info.code == code
        assert not error.value.info.retryable
        assert client.process is None
        if mode == "lost_ack":
            assert json.loads(output.read_bytes()) == document()
            before = output.read_bytes()
            with pytest.raises(ServiceError, match="이미 존재"):
                client.transcribe(tmp_path / "a.wav", output, 1000)
            assert output.read_bytes() == before
    finally:
        client.close()


def test_file_error_keeps_session_usable_but_fatal_error_closes_it(tmp_path):
    client = V2Transcriber(profile(tmp_path, "error_first"))
    try:
        with pytest.raises(ServiceError) as error:
            client.transcribe(tmp_path / "a.wav", tmp_path / "bad.json", 1000)
        assert error.value.info.code == "TRANSCRIPTION_FAILED"
        assert "FAKE_PRIVATE" not in error.value.info.message
        pid = client.process.pid
        assert client.transcribe(tmp_path / "b.wav", tmp_path / "ok.json", 1000).segments
        assert client.process.pid == pid
    finally:
        client.close()
    client = V2Transcriber(profile(tmp_path, "fatal_first"))
    with pytest.raises(ServiceError):
        client.transcribe(tmp_path / "a.wav", tmp_path / "fatal.json", 1000)
    assert client.process is None


def test_projection_uses_reference_union_and_preserves_precise_data():
    payload = document()
    parsed = V2Document.model_validate(payload)
    projected = parsed.web_segments(1000)[0]
    assert projected["segment_id"] == "4"
    assert projected["local_text"] == "오늘 회의를"
    assert projected["confidence"]["value"] == pytest.approx(0.4)
    assert projected["review"] is None
    assert parsed.model_dump(mode="json") == payload
    # Historical missing VAD is not silence.
    del payload["vad_regions"]
    with pytest.raises(ValidationError):
        V2Document.model_validate(payload)


@pytest.mark.media
@pytest.mark.skipif(not FFMPEG or not FFPROBE, reason="media tools required")
def test_web_upload_save_reload_and_raw_data_endpoint(tmp_path):
    config = configuration(tmp_path)
    with TestClient(create_app(config), base_url="http://127.0.0.1") as api:
        select_v2(api)
        assert (
            api.patch(
                "/v1/admin/settings", json={"expected_revision": 2, "local_stt_provider": "v1"}
            ).status_code
            == 503
        )
        paths = [submit(api), submit(api)]
        with Worker(config) as worker:
            assert worker.run_once() and worker.run_once()
        calls = [line.split() for line in (tmp_path / "calls.txt").read_text().splitlines()]
        assert calls[0][0] == calls[1][0]
        assert [c[1] for c in calls] == ["1", "2"]
        for path in paths:
            assert api.get(path).json()["outcome"] == "success"
            assert api.get(path + "/transcript?format=txt").content == "오늘 회의를".encode()
            data = api.get(path + "/transcription-v2").json()
            assert data["transcription"] == document()
            assert str(tmp_path) not in json.dumps(data)
            collection = api.get(path + "/segments").json()
            assert collection["segments"][0]["review"] is None
            assert collection["v2_summary"] == {"vad_region_count": 1, "word_count": 2}
            quality = {m["key"]: m for m in collection["quality"]["file_metrics"]}
            assert quality["speech_ratio"]["value"] == 90.0
            assert quality["speech_ratio"]["judgment"] == "정상"
            assert quality["transcribed_ratio"]["value"] == 88.9
            assert quality["transcribed_ratio"]["judgment"] == "정상"
            store = Store(config.data_dir)
            checkpoints = store.checkpoints(path.rsplit("/", 1)[-1])
            raw = next(c for c in checkpoints if c.stage == "v2_output")
            expected_bytes = (
                json.dumps(document(), ensure_ascii=False, indent=2)
                .replace("\n", os.linesep)
                .encode()
            )
            assert (config.data_dir / raw.relative_path).read_bytes() == expected_bytes
            store.close()
    # Loading needs neither the old inference environment nor its model assets.
    with TestClient(
        create_app(replace(config, local_engine=None)), base_url="http://127.0.0.1"
    ) as api:
        assert api.get(paths[0] + "/transcription-v2").json()["transcription"] == document()
        assert api.get(paths[0] + "/transcript?format=txt").text == "오늘 회의를"


@pytest.mark.media
@pytest.mark.skipif(not FFMPEG or not FFPROBE, reason="media tools required")
def test_resume_uses_raw_checkpoint_without_retranscribing(tmp_path, monkeypatch):
    import stt_service.adapters.engines.local as local

    config = configuration(tmp_path)
    original = local.project_v2
    monkeypatch.setattr(
        local, "project_v2", lambda *_: (_ for _ in ()).throw(ValueError("conversion failure"))
    )
    with TestClient(create_app(config), base_url="http://127.0.0.1") as api:
        select_v2(api)
        path = submit(api)
        with Worker(config) as worker:
            assert worker.run_once()
        assert api.get(path).json()["outcome"] == "failure"
        before = (tmp_path / "calls.txt").read_bytes()
        monkeypatch.setattr(local, "project_v2", original)
        plan = api.get(path + "/resume-plan").json()
        assert plan["available"] and any(u["stage"] == "v2_output" for u in plan["reused_units"])
        resumed = api.post(
            path + "/resume",
            headers={"Idempotency-Key": "synthetic-v2-resume-1"},
            json={"expected_plan_revision": plan["plan_revision"]},
        )
        assert resumed.status_code == 202, resumed.text
        with Worker(config) as worker:
            assert worker.run_once()
            assert worker.processor.pipeline.local.v2.process is None
        child = resumed.headers["location"]
        assert api.get(child).json()["outcome"] == "success"
        assert api.get(child + "/transcription-v2").json()["transcription"] == document()
        assert (tmp_path / "calls.txt").read_bytes() == before


@pytest.mark.media
@pytest.mark.skipif(not FFMPEG or not FFPROBE, reason="media tools required")
@pytest.mark.parametrize("failure", [False, True])
def test_existing_llm_stage_preserves_v2_data_and_text(tmp_path, failure):
    from test_llm import envelope

    config = replace(configuration(tmp_path), local_llm=OllamaRiskConfig(model="TEST DOUBLE"))
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={} if failure else envelope(request))

    pipeline = ConfiguredPipeline(
        config,
        risk_providers={
            "ollama": OllamaRiskAssessor(config.local_llm, transport=httpx.MockTransport(respond)),
        },
    )
    with TestClient(create_app(config), base_url="http://127.0.0.1") as api:
        select_v2(api, "ollama")
        path = submit(api)
        with Worker(config, pipeline=pipeline) as worker:
            worker.run_once()
        assert api.get(path).json()["outcome"] == ("partial_success" if failure else "success")
        assert api.get(path + "/transcript?format=txt").text == "오늘 회의를"
        assert api.get(path + "/transcription-v2").json()["transcription"] == document()
        segments = api.get(path + "/segments").json()
        if failure:
            assert segments["warnings"][0]["stage"] == "llm_risk"
        else:
            assert segments["segments"][0]["llm_assessment"]["spans"]
        assert len(requests) == 1
        assert "vad_regions" not in requests[0].content.decode()
        assert "token_indices" not in requests[0].content.decode()


@pytest.mark.media
@pytest.mark.skipif(not FFMPEG or not FFPROBE, reason="media tools required")
def test_queued_v2_job_rejects_changed_profile_before_inference(tmp_path):
    config = configuration(tmp_path)
    with TestClient(create_app(config), base_url="http://127.0.0.1") as api:
        select_v2(api)
        path = submit(api)
        changed = replace(
            config, local_engine=config.local_engine.model_copy(update={"code_revision": "c" * 40})
        )
        with Worker(changed) as worker:
            worker.run_once()
        assert api.get(path).json()["error"]["code"] == "ENGINE_CONFIGURATION_CHANGED"
        assert not (tmp_path / "calls.txt").exists()


@pytest.mark.media
@pytest.mark.skipif(not FFMPEG or not FFPROBE, reason="media tools required")
@pytest.mark.parametrize("mode", ["silence", "vad_only"])
def test_web_empty_transcription_retains_vad_distinction(tmp_path, mode):
    config = configuration(tmp_path, mode=mode)
    with TestClient(create_app(config), base_url="http://127.0.0.1") as api:
        select_v2(api)
        path = submit(api)
        with Worker(config) as worker:
            worker.run_once()
        assert api.get(path).json()["outcome"] == "success"
        assert api.get(path + "/transcript?format=txt").text == ""
        data = api.get(path + "/transcription-v2").json()["transcription"]
        assert not data["segments"]
        assert bool(data["vad_regions"]) == (mode == "vad_only")
        quality = {
            m["key"]: m for m in api.get(path + "/segments").json()["quality"]["file_metrics"]
        }
        if mode == "silence":
            assert quality["speech_ratio"]["judgment"] == "발화 없음"
            assert quality["transcribed_ratio"]["status"] == "unavailable"
        else:
            assert quality["transcribed_ratio"]["value"] == 0
            assert quality["transcribed_ratio"]["judgment"] == "실패"


def test_persisted_v2_projection_cannot_be_changed(tmp_path):
    from uuid import uuid4

    from stt_service.domain.results import Cost, LocalProvenance, Metrics, Segment

    p = profile(tmp_path)
    doc = V2Document.model_validate(document())
    result = PipelineResult(
        job_id=uuid4(),
        settings_revision=1,
        duration_ms=1000,
        pipeline_mode="local",
        schema_version="web-result-0.5",
        producer="v2-local-pipeline-v1",
        outcome="success",
        segments=[Segment.model_validate(s) for s in doc.web_segments(1000)],
        windows=[],
        metrics=Metrics(retranscription_ratio=0, successful_retranscription_ratio=0),
        cost=Cost(kind="unavailable", estimated_billable_seconds=0),
        transcription_v2=doc,
        local_engine=LocalProvenance(
            request_id=uuid4(),
            model_version=p.model_version,
            config_version="web-projection-1",
            engine_revision=p.fingerprint,
            source_duration_ms=1000,
            normalized_duration_ms=1000,
            package_version=p.package_version,
            code_revision=p.code_revision,
            assets_revision=p.assets_revision,
        ),
    )
    value = result.model_dump(mode="json")
    value["segments"][0]["confidence"]["value"] = 2.0
    with pytest.raises(ValidationError):
        PipelineResult.model_validate(value)


def test_profiles_are_discriminated_and_pin_engine_assets(tmp_path, monkeypatch):
    p = profile(tmp_path)
    path = tmp_path / "profile.json"
    path.write_text(p.model_dump_json(), encoding="utf-8")
    monkeypatch.setenv("STT_LOCAL_ENGINE_CONFIG", str(path))
    assert isinstance(RuntimeConfig.from_env().local_engine, V2EngineConfig)
    assert load_engine_config(path.read_bytes()).fingerprint == p.fingerprint
    assert p.model_copy(update={"assets_revision": "c" * 64}).fingerprint != p.fingerprint
    with pytest.raises(ValidationError):
        V2EngineConfig.model_validate(p.model_dump() | {"language": "en"})


@pytest.mark.skipif(os.name != "nt", reason="Windows launcher")
def test_launcher_accepts_v2_profile_without_team_bridge_or_silero(tmp_path):
    from test_windows_launcher import FAKE_GPU, configure_mock, make_root

    from stt_service.windows_config import V2_GPU_PROBE, configure, load_config, load_profile

    root = make_root(tmp_path)
    configure_mock(root, 8127)
    assets = tmp_path / "assets"
    vad = assets / "pyannote-segmentation-3.0/model.pt"
    vad.parent.mkdir(parents=True)
    vad.write_bytes(b"not real weights; never loaded")
    whisper = assets / "whisper-large-v3-turbo"
    whisper.mkdir()
    (whisper / "config.json").write_text('{"model_type":"whisper"}')
    (whisper / "preprocessor_config.json").write_text("{}")
    (whisper / "model.safetensors").write_bytes(b"not real weights; never loaded")
    p = profile(tmp_path).model_copy(update={"environment": {"STTP_ASSET_ROOT": str(assets)}})
    source = tmp_path / "prepared.json"
    source.write_text(p.model_dump_json(), encoding="utf-8")
    configure(
        root, mode="local", no_input=True, engine_profile=str(source), probe=lambda _: FAKE_GPU
    )
    assert load_profile(load_config(root)) == p
    configure(root, mode="local", no_input=True, probe=lambda _: FAKE_GPU)
    assert load_profile(load_config(root)) == p
    assert "silero" not in V2_GPU_PROBE
    compile(V2_GPU_PROBE, "probe", "exec")


@pytest.mark.parametrize("mutation", ["duplicate_id", "bad_nll", "overlap", "bool_index", "extra"])
def test_output_contract_rejects_inconsistent_data(mutation):
    value = copy.deepcopy(document())
    s = value["segments"][0]
    if mutation == "duplicate_id":
        value["segments"].append(copy.deepcopy(s))
    elif mutation == "bad_nll":
        s["words"][0]["nll"] = 1.0
    elif mutation == "overlap":
        s["words"][1]["start_sec"] = 0.3
    elif mutation == "bool_index":
        s["words"][0]["token_indices"] = [False, 1]
    else:
        value["status"] = "success"
    with pytest.raises(ValidationError):
        V2Document.model_validate(value)


@pytest.mark.skipif(os.name != "nt", reason="Windows process group")
def test_timeout_kills_worker_descendants(tmp_path):
    import pywintypes
    import win32api
    import win32con
    import win32event

    client = V2Transcriber(profile(tmp_path, "child_sleep", timeout_seconds=1))
    with pytest.raises(ServiceError) as error:
        client.transcribe(tmp_path / "a.wav", tmp_path / "result.json", 1000)
    assert error.value.info.code == "ENGINE_TIMEOUT"
    pid = int((tmp_path / "calls.child").read_text())
    try:
        handle = win32api.OpenProcess(win32con.SYNCHRONIZE, False, pid)
    except pywintypes.error as exc:
        assert exc.args[0] == 87
        return
    try:
        assert win32event.WaitForSingleObject(handle, 3000) == win32event.WAIT_OBJECT_0
    finally:
        handle.Close()


def test_fifteen_seconds_cost_one_unit_at_every_sample_offset():
    from math import ceil, floor

    from stt_service.domain.clova import clova_target_range, estimated_clova_units
    from stt_service.domain.models import CURRENT_CLOVA_SELECTION, DURATION_CLOVA_SELECTION

    for frame in range(8016, 8048):
        a, b, c = (frame + 240000 * i for i in range(3))

        def bounds(first, last, policy=CURRENT_CLOVA_SELECTION):
            return clova_target_range(
                floor(first / 16), ceil(last / 16), first / 16000, last / 16000, policy=policy
            )

        start, end = bounds(a, b)
        assert end - start == 15000 and estimated_clova_units(end - start) == 1
        assert bounds(b, c)[0] == end
        if a == 8024:
            assert (start, end) == (502, 15502)
            assert bounds(a, b, DURATION_CLOVA_SELECTION) == (501, 15502)


def test_clova_target_range_trims_v2_15s_outward_rounding_only():
    from stt_service.domain.clova import clova_target_range

    # Exact 15.0s with sub-ms offset outward-rounded to 15,001ms trims back to 15,000ms.
    assert clova_target_range(33, 15034, 0.0334375, 15.0334375) == (33, 15033)
    assert clova_target_range(33, 15034, 0.0336, 15.0336) == (34, 15034)
    # Float64 drift on 30.0334375 - 15.0334375 (= 15.000000000000002) still fits one 15s unit.
    assert clova_target_range(15033, 30034, 15.0334375, 30.0334375) == (15033, 30033)
    # Segments that are genuinely longer than 15.0s or lack raw v2 bounds stay ineligible.
    assert clova_target_range(33, 15034, 0.0334375, 15.035) is None
    assert clova_target_range(33, 15034) is None
    assert clova_target_range(33, 15035, 0.0334375, 15.0334375) is None
    assert clova_target_range(30033, 38894, 30.0334375, 38.8934375) == (30033, 38894)


def test_v2_exact_15s_segments_are_eligible_for_clova_selection_and_validation():
    from uuid import uuid4

    from stt_service.adapters.engines.clova_web import ClovaStage
    from stt_service.domain.clova import ClovaAttempt, ClovaRun, ClovaWindow
    from stt_service.domain.clova_plan import ClovaPlan, choose_targets
    from stt_service.domain.llm import RiskAssessment, RiskRun, RiskSpan
    from stt_service.domain.results import (
        V2_RESULT_VERSION,
        Cost,
        LocalProvenance,
        Metrics,
        PipelineResult,
        Segment,
    )

    v2 = V2Document.model_validate(
        {
            "vad_regions": [{"start_sec": 0.0334375, "end_sec": 38.8934375}],
            "segments": [
                {
                    "segment_id": 1,
                    "tokens": [{"token_id": 1, "nll": 0.12}],
                    "words": [
                        {
                            "start_sec": 0.0334375,
                            "end_sec": 15.0334375,
                            "text": "위험한구간",
                            "token_indices": [0],
                            "nll": 0.12,
                        }
                    ],
                },
                {
                    "segment_id": 2,
                    "tokens": [{"token_id": 2, "nll": 0.11}],
                    "words": [
                        {
                            "start_sec": 15.0334375,
                            "end_sec": 30.0334375,
                            "text": "두번째구간",
                            "token_indices": [0],
                            "nll": 0.11,
                        }
                    ],
                },
                {
                    "segment_id": 3,
                    "tokens": [{"token_id": 3, "nll": 0.02}],
                    "words": [
                        {
                            "start_sec": 30.0334375,
                            "end_sec": 38.8934375,
                            "text": "정상구간",
                            "token_indices": [0],
                            "nll": 0.02,
                        }
                    ],
                },
            ],
        }
    )
    duration_ms = 38_911
    segments = [Segment.model_validate(s) for s in v2.web_segments(duration_ms)]
    assert (segments[0].end_ms - segments[0].start_ms) == 15_001
    assert (segments[1].end_ms - segments[1].start_ms) == 15_001
    segments[0] = segments[0].model_copy(
        update={
            "llm_assessment": RiskAssessment(
                segment_id="1",
                spans=[RiskSpan(start_char=0, end_char=3, risk_score=0.9, reasons=["asr_error"])],
            )
        }
    )
    segments[1] = segments[1].model_copy(
        update={"llm_assessment": RiskAssessment(segment_id="2", spans=[])}
    )
    segments[2] = segments[2].model_copy(
        update={"llm_assessment": RiskAssessment(segment_id="3", spans=[])}
    )
    baseline = PipelineResult(
        schema_version=V2_RESULT_VERSION,
        job_id=uuid4(),
        pipeline_mode="local",
        outcome="success",
        producer="v2-local-pipeline-v1",
        settings_revision=1,
        duration_ms=duration_ms,
        text="\n".join(s.text for s in segments),
        segments=segments,
        windows=[],
        metrics=Metrics(retranscription_ratio=0, successful_retranscription_ratio=0),
        cost=Cost(
            kind="unavailable", estimated_billable_seconds=0, actual_external_request_count=0
        ),
        local_engine=LocalProvenance(
            request_id=uuid4(),
            model_version="whisper-v2-test",
            config_version="v2-test",
            engine_revision="a" * 64,
            source_duration_ms=duration_ms,
            normalized_duration_ms=duration_ms,
            package_version="0.1.0",
            code_revision="b" * 40,
            assets_revision="c" * 64,
        ),
        transcription_v2=v2,
        llm=RiskRun(
            provider="ollama",
            model="test-llm",
            profile_revision="d" * 64,
            prompt_version="risk-spans-v1",
            request_count=1,
        ),
    )

    targets = choose_targets(baseline, 1)
    assert len(targets) == 1
    assert (targets[0].segment_id, targets[0].start_ms, targets[0].end_ms) == ("1", 33, 15033)
    conn_id = uuid4()
    ClovaPlan(baseline=baseline, connection_version=conn_id, allowed_units=1, targets=targets)

    run = ClovaRun(
        connection_version=conn_id,
        allowed_units=1,
        windows=[
            ClovaWindow(
                target=targets[0],
                state="replaced",
                attempt=ClovaAttempt(target=targets[0], audio_sha256="e" * 64),
                http_status=200,
                retranscribed_text="교정된구간",
            )
        ],
    )
    merged = ClovaStage._merge(baseline, run)
    assert merged.segments[0].text == "교정된구간"
    assert (merged.segments[0].start_ms, merged.segments[0].end_ms) == (33, 15034)
    assert (merged.clova.windows[0].target.start_ms, merged.clova.windows[0].target.end_ms) == (
        33,
        15033,
    )

    # Tampered target range (off by 1ms from deterministic clova_target_range) is still rejected.
    bad = merged.model_dump(mode="json")
    bad["clova"]["windows"][0]["target"]["end_ms"] = 15032
    bad["clova"]["windows"][0]["attempt"]["target"]["end_ms"] = 15032
    with pytest.raises(ValidationError):
        PipelineResult.model_validate(bad)
