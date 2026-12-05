import os
import subprocess
import sys
import wave
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from conftest import wave_bytes
from fastapi.testclient import TestClient
from test_media_integration import FFMPEG, FFPROBE
from test_worker_process import wait_for

from stt_service.adapters.db.store import Store
from stt_service.adapters.engines.v1 import V1Transcriber
from stt_service.config import RuntimeConfig
from stt_service.domain.local_engine import V1EngineConfig
from stt_service.domain.models import ServiceError
from stt_service.main import create_app
from stt_service.worker import Worker

ROOT = Path(__file__).resolve().parents[1]


def profile(tmp_path, mode="success", *args, **kwargs):
    return V1EngineConfig(
        command=(
            sys.executable,
            "-X",
            "utf8",
            str(ROOT / "tests/v1_fixture.py"),
            mode,
            *map(str, args),
        ),
        working_directory=tmp_path,
        max_duration_ms=60000,
        **kwargs,
    )


@pytest.fixture
def audio(tmp_path):
    target = tmp_path / "한글 공백 음성.wav"
    target.write_bytes(wave_bytes(1))
    return target


@pytest.mark.parametrize("mode", ["success", "many", "silence", "stderr_flood"])
def test_v1_exchange_preserves_contract_and_drains_stderr(tmp_path, audio, mode, caplog):
    request_id, producer, segments = V1Transcriber(profile(tmp_path, mode)).transcribe(
        audio, str(uuid4()), 1000
    )
    assert request_id and producer.model_version == "synthetic-v1"
    assert len(segments) == (6 if mode == "many" else 0 if mode == "silence" else 1)
    for segment in segments:
        assert segment.original_text == segment.local_text == segment.text
        assert segment.confidence.value == 1.8 and segment.confidence.higher_is_better is False
        assert segment.review.required
    assert "FAKE_PRIVATE_STDERR" not in caplog.text


@pytest.mark.parametrize(
    "mode,code",
    [
        ("wrong_id", "ENGINE_CONTRACT_INVALID"),
        ("duplicate", "ENGINE_CONTRACT_INVALID"),
        ("bool_ms", "ENGINE_CONTRACT_INVALID"),
        ("outside_time", "ENGINE_CONTRACT_INVALID"),
        ("nan", "ENGINE_CONTRACT_INVALID"),
        ("missing_producer", "ENGINE_CONTRACT_INVALID"),
        ("blank_producer", "ENGINE_CONTRACT_INVALID"),
        ("invalid_retryable", "ENGINE_CONTRACT_INVALID"),
        ("log_stdout", "ENGINE_CONTRACT_INVALID"),
        ("second_json", "ENGINE_CONTRACT_INVALID"),
        ("nonzero", "ENGINE_PROCESS_FAILED"),
        ("timeout", "ENGINE_TIMEOUT"),
        ("output_limit", "ENGINE_OUTPUT_LIMIT"),
        ("structured_error", "MODEL_UNAVAILABLE"),
    ],
)
def test_v1_failure_contract_and_limits(tmp_path, audio, mode, code):
    timeout = 0.5 if mode == "timeout" else 5
    with pytest.raises(ServiceError) as captured:
        V1Transcriber(
            profile(tmp_path, mode, timeout_seconds=timeout, max_stdout_bytes=1024)
        ).transcribe(audio, str(uuid4()), 1000)
    assert captured.value.info.code == code
    assert "FAKE_PRIVATE" not in captured.value.info.message
    if mode == "structured_error":
        assert captured.value.info.retryable is True


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object verification")
@pytest.mark.parametrize("mode", ["child_sleep", "parent_exit"])
def test_windows_timeout_closes_child_even_if_parent_exits(tmp_path, audio, mode):
    import pywintypes
    import win32api
    import win32con
    import win32event

    marker = tmp_path / "child.pid"
    with pytest.raises(ServiceError) as captured:
        V1Transcriber(profile(tmp_path, mode, marker, timeout_seconds=1)).transcribe(
            audio, str(uuid4()), 1000
        )
    assert captured.value.info.code == "ENGINE_TIMEOUT"
    child_id = int(marker.read_text(encoding="utf-8"))
    try:
        handle = win32api.OpenProcess(win32con.SYNCHRONIZE, False, child_id)
    except pywintypes.error as error:
        assert error.args[0] == 87  # process ID no longer exists
        return
    try:
        assert win32event.WaitForSingleObject(handle, 3000) == win32event.WAIT_OBJECT_0
    finally:
        handle.Close()


