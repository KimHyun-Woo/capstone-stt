from pathlib import Path

import pytest
from conftest import StubInspector
from fastapi.testclient import TestClient

from stt_service.domain.models import ErrorInfo, MediaInfo, MediaInspection, ServiceError
from stt_service.main import create_app


def submit(client, filename="sample.wav", content=b"fixture"):
    # These tests deliberately create independent jobs; duplicate policy has its own suite.
    return client.post(
        "/v1/jobs",
        files={"file": (filename, content, "audio/wav")},
        data={"duplicate_policy": "create"},
    )


def test_acceptance_persistence_and_public_contract(client, app, config):
    accepted = submit(client)
    assert accepted.status_code == 202
    location = accepted.headers["location"]
    assert accepted.json()["status_url"] == location
    job = client.get(location).json()
    assert job["status"] == "queued" and job["outcome"] is None
    assert job["started_at"] is None and job["completed_at"] is None
    assert job["pipeline_mode"] == "mock" and job["settings_revision"] == 1
    assert job["progress_percent"] == 0
    assert job["cost"]["currency"] is None
    assert job["metrics"]["retranscription_ratio"] is None
    assert job["cost"]["actual_external_request_count"] == 0
    assert "settings_snapshot_json" not in job and "relative_path" not in job
    assert str(config.data_dir) not in accepted.text + str(job)
    with TestClient(create_app(config, StubInspector()), base_url="http://127.0.0.1") as reopened:
        assert reopened.get(location).json() == job
    row = app.state.store.get_job(job["job_id"])
    assert row.creator_principal == "local"
    assert len(row.sha256) == 64
    paths = list((config.data_dir / "jobs").glob("*/input.wav"))
    assert len(paths) == 1 and paths[0].read_bytes() == b"fixture"


def test_settings_snapshot_and_conflict(client, app):
    first = submit(client).json()["job_id"]
    settings = client.get("/v1/admin/settings").json()
    assert settings["budget_basis"] == "cloud_stt_cost_ratio"
    assert settings["credentials_configured"] == {}
    assert settings["supported_providers"]["local_stt"] == ["mock"]
    changed = client.patch("/v1/admin/settings", json={"expected_revision": 1, "budget_ratio": 0.2})
    assert changed.status_code == 200 and changed.json()["revision"] == 2
    second = submit(client).json()["job_id"]
    old, new = app.state.store.get_job(first), app.state.store.get_job(second)
    assert old.settings_revision == 1 and new.settings_revision == 2
    import json

    assert json.loads(old.settings_snapshot_json)["budget_ratio"] == 0.5
    assert json.loads(new.settings_snapshot_json)["budget_ratio"] == 0.2
    conflict = client.patch(
        "/v1/admin/settings", json={"expected_revision": 1, "budget_ratio": 1.0}
    )
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "SETTINGS_CONFLICT"
    assert client.get("/v1/admin/settings").json()["budget_ratio"] == 0.2


@pytest.mark.parametrize(
    "patch",
    [
        {"expected_revision": 1},
        {"expected_revision": 1, "budget_ratio": None},
        {"expected_revision": 1, "budget_ratio": -0.1},
        {"expected_revision": 1, "budget_ratio": 1.1},
        {"expected_revision": 1, "budget_ratio": True},
        {"expected_revision": True, "budget_ratio": 0.5},
        {"expected_revision": 1, "local_stt_provider": "whisper"},
        {"expected_revision": 1, "budget_basis": "seconds"},
        {"expected_revision": 1, "api_key": "fake"},
    ],
)
def test_invalid_settings(client, patch):
    response = client.patch("/v1/admin/settings", json=patch)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REQUEST"


@pytest.mark.parametrize(
    "filename,body,code",
    [
        ("empty.wav", b"", "EMPTY_AUDIO"),
        ("sample.exe", b"x", "UNSUPPORTED_AUDIO"),
    ],
)
def test_invalid_audio_creates_failed_job(client, filename, body, code):
    accepted = submit(client, filename, body)
    assert accepted.status_code == 201
    job = client.get(accepted.headers["location"]).json()
    assert job["status"] == "completed" and job["outcome"] == "failure"
    assert job["error"]["code"] == code and job["started_at"] is None
    assert job["completed_at"] and job["progress_percent"] is None
    for suffix in ("/transcript", "/segments"):
        response = client.get(accepted.headers["location"] + suffix)
        assert response.status_code == 409 and response.json()["error"]["code"] == "JOB_FAILED"


