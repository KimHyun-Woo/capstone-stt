import os
import shutil
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from conftest import wave_bytes
from fastapi.testclient import TestClient

from stt_service.main import create_app
from stt_service.worker import Worker

ROOT = Path(__file__).resolve().parents[1]
FFPROBE = os.environ.get("STT_TEST_FFPROBE") or shutil.which("ffprobe")
FFMPEG = os.environ.get("STT_TEST_FFMPEG") or shutil.which("ffmpeg")
if not FFPROBE and (ROOT / "var/tools/ffprobe.exe").is_file():
    FFPROBE = str(ROOT / "var/tools/ffprobe.exe")
if not FFMPEG and (ROOT / "var/tools/ffmpeg.exe").is_file():
    FFMPEG = str(ROOT / "var/tools/ffmpeg.exe")

pytestmark = pytest.mark.media


@pytest.mark.skipif(
    not FFPROBE or not FFMPEG, reason="ffprobe/ffmpeg required for media integration"
)
@pytest.mark.parametrize("extension", ["wav", "flac", "mp3", "aac", "m4a"])
def test_supported_formats_with_actual_media_tools(config, tmp_path, extension):
    config = replace(config, ffprobe=FFPROBE, max_file_bytes=1024 * 1024)
    source = tmp_path / "source.wav"
    source.write_bytes(wave_bytes())
    target = tmp_path / f"fixture.{extension}"
    subprocess.run(
        [FFMPEG, "-v", "error", "-y", "-i", str(source), str(target)],
        check=True,
        capture_output=True,
        timeout=20,
    )
    with TestClient(create_app(config), base_url="http://127.0.0.1") as client:
        response = client.post("/v1/jobs", files={"file": (target.name, target.read_bytes())})
        assert response.status_code == 202, response.text
        job = client.get(response.headers["location"]).json()
        assert job["duration_ms"] > 0 and job["status"] == "queued"
        with Worker(config) as worker:
            assert worker.run_once()
        location = response.headers["location"]
        assert client.get(location).json()["outcome"] == "success"
        transcript = client.get(location + "/transcript").json()
        assert client.get(location + "/transcript?format=txt").content == transcript["text"].encode(
            "utf-8"
        )


@pytest.mark.skipif(not FFPROBE, reason="ffprobe required")
def test_corruption_and_duration_with_actual_ffprobe(config):
    config = replace(config, ffprobe=FFPROBE, max_duration_ms=50)
    with TestClient(create_app(config), base_url="http://127.0.0.1") as client:
        response = client.post("/v1/jobs", files={"file": ("broken.wav", b"not a wave file")})
        assert response.status_code == 201 and response.json()["error"]["code"] == "CORRUPT_AUDIO"
        response = client.post("/v1/jobs", files={"file": ("long.wav", wave_bytes())})
        assert response.status_code == 201
        assert response.json()["error"]["code"] == "DURATION_LIMIT_EXCEEDED"


def test_actual_missing_media_tool(config):
    config = replace(config, ffprobe=str(config.data_dir / "missing-tool.exe"))
    with TestClient(create_app(config), base_url="http://127.0.0.1") as client:
        response = client.post("/v1/jobs", files={"file": ("valid.wav", wave_bytes())})
        assert (
            response.status_code == 503
            and response.json()["error"]["code"] == "MEDIA_TOOL_UNAVAILABLE"
        )
        assert client.get("/v1/jobs").json()["items"] == []


@contextmanager
def live_server(data_dir, port):
    environment = os.environ.copy()
    environment.update(STT_DATA_DIR=str(data_dir), STT_FFPROBE=FFPROBE, PYTHONUTF8="1")
    with (data_dir.parent / "api-test.log").open("ab") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "stt_service.main", "--port", str(port)],
            cwd=ROOT,
            env=environment,
            stdout=log,
            stderr=log,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        try:
            with httpx.Client(
                base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=1
            ) as client:
                deadline = time.monotonic() + 10
                while True:
                    if process.poll() is not None:
                        pytest.fail("API process exited; inspect api-test.log")
                    try:
                        if client.get("/healthz").status_code == 200:
                            break
                    except httpx.TransportError:
                        pass
                    if time.monotonic() >= deadline:
                        pytest.fail("API did not start within 10 seconds")
                    time.sleep(0.05)
                yield client
        finally:
            process.terminate()
            process.wait(timeout=10)


