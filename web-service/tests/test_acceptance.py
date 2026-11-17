"""P5 acceptance gaps. Synthetic media and fault injection, never paid/model calls."""

import logging
import socket

import pytest
from conftest import StubInspector, wave_bytes
from fastapi.testclient import TestClient
from test_media_integration import FFPROBE, live_server
from test_worker import LongInspector
from test_worker_process import blocking_worker, wait_for, worker_command

from stt_service.adapters.engines.mock import MockPipeline
from stt_service.domain.models import MediaInfo, MediaInspection
from stt_service.main import create_app
from stt_service.worker import Worker


@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_file_size_boundary(config, delta):
    with TestClient(create_app(config, StubInspector()), base_url="http://127.0.0.1") as client:
        response = client.post(
            "/v1/jobs", files={"file": ("boundary.wav", b"x" * (config.max_file_bytes + delta))}
        )
        assert response.status_code == (413 if delta > 0 else 202)
        assert len(client.get("/v1/jobs").json()["items"]) == (0 if delta > 0 else 1)
        assert not list((config.data_dir / "uploads").iterdir())


@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_duration_boundary_without_large_audio(config, delta):
    class BoundaryInspector:
        def inspect(self, _path, _extension):
            return MediaInspection(
                media=MediaInfo(format_name="wav", duration_ms=config.max_duration_ms + delta)
            )

    with TestClient(create_app(config, BoundaryInspector()), base_url="http://127.0.0.1") as client:
        response = client.post("/v1/jobs", files={"file": ("boundary.wav", b"fixture")})
        assert response.status_code == (201 if delta > 0 else 202)
        if delta > 0:
            assert response.json()["error"]["code"] == "DURATION_LIMIT_EXCEEDED"
        else:
            with Worker(config) as worker:
                assert worker.run_once()
            assert client.get(response.headers["location"]).json()["outcome"] == "success"


@pytest.mark.parametrize("ratio", [0, 0.5, 1])
def test_persisted_mock_budget_cost_and_local_baseline(config, ratio):
    with TestClient(create_app(config, LongInspector()), base_url="http://127.0.0.1") as client:
        assert (
            client.patch(
                "/v1/admin/settings", json={"expected_revision": 1, "budget_ratio": ratio}
            ).status_code
            == 200
        )
        location = client.post("/v1/jobs", files={"file": ("budget.wav", b"fixture")}).headers[
            "location"
        ]
        with Worker(config) as worker:
            worker.run_once()
        job = client.get(location).json()
        segments = client.get(location + "/segments").json()["segments"]
        assert job["metrics"]["attempted_window_count"] == int(4 * ratio)
        assert job["cost"]["estimated_billable_seconds"] == int(60 * ratio)
        assert job["cost"]["actual_external_request_count"] == 0
        assert job["cost"]["hybrid_estimated_amount"] is None
        assert all(s["original_text"] == s["local_text"] for s in segments)
        if ratio == 0:
            assert all(s["source"] == "local" and s["text"] == s["local_text"] for s in segments)


def test_engine_exception_canary_is_not_in_public_result_or_worker_log(config, caplog):
    canary = "FAKE_SECRET_p5_55dfc7_PRIVATE"

    class BrokenPipeline(MockPipeline):
        def process(self, context):
            raise RuntimeError(f"{canary}: synthetic private input path")

    with TestClient(create_app(config, LongInspector()), base_url="http://127.0.0.1") as client:
        location = client.post("/v1/jobs", files={"file": ("fixture.wav", b"fixture")}).headers[
            "location"
        ]
        with caplog.at_level(logging.INFO), Worker(config, pipeline=BrokenPipeline()) as worker:
            worker.run_once()
        for path in (location, location + "/transcript", "/v1/admin/settings", "/v1/jobs"):
            assert canary not in client.get(path).text
        assert canary not in caplog.text and "RuntimeError" not in caplog.text
        assert client.get(location).json()["error"]["code"] == "TRANSCRIPTION_FAILED"


@pytest.mark.media
@pytest.mark.skipif(not FFPROBE, reason="ffprobe required for live intake")
def test_api_worker_queue_and_crash_recovery_as_one_flow(tmp_path):
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        port = candidate.getsockname()[1]
    data = tmp_path / "service-data"
    marker, release = tmp_path / "entered", tmp_path / "release"
    with live_server(data, port) as api:
        completed = api.post("/v1/jobs", files={"file": ("completed.wav", wave_bytes())}).headers[
            "location"
        ]
        assert worker_command(data, "--once").returncode == 0
        preserved = [
            api.get(completed + suffix).content
            for suffix in ("", "/transcript", "/segments", "/transcript?format=txt")
        ]
        with blocking_worker(data, marker, release):
            audio = wave_bytes(16)
            active = api.post("/v1/jobs", files={"file": ("active.wav", audio)}).headers["location"]
            wait_for(marker.exists)
            assert marker.read_text(encoding="utf-8") == active.rsplit("/", 1)[1]
            # A second job is accepted while inference is blocked, using its own snapshot.
            queued = api.post(
                "/v1/jobs",
                files={"file": ("queued.wav", audio)},
                data={"duplicate_policy": "create"},
            )
            assert queued.status_code == 202
            queued = queued.headers["location"]
            changed = api.patch(
                "/v1/admin/settings", json={"expected_revision": 1, "budget_ratio": 0}
            )
            assert changed.status_code == 200
            newer = api.post("/v1/jobs", files={"file": ("newer.wav", audio)}).headers["location"]
            assert api.get(active).json()["status"] == "running"
            assert api.get(queued).json()["status"] == "queued"
            assert api.get(newer).json()["status"] == "queued"
            assert worker_command(data, "--once").returncode == 2
        assert api.get(active).json()["status"] == "running"  # no speculative API recovery
    with live_server(data, port) as restarted:
        assert restarted.get(active).json()["status"] == "running"
        assert worker_command(data, "--once").returncode == 0
        failed = restarted.get(active).json()
        assert failed["error"]["code"] == "WORKER_INTERRUPTED"
        assert restarted.get(queued).json()["outcome"] == "success"
        assert restarted.get(queued).json()["settings_revision"] == 1
        assert restarted.get(queued).json()["metrics"]["attempted_window_count"] == 1
        assert restarted.get(newer).json()["status"] == "queued"
        assert worker_command(data, "--once").returncode == 0
        assert restarted.get(newer).json()["settings_revision"] == 2
        assert restarted.get(newer).json()["outcome"] == "success"
        assert restarted.get(newer).json()["metrics"]["attempted_window_count"] == 0
        assert worker_command(data, "--once").returncode == 0
        assert restarted.get(active).json() == failed
        assert [
            restarted.get(completed + suffix).content
            for suffix in ("", "/transcript", "/segments", "/transcript?format=txt")
        ] == preserved
        jobs = restarted.get("/v1/jobs").json()["items"]
        assert all(
            job["status"] == "completed" and job["cost"]["actual_external_request_count"] == 0
            for job in jobs
        )
