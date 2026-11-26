import hashlib
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import wave_bytes
from fastapi.testclient import TestClient
from test_local_v1 import profile as v1_profile
from test_media_integration import FFMPEG, FFPROBE

from stt_service.adapters.db.store import Store
from stt_service.adapters.engines.resident import ResidentTranscriber
from stt_service.config import RuntimeConfig
from stt_service.domain.local_engine import ResidentEngineConfig, load_engine_profile
from stt_service.domain.models import ServiceError
from stt_service.domain.results import PipelineResult, ResidentProvenance
from stt_service.main import create_app
from stt_service.worker import Worker


def profile(tmp_path, mode="success", **kwargs):
    return ResidentEngineConfig(
        command=(
            sys.executable,
            "-X",
            "utf8",
            str(Path(__file__).with_name("resident_fixture.py")),
            mode,
            str(tmp_path / "requests.jsonl"),
        ),
        working_directory=tmp_path,
        max_duration_ms=60000,
        timeout_seconds=kwargs.pop("timeout_seconds", 5),
        **kwargs,
    )


def requests(tmp_path):
    return [json.loads(line) for line in (tmp_path / "requests.jsonl").read_text().splitlines()]


@pytest.fixture
def audio(tmp_path):
    path = tmp_path / "공백 합성 음성.wav"
    path.write_bytes(wave_bytes(1))
    return path