@pytest.mark.media
@pytest.mark.skipif(not FFPROBE or not FFMPEG, reason="ffprobe/FFmpeg required")
def test_local_worker_persists_original_and_profile_snapshot(tmp_path):
    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        ffprobe=FFPROBE,
        ffmpeg=FFMPEG,
        local_engine=profile(tmp_path, "many"),
    )
    app = create_app(config)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        settings = client.get("/v1/admin/settings").json()
        assert settings["supported_providers"]["local_stt"] == ["mock", "v1"]
        mock = client.post("/v1/jobs", files={"file": ("mock.wav", wave_bytes(1))}).headers[
            "location"
        ]
        changed = client.patch(
            "/v1/admin/settings", json={"expected_revision": 1, "local_stt_provider": "v1"}
        )
        assert changed.status_code == 200 and changed.json()["pipeline_mode"] == "local"
        response = client.post("/v1/jobs", files={"file": ("실제 아님.wav", wave_bytes(1))})
        assert response.status_code == 202 and response.json()["pipeline_mode"] == "local"
        local = response.headers["location"]
        changed_profile = replace(config, local_engine=profile(tmp_path, "success"))
        with Worker(config) as worker:
            assert worker.run_once()  # previously queued Mock remains Mock
            assert worker.run_once()
        assert client.get(mock).json()["pipeline_mode"] == "mock"
        assert client.get(local).json()["outcome"] == "success"
        store = Store(config.data_dir)
        rows = store.checkpoints(local.rsplit("/", 1)[-1])
        store.close()
        assert {row.stage for row in rows} == {
            "normalized_audio",
            "local_baseline",
            "final_candidate",
        }
        normalized = config.data_dir / next(
            row.relative_path for row in rows if row.stage == "normalized_audio"
        )
        with wave.open(str(normalized), "rb") as audio:
            assert (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) == (
                1,
                2,
                16000,
            )
        timings = client.get(local).json()["timings"]["stages"]
        assert {t["stage"] for t in timings} == {
            "input_check",
            "audio_normalization",
            "local_transcription",
            "result_validation",
            "result_save",
        }
        assert all(t["elapsed_ms"] >= 0 and t["status"] == "completed" for t in timings)
        assert len(client.get(local + "/segments").json()["segments"]) == 6
        from urllib.parse import quote

        transcript = client.get(local + "/transcript").json()
        txt = client.get(local + "/transcript?format=txt")
        disposition = txt.headers["content-disposition"]
        assert (
            txt.content == transcript["text"].encode("utf-8")
            and "filename*=UTF-8''" in disposition
            and quote("실제 아님.txt", safe="") in disposition
        )
        assert not list(config.data_dir.glob("jobs/*/normalized-*"))
        assert str(tmp_path) not in client.get(local).text + client.get(local + "/segments").text
        pending = client.post(
            "/v1/jobs",
            files={"file": ("pending.wav", wave_bytes(1))},
            data={"duplicate_policy": "create"},
        ).headers["location"]
        with Worker(changed_profile) as worker:
            worker.run_once()
        assert client.get(pending).json()["error"]["code"] == "ENGINE_CONFIGURATION_CHANGED"
    with TestClient(create_app(config), base_url="http://127.0.0.1") as restarted:
        assert restarted.get(local + "/transcript").json() == transcript
        assert restarted.get(local + "/transcript?format=txt").content == txt.content


def test_local_mode_not_available_without_operator_config(client, app):
    response = client.patch(
        "/v1/admin/settings", json={"expected_revision": 1, "local_stt_provider": "v1"}
    )
    assert response.status_code == 503
    assert client.get("/v1/admin/settings").json()["revision"] == 1