def test_results_are_not_fabricated(client):
    location = submit(client).headers["location"]
    for suffix in ("/transcript", "/transcript?format=txt", "/segments"):
        result = client.get(location + suffix)
        assert result.status_code == 409 and result.json()["error"]["code"] == "RESULT_NOT_READY"
    assert client.get(location + "/transcript?format=xml").status_code == 422
    assert client.get("/healthz").json()["worker_available"] is False


def test_request_rejections_do_not_create_jobs(client, config):
    for response in (
        client.post("/v1/jobs"),
        client.post("/v1/jobs", files={"other": ("x.wav", b"x")}),
        client.post("/v1/jobs", files=[("file", ("a.wav", b"x")), ("file", ("b.wav", b"x"))]),
    ):
        assert response.status_code == 422
    oversized = submit(client, content=b"x" * (config.max_file_bytes + 1))
    assert oversized.status_code == 413
    assert client.get("/v1/jobs").json()["items"] == []
    assert not list((config.data_dir / "uploads").iterdir())
    assert not list((config.data_dir / "jobs").iterdir())


@pytest.mark.parametrize("path", ["/v1/jobs/not-a-uuid", "/v1/jobs?limit=0", "/v1/jobs?offset=-1"])
def test_validation_and_not_found(client, path):
    assert client.get(path).status_code == 422
    assert client.get("/v1/jobs/11111111-1111-4111-8111-111111111111").status_code == 404


def test_list_order_and_path_filename(client, config):
    a = submit(client, "../../unsafe.wav").json()["job_id"]
    b = submit(client, r"C:\private\second.wav").json()["job_id"]
    result = client.get("/v1/jobs?limit=1").json()
    assert result["limit"] == 1 and result["offset"] == 0
    assert result["total"] == result["overall_total"] == 2
    assert result["items"][0]["job_id"] == b
    assert client.get("/v1/jobs?limit=1&offset=1").json()["items"][0]["job_id"] == a
    paths = list((config.data_dir / "jobs").glob("*/input.wav"))
    assert len(paths) == 2
    assert not (config.data_dir / "unsafe.wav").exists()


def test_job_listing_search_and_status_counts_ignore_page_boundaries(client, app):
    running = submit(client, "회의_Report%01.wav").json()["job_id"]
    cancelled = submit(client, "회의XReport101.wav").json()["job_id"]
    queued = submit(client, "회의_Report%02.wav").json()["job_id"]
    failed = submit(client, "회의_Report%03.wav", b"").json()["job_id"]
    assert app.state.store.claim("test-worker").job_id == running
    assert client.post(f"/v1/jobs/{cancelled}/cancel").status_code == 200

    def listing(**params):
        response = client.get("/v1/jobs", params=params)
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["overall_total"] == 4
        return data["total"], [item["job_id"] for item in data["items"]]

    assert listing(q=" _report% ", limit=1) == (3, [failed])
    assert listing(q="_REPORT%", limit=1, offset=2) == (3, [running])
    assert listing(q="_REPORT%", limit=1, offset=30) == (3, [])
    assert listing(q="_REPORT%", status="queued") == (1, [queued])
    assert listing(q="_REPORT%", status="cancelled") == (0, [])
    assert listing(status="cancelled") == (1, [cancelled])
    assert listing(status="running") == (1, [running])
    assert listing(status="completed") == (1, [failed])
    assert listing(status="failure") == (1, [failed])
    assert client.get("/v1/jobs", params={"status": "invalid"}).status_code == 422