def test_profile_loader_preserves_old_fingerprint_and_distinguishes_new(tmp_path, monkeypatch):
    old = v1_profile(tmp_path)
    old_keys = {
        "command",
        "working_directory",
        "environment",
        "timeout_seconds",
        "max_stdout_bytes",
        "max_duration_ms",
        "normalization_timeout_seconds",
        "language",
    }
    assert set(old.model_dump()) == old_keys
    before = hashlib.sha256(
        json.dumps(old.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    assert load_engine_profile(old.model_dump_json().encode()).fingerprint == before
    resident = profile(tmp_path)
    target = tmp_path / "engine.json"
    target.write_text(resident.model_dump_json())
    monkeypatch.setenv("STT_LOCAL_ENGINE_CONFIG", str(target))
    assert isinstance(RuntimeConfig.from_env().local_engine, ResidentEngineConfig)
    assert load_engine_profile(target.read_bytes()).fingerprint == resident.fingerprint


@pytest.mark.parametrize("mode", ["success", "stderr_flood", "empty"])
def test_resident_reuses_process_and_closes_with_eof(tmp_path, audio, mode, caplog):
    adapter = ResidentTranscriber(profile(tmp_path, mode))
    try:
        first = adapter.transcribe(audio, tmp_path / "첫 결과.json")
        second = adapter.transcribe(audio, tmp_path / "두번째.json")
        assert first == second
        assert bool(first.segments) == (mode != "empty")
        rows = requests(tmp_path)
        assert len(rows) == 2 and rows[0]["pid"] == rows[1]["pid"]
    finally:
        adapter.close()
    assert (tmp_path / "requests.closed").exists()
    assert "FAKE_PRIVATE" not in caplog.text


@pytest.mark.parametrize(
    "mode,code,same_process",
    [("failure_once", "STT_OOM", True), ("fatal_once", "WORKER_FATAL", False)],
)
def test_file_failure_and_fatal_restart_are_not_retried(tmp_path, audio, mode, code, same_process):
    adapter = ResidentTranscriber(profile(tmp_path, mode))
    try:
        with pytest.raises(ServiceError) as caught:
            adapter.transcribe(audio, tmp_path / "failed.json")
        assert caught.value.info.code == code
        assert not caught.value.info.retryable
        assert "PRIVATE" not in str(caught.value)
        assert adapter.transcribe(audio, tmp_path / "next.json").segments
        rows = requests(tmp_path)
        assert len(rows) == 2
        assert (rows[0]["pid"] == rows[1]["pid"]) is same_process
    finally:
        adapter.close()


@pytest.mark.parametrize(
    "mode,code",
    [
        ("lost_ack", "ENGINE_RESULT_UNCONFIRMED"),
        ("timeout", "ENGINE_RESULT_UNCONFIRMED"),
        ("bad_ack", "ENGINE_CONTRACT_INVALID"),
        ("duplicate_ack", "ENGINE_CONTRACT_INVALID"),
        ("startup_noise", "ENGINE_CONTRACT_INVALID"),
        ("response_limit", "ENGINE_CONTRACT_INVALID"),
        ("invalid_result", "ENGINE_CONTRACT_INVALID"),
        ("failure_with_file", "ENGINE_REQUEST_FAILED"),
        ("split", "STT_FAILED"),
    ],
)
def test_failure_bounds_preserve_output_and_sanitize_diagnostics(tmp_path, audio, mode, code):
    adapter = ResidentTranscriber(
        profile(tmp_path, mode, timeout_seconds=0.5 if mode == "timeout" else 5)
    )
    output = tmp_path / "retained.json"
    try:
        started = time.monotonic()
        with pytest.raises(ServiceError) as caught:
            adapter.transcribe(audio, output)
        assert caught.value.info.code == code
        assert "PRIVATE" not in str(caught.value)
        assert time.monotonic() - started < 10
        if mode not in {"timeout", "startup_noise"}:
            assert output.exists()
        if mode == "lost_ack":
            assert len(requests(tmp_path)) == 1
            before = output.read_bytes()
            with pytest.raises(ServiceError) as collision:
                adapter.transcribe(audio, output)
            assert collision.value.info.code == "OUTPUT_EXISTS"
            assert before == output.read_bytes() and len(requests(tmp_path)) == 1
    finally:
        adapter.close()


def test_nonzero_exit_after_ack_keeps_success_and_starts_next_process(tmp_path, audio):
    adapter = ResidentTranscriber(profile(tmp_path, "exit_after_success"))
    try:
        assert adapter.transcribe(audio, tmp_path / "one.json").segments
        # Observe exit rather than racing a still-live but terminating worker.
        adapter._process.wait(timeout=5)
        assert adapter.transcribe(audio, tmp_path / "two.json").segments
        rows = requests(tmp_path)
        assert len(rows) == 2 and rows[0]["pid"] != rows[1]["pid"]
    finally:
        adapter.close()


def test_concurrent_callers_are_serialized_without_crossing_responses(tmp_path, audio):
    adapter = ResidentTranscriber(profile(tmp_path))
    try:
        with ThreadPoolExecutor(2) as pool:
            values = list(
                pool.map(lambda n: adapter.transcribe(audio, tmp_path / f"{n}.json"), range(6))
            )
        assert all(value == values[0] for value in values)
        assert len({row["pid"] for row in requests(tmp_path)}) == 1
        assert len(requests(tmp_path)) == 6
    finally:
        adapter.close()


@pytest.mark.media
@pytest.mark.skipif(not FFMPEG or not FFPROBE, reason="FFmpeg tools required")
@pytest.mark.parametrize("vertex", [False, True])
def test_resident_web_worker_persists_raw_contract_and_survives_restart(tmp_path, vertex):
    import httpx
    from test_vertex import assessor, vertex_profile, vertex_with_positions

    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        local_engine=profile(tmp_path),
        ffmpeg=FFMPEG,
        ffprobe=FFPROBE,
        vertex_llm=vertex_profile() if vertex else None,
    )
    with TestClient(create_app(config), base_url="http://127.0.0.1") as client:
        settings = client.get("/v1/admin/settings").json()
        assert settings["supported_providers"]["local_stt"] == ["mock", "resident"]
        assert (
            client.patch(
                "/v1/admin/settings", json={"expected_revision": 1, "local_stt_provider": "v1"}
            ).status_code
            != 200
        )
        assert (
            client.patch(
                "/v1/admin/settings",
                json={
                    "expected_revision": 1,
                    "local_stt_provider": "resident",
                    "llm_provider": "vertex_gemini" if vertex else "none",
                },
            ).status_code
            == 200
        )
        locations = []
        for _ in range(2):
            response = client.post(
                "/v1/jobs",
                files={"file": ("test.m4a.wav", wave_bytes(1))},
                data={"duplicate_policy": "create"},
            )
            assert response.status_code == 202
            locations.append(response.headers["location"])
        with Worker(config) as worker:
            if vertex:
                worker.processor.pipeline.risk_providers["vertex_gemini"] = assessor(
                    config.vertex_llm,
                    lambda request: httpx.Response(
                        200, json=vertex_with_positions(request, [[(0, 1), (0, 99)]])
                    ),
                )
            assert worker.run_once() and worker.run_once()
            assert worker.processor.pipeline.local.resident._process.poll() is None
        assert (tmp_path / "requests.closed").exists()
        assert requests(tmp_path)[0]["pid"] == requests(tmp_path)[1]["pid"]
        for location in locations:
            assert client.get(location).json()["outcome"] == (
                "partial_success" if vertex else "success"
            )
            assert client.get(location + "/transcript").json()["text"] == "합성 문장 확인"
            collection = client.get(location + "/segments").json()
            segments = collection["segments"]
            if vertex:
                assert collection["llm"]["position_filter"]["segments"] == [
                    {"segment_id": "2", "reasons": [{"code": "offset_out_of_bounds", "count": 1}]}
                ]
                assert len(segments[0]["llm_assessment"]["spans"]) == 1
            assert segments[0]["segment_id"] == "2" and segments[0]["start_ms"] == 100
            assert segments[0]["confidence"]["value"] == pytest.approx(0.4)
            store = Store(config.data_dir)
            try:
                checkpoints = store.checkpoints(location.rsplit("/", 1)[-1])
            finally:
                store.close()
            baseline = next(row for row in checkpoints if row.stage == "local_baseline")
            persisted = PipelineResult.model_validate_json(
                (config.data_dir / baseline.relative_path).read_bytes()
            )
            assert isinstance(persisted.local_engine, ResidentProvenance)
            assert persisted.local_engine.transcript.segments[0].words[0].start_sec == 0.10001
            tampered = persisted.model_dump(mode="json")
            tampered["segments"][0]["original_text"] = "altered"
            with pytest.raises(ValueError):
                PipelineResult.model_validate(tampered)
        assert not list(config.data_dir.glob("jobs/*/normalized-*"))
        transcript = client.get(locations[0] + "/transcript").json()
    with TestClient(create_app(config), base_url="http://127.0.0.1") as client:
        assert client.get(locations[0] + "/transcript").json() == transcript


@pytest.mark.media
@pytest.mark.skipif(not FFMPEG or not FFPROBE, reason="FFmpeg tools required")
def test_m4a_llm_failure_resume_reuses_resident_baseline_without_retranscribing(tmp_path, audio):
    import httpx
    from test_llm import envelope
    from test_resume_api import resume

    from stt_service.adapters.engines.llm import OllamaRiskAssessor
    from stt_service.adapters.engines.local import ConfiguredPipeline
    from stt_service.domain.llm import OllamaRiskConfig

    compressed = tmp_path / "synthetic.m4a"
    subprocess.run(
        [FFMPEG, "-nostdin", "-v", "error", "-i", str(audio), "-c:a", "aac", str(compressed)],
        check=True,
        capture_output=True,
        timeout=10,
    )
    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        local_engine=profile(tmp_path),
        local_llm=OllamaRiskConfig(model="TEST DOUBLE"),
        ffmpeg=FFMPEG,
        ffprobe=FFPROBE,
    )
    assessor = OllamaRiskAssessor(
        config.local_llm, transport=httpx.MockTransport(lambda _: httpx.Response(503))
    )
    pipeline = ConfiguredPipeline(config, risk_providers={"ollama": assessor})
    with TestClient(create_app(config), base_url="http://127.0.0.1") as client:
        assert (
            client.patch(
                "/v1/admin/settings",
                json={
                    "expected_revision": 1,
                    "local_stt_provider": "resident",
                    "llm_provider": "ollama",
                },
            ).status_code
            == 200
        )
        parent = client.post(
            "/v1/jobs", files={"file": ("synthetic.m4a", compressed.read_bytes())}
        ).headers["location"]
        with Worker(config, pipeline=pipeline) as worker:
            worker.run_once()
        assert client.get(parent).json()["outcome"] == "partial_success"
        original = client.get(parent + "/transcript").json()["text"]
        assert original == "합성 문장 확인"
        plan = client.get(parent + "/resume-plan").json()
        assert plan["available"] and plan["from_stage"] == "llm_risk"
        child = resume(client, parent, plan)
        assert child.status_code == 202
        assessor.transport = httpx.MockTransport(
            lambda req: httpx.Response(200, json=envelope(req))
        )
        with Worker(config, pipeline=pipeline) as worker:
            worker.run_once()
        location = child.headers["location"]
        assert client.get(location).json()["outcome"] == "success"
        assert client.get(location + "/transcript").json()["text"] == original
        assert len(requests(tmp_path)) == 1
        # A different new execution profile cannot consume a job pinned before it changed.
        pending = client.post("/v1/jobs", files={"file": ("again.wav", wave_bytes(1))}).headers[
            "location"
        ]
        with Worker(replace(config, local_engine=profile(tmp_path, "empty"))) as worker:
            worker.run_once()
        assert client.get(pending).json()["error"]["code"] == "ENGINE_CONFIGURATION_CHANGED"