def test_operator_profile_from_file_is_not_public(tmp_path, monkeypatch):
    path = tmp_path / "private-profile.json"
    path.write_text(profile(tmp_path).model_dump_json(), encoding="utf-8")
    monkeypatch.setenv("STT_LOCAL_ENGINE_CONFIG", str(path))
    config = RuntimeConfig.from_env()
    assert config.local_engine.fingerprint == profile(tmp_path).fingerprint
    with TestClient(
        create_app(replace(config, data_dir=tmp_path / "data")), base_url="http://127.0.0.1"
    ) as client:
        settings = client.get("/v1/admin/settings")
        assert settings.json()["local_engine_configured"] is True
        assert str(tmp_path) not in settings.text and "command" not in settings.text


@pytest.mark.media
@pytest.mark.skipif(not FFPROBE or not FFMPEG, reason="ffprobe/FFmpeg required")
@pytest.mark.parametrize("extension", ["wav", "flac", "mp3", "aac", "m4a"])
def test_local_pipeline_normalizes_formats_on_disk(tmp_path, extension):
    source = tmp_path / "source.wav"
    source.write_bytes(wave_bytes(1))
    encoded = tmp_path / f"encoded.{extension}"
    subprocess.run(
        [FFMPEG, "-v", "error", "-y", "-i", str(source), "-ar", "44100", "-ac", "2", str(encoded)],
        check=True,
        capture_output=True,
        timeout=15,
    )
    config = RuntimeConfig(
        data_dir=tmp_path / "data", ffprobe=FFPROBE, ffmpeg=FFMPEG, local_engine=profile(tmp_path)
    )
    with TestClient(create_app(config), base_url="http://127.0.0.1") as client:
        assert (
            client.patch(
                "/v1/admin/settings", json={"expected_revision": 1, "local_stt_provider": "v1"}
            ).status_code
            == 200
        )
        accepted = client.post("/v1/jobs", files={"file": (encoded.name, encoded.read_bytes())})
        assert accepted.status_code == 202
        location = accepted.headers["location"]
        with Worker(config) as worker:
            worker.run_once()
        job = client.get(location).json()
        assert job["outcome"] == "success", job
        assert job["pipeline_mode"] == "local" and job["cost"]["kind"] == "unavailable"
        assert job["metrics"]["attempted_window_count"] == 0
        segments = client.get(location + "/segments").json()["segments"]
        assert len(segments) == 1 and segments[0]["end_ms"] == job["duration_ms"]
        assert not list(config.data_dir.glob("jobs/*/normalized-*"))


@pytest.mark.skipif(
    not os.environ.get("STT_TEST_TEAM_V1"), reason="opt-in: current team bridge read access"
)
def test_current_team_bridge_protocol_without_model(tmp_path, audio):
    bridge = Path(os.environ["STT_TEST_TEAM_V1"]).resolve()
    config = profile(tmp_path).model_copy(
        update={
            "command": (
                sys.executable,
                "-X",
                "utf8",
                str(ROOT / "tests/team_v1_fixture.py"),
                str(bridge),
            )
        }
    )
    _request, producer, segments = V1Transcriber(config).transcribe(audio, str(uuid4()), 1000)
    assert producer.model_version == "synthetic-team-contract-check"
    assert segments[0].original_text == "팀 v1 대역 원문"
    assert segments[0].confidence.kind == "whisper_mean_token_nll"
    assert segments[0].confidence.higher_is_better is False