@pytest.mark.skipif(not FFPROBE, reason="ffprobe required for live intake")
def test_real_api_process_restart_preserves_job_and_settings(tmp_path):
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        port = candidate.getsockname()[1]
    data_dir = tmp_path / "live-data"
    with live_server(data_dir, port) as client:
        response = client.post("/v1/jobs", files={"file": ("fixture.wav", wave_bytes())})
        assert response.status_code == 202
        location = response.headers["location"]
        before = client.get(location).json()
        changed = client.patch(
            "/v1/admin/settings", json={"expected_revision": 1, "budget_ratio": 0.2}
        )
        assert changed.status_code == 200
        assert client.get("/docs").status_code == 200
        assert client.get("/healthz", headers={"host": "unrelated.invalid"}).status_code == 400
    with live_server(data_dir, port) as restarted:
        assert restarted.get(location).json() == before
        assert restarted.get("/v1/admin/settings").json()["revision"] == 2
        assert restarted.get("/v1/jobs").json()["items"][0]["job_id"] == before["job_id"]


@pytest.mark.skipif(not FFPROBE, reason="ffprobe required for live intake")
def test_live_api_worker_result_download_and_restart(tmp_path):
    from test_worker_process import worker_command

    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        port = candidate.getsockname()[1]
    data_dir = tmp_path / "live-worker-data"
    with live_server(data_dir, port) as client:
        accepted = client.post("/v1/jobs", files={"file": ("fixture.wav", wave_bytes())})
        assert accepted.status_code == 202
        location = accepted.headers["location"]
        worker = worker_command(data_dir, "--once")
        assert worker.returncode == 0, worker.stderr.decode(errors="replace")
        job = client.get(location).json()
        assert job["status"] == "completed" and job["outcome"] == "success"
        result = client.get(location + "/transcript").json()
        txt = client.get(location + "/transcript?format=txt")
        assert txt.status_code == 200 and txt.content == result["text"].encode("utf-8")
        assert client.get(location + "/segments").json()["segments"]
    with live_server(data_dir, port) as restarted:
        assert restarted.get(location).json() == job
        assert restarted.get(location + "/transcript").json() == result
        assert restarted.get(location + "/transcript?format=txt").content == txt.content


@pytest.mark.skipif(not FFPROBE, reason="ffprobe required for live intake")
def test_api_process_restart_during_worker_processing(tmp_path):
    from test_worker_process import blocking_worker, wait_for

    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        port = candidate.getsockname()[1]
    data_dir = tmp_path / "active-worker-data"
    marker, release = tmp_path / "active-entered", tmp_path / "active-release"
    with blocking_worker(data_dir, marker, release) as worker_process:
        with live_server(data_dir, port) as client:
            accepted = client.post("/v1/jobs", files={"file": ("fixture.wav", wave_bytes())})
            assert accepted.status_code == 202
            location = accepted.headers["location"]
            wait_for(
                lambda: (
                    marker.exists()
                    and marker.read_text(encoding="utf-8") == location.rsplit("/", 1)[1]
                )
            )
            running = client.get(location).json()
            assert running["status"] == "running"
        with live_server(data_dir, port) as restarted:
            assert worker_process.poll() is None
            assert restarted.get(location).json() == running
            assert restarted.get("/healthz").json()["worker_available"]
            release.touch()
            wait_for(lambda: restarted.get(location).json()["status"] == "completed")
            completed = restarted.get(location).json()
            assert completed["outcome"] == "success"
            assert completed["started_at"] == running["started_at"]
            assert restarted.get(location + "/transcript").status_code == 200