def test_tool_failure_and_db_failure_cleanup(client, app, config, monkeypatch):
    def unavailable(*_args):
        raise ServiceError("MEDIA_TOOL_UNAVAILABLE", "도구 실행 불가", True)

    monkeypatch.setattr(app.state.jobs.inspector, "inspect", unavailable)
    assert submit(client).status_code == 503
    assert not list((config.data_dir / "uploads").iterdir())
    monkeypatch.setattr(app.state.jobs.inspector, "inspect", StubInspector().inspect)

    def fail(*_args, **_kwargs):
        raise OSError("internal fake private path")

    monkeypatch.setattr(app.state.store, "register", fail)
    response = submit(client)
    assert response.status_code == 500 and "private" not in response.text
    assert client.get("/v1/jobs").json()["items"] == []
    assert not list((config.data_dir / "jobs").iterdir())


def test_duration_limit_and_corrupt_media(config):
    class Inspector:
        def inspect(self, _path: Path, _extension: str):
            return MediaInspection(media=MediaInfo(format_name="wav", duration_ms=43_200_001))

    with TestClient(create_app(config, Inspector()), base_url="http://127.0.0.1") as client:
        response = submit(client)
        assert response.status_code == 201
        assert response.json()["error"]["code"] == "DURATION_LIMIT_EXCEEDED"

    class Corrupt:
        def inspect(self, _path, _extension):
            return MediaInspection(
                error=ErrorInfo(code="CORRUPT_AUDIO", message="손상", retryable=False)
            )

    with TestClient(create_app(config, Corrupt()), base_url="http://127.0.0.1") as client:
        assert submit(client).json()["error"]["code"] == "CORRUPT_AUDIO"


def test_unknown_duration_can_queue(config):
    class UnknownDuration:
        def inspect(self, _path, _extension):
            return MediaInspection(media=MediaInfo(format_name="aac", duration_ms=None))

    with TestClient(create_app(config, UnknownDuration()), base_url="http://127.0.0.1") as client:
        response = submit(client)
        assert response.status_code == 202
        assert client.get(response.headers["location"]).json()["duration_ms"] is None


def test_readiness_docs_assets_and_local_origin(client):
    schema = client.get("/openapi.json").json()
    body = schema["paths"]["/v1/jobs"]["post"]["requestBody"]
    assert body["content"]["multipart/form-data"]["schema"]["required"] == ["file"]
    assert "ErrorResponse" in schema["components"]["schemas"]
    assert client.get("/docs").status_code == 200
    assert client.get("/").status_code == 200
    assert client.get("/static/style.css").status_code == 200
    response = client.post("/v1/jobs", headers={"origin": "https://unrelated.invalid"})
    assert response.status_code == 422 and "access-control-allow-origin" not in response.headers


def test_settings_are_selected_at_registration_not_upload_start(config):
    app = create_app(config, StubInspector())

    class MutatingInspector:
        def inspect(self, _path, _extension):
            from stt_service.domain.models import SettingsPatch

            app.state.store.patch_settings(SettingsPatch(expected_revision=1, budget_ratio=0.3))
            return StubInspector().inspect(_path, _extension)

    app.state.jobs.inspector = MutatingInspector()
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = submit(client)
        assert client.get(response.headers["location"]).json()["settings_revision"] == 2


def test_schema_version_does_not_silently_reset(config):
    with TestClient(create_app(config, StubInspector()), base_url="http://127.0.0.1") as client:
        job_id = submit(client).json()["job_id"]
    import sqlite3

    with sqlite3.connect(config.data_dir / "service.sqlite3") as db:
        db.execute("PRAGMA user_version=99")
    with pytest.raises(RuntimeError, match="스키마"):
        with TestClient(create_app(config, StubInspector()), base_url="http://127.0.0.1"):
            pass
    with sqlite3.connect(config.data_dir / "service.sqlite3") as db:
        assert db.execute("SELECT job_id FROM jobs").fetchone()[0] == job_id


def test_input_save_limit_also_applies_outside_http(app, config):
    import io

    with TestClient(app, base_url="http://127.0.0.1"):
        with pytest.raises(ServiceError, match="상한"):
            app.state.jobs.submit(io.BytesIO(b"x" * (config.max_file_bytes + 1)), "x.wav")
    assert not list((config.data_dir / "uploads").iterdir())