@pytest.mark.media
@pytest.mark.skipif(not FFPROBE or not FFMPEG, reason="ffprobe/FFmpeg required")
@pytest.mark.parametrize(
    "mode,ffmpeg,maximum,code",
    [
        ("wrong_id", None, 60000, "ENGINE_CONTRACT_INVALID"),
        ("success", "missing-ffmpeg-p6.exe", 60000, "MEDIA_TOOL_UNAVAILABLE"),
        ("success", None, 500, "DURATION_LIMIT_EXCEEDED"),
    ],
)
def test_local_worker_failure_preserves_input_and_cleans_scratch(
    tmp_path, mode, ffmpeg, maximum, code
):
    local = profile(tmp_path, mode).model_copy(update={"max_duration_ms": maximum})
    config = RuntimeConfig(
        data_dir=tmp_path / "data", ffprobe=FFPROBE, ffmpeg=ffmpeg or FFMPEG, local_engine=local
    )
    with TestClient(create_app(config), base_url="http://127.0.0.1") as client:
        assert (
            client.patch(
                "/v1/admin/settings", json={"expected_revision": 1, "local_stt_provider": "v1"}
            ).status_code
            == 200
        )
        path = client.post("/v1/jobs", files={"file": ("fixture.wav", wave_bytes(1))}).headers[
            "location"
        ]
        with Worker(config) as worker:
            worker.run_once()
        job = client.get(path).json()
        assert job["outcome"] == "failure" and job["error"]["code"] == code
        folder = config.data_dir / "jobs" / job["job_id"]
        assert (folder / "input.wav").is_file()
        assert not list(folder.glob("normalized-*")) and not (folder / "result.json").exists()
        assert client.get(path + "/transcript").status_code == 409


@pytest.mark.media
@pytest.mark.skipif(
    os.name != "nt" or not FFMPEG or not FFPROBE, reason="Windows and media tools required"
)
def test_worker_crash_closes_engine_child_job(tmp_path):
    import pywintypes
    import win32api
    import win32con
    import win32event

    marker = tmp_path / "engine-child.pid"
    engine = profile(tmp_path, "child_sleep", marker, timeout_seconds=30)
    profile_path = tmp_path / "operator.json"
    profile_path.write_text(engine.model_dump_json(), encoding="utf-8")
    config = RuntimeConfig(
        data_dir=tmp_path / "data", ffprobe=FFPROBE, ffmpeg=FFMPEG, local_engine=engine
    )
    environment = os.environ.copy()
    environment.update(
        STT_DATA_DIR=str(config.data_dir),
        STT_FFPROBE=FFPROBE,
        STT_FFMPEG=FFMPEG,
        STT_LOCAL_ENGINE_CONFIG=str(profile_path),
    )
    with TestClient(create_app(config), base_url="http://127.0.0.1") as client:
        client.patch(
            "/v1/admin/settings", json={"expected_revision": 1, "local_stt_provider": "v1"}
        )
        path = client.post("/v1/jobs", files={"file": ("fixture.wav", wave_bytes(1))}).headers[
            "location"
        ]
        process = subprocess.Popen(
            [sys.executable, "-m", "stt_service.worker", "--once"],
            cwd=ROOT,
            env=environment,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        try:
            wait_for(marker.exists)
            child_id = int(marker.read_text(encoding="utf-8"))
            process.terminate()
            process.wait(timeout=10)
            try:
                handle = win32api.OpenProcess(win32con.SYNCHRONIZE, False, child_id)
            except pywintypes.error as error:
                assert error.args[0] == 87
            else:
                try:
                    assert win32event.WaitForSingleObject(handle, 3000) == win32event.WAIT_OBJECT_0
                finally:
                    handle.Close()
            assert client.get(path).json()["status"] == "running"
            recovered = subprocess.run(
                [sys.executable, "-m", "stt_service.worker", "--once"],
                cwd=ROOT,
                env=environment,
                capture_output=True,
                timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            assert recovered.returncode == 0
            assert client.get(path).json()["error"]["code"] == "WORKER_INTERRUPTED"
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)


@pytest.mark.skipif(os.name != "nt", reason="Windows fast-exit assignment race")
def test_process_group_accepts_already_exited_normalizer():
    from stt_service.adapters.engines.process import ProcessGroup

    process = subprocess.Popen(
        [sys.executable, "-c", "pass"], creationflags=subprocess.CREATE_NO_WINDOW
    )
    assert process.wait(timeout=5) == 0
    group = ProcessGroup(process)
    group.close()


def test_profile_hash_is_stable_when_environment_keys_are_reordered(tmp_path):
    first = profile(tmp_path).model_copy(
        update={"environment": {"STT_THREADS": "4", "STT_DTYPE": "auto"}}
    )
    second = profile(tmp_path).model_copy(
        update={"environment": {"STT_DTYPE": "auto", "STT_THREADS": "4"}}
    )
    assert first.fingerprint == second.fingerprint
