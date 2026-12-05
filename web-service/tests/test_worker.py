import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest
from conftest import StubInspector
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, select

from stt_service.adapters.db.models import JobFileRow, SegmentRow, WindowRow
from stt_service.adapters.db.store import SCHEMA_VERSION
from stt_service.adapters.engines.mock import MockPipeline
from stt_service.adapters.files import ManagedFiles
from stt_service.adapters.worker_lock import WorkerAlreadyRunning
from stt_service.domain.models import ErrorInfo, MediaInfo, MediaInspection
from stt_service.main import create_app
from stt_service.worker import Worker, WorkerStorageError


class LongInspector:
    def inspect(self, _path, _extension):
        return MediaInspection(media=MediaInfo(format_name="wav", duration_ms=60000))


def submit(client):
    response = client.post(
        "/v1/jobs", files={"file": ("fixture.wav", b"fixture")}, data={"duplicate_policy": "create"}
    )
    assert response.status_code == 202, response.text
    return response.headers["location"]


@pytest.fixture
def worker_app(config):
    return create_app(config, LongInspector())


@pytest.fixture
def worker_client(worker_app):
    with TestClient(worker_app, base_url="http://127.0.0.1") as client:
        yield client


def test_worker_completes_and_result_apis_persist(worker_client, worker_app, config):
    location = submit(worker_client)
    with Worker(config) as worker:
        assert worker_client.get("/healthz").json()["worker_available"] is True
        assert worker.run_once() is True
        assert worker.run_once() is False
    job = worker_client.get(location).json()
    assert (job["status"], job["outcome"], job["progress_percent"]) == ("completed", "success", 100)
    assert job["started_at"] and job["completed_at"]
    assert job["metrics"]["attempted_window_count"] == 2
    assert job["metrics"]["retranscription_ratio"] == 0.5
    assert job["cost"]["estimated_billable_seconds"] == 30
    assert job["cost"]["actual_external_request_count"] == 0
    assert job["cost"]["hybrid_estimated_amount"] is None
    transcript = worker_client.get(location + "/transcript").json()
    segments = worker_client.get(location + "/segments").json()["segments"]
    assert transcript["text"] == "\n".join(s["text"] for s in segments)
    txt = worker_client.get(location + "/transcript?format=txt")
    assert txt.status_code == 200 and txt.content == transcript["text"].encode("utf-8")
    assert 'filename="fixture.txt"' in txt.headers["content-disposition"]
    assert not txt.content.startswith(b"\xef\xbb\xbf")
    assert worker_client.get("/healthz").json()["worker_available"] is False
    assert str(config.data_dir) not in str(transcript) + str(segments)
    with Session(worker_app.state.store.engine) as session:
        assert len(session.exec(select(SegmentRow)).all()) == 4
        windows = session.exec(select(WindowRow)).all()
        assert len(windows) == 2 and json.loads(windows[0].payload_json)["timeline"]
    with TestClient(create_app(config), base_url="http://127.0.0.1") as restarted:
        assert restarted.get(location).json() == job
        assert restarted.get(location + "/transcript").json() == transcript
        assert restarted.get(location + "/transcript?format=txt").content == txt.content


@pytest.mark.parametrize("failures", [frozenset({"w0001"}), frozenset({"w0001", "w0002"})])
def test_partial_failure_preserves_original(worker_client, config, failures):
    location = submit(worker_client)
    with Worker(config, pipeline=MockPipeline(failed_windows=failures)) as worker:
        worker.run_once()
    job = worker_client.get(location).json()
    assert job["outcome"] == "partial_success"
    listing = worker_client.get("/v1/jobs?status=partial_success").json()
    assert listing["total"] == 1 and listing["items"][0]["job_id"] == job["job_id"]
    assert job["metrics"]["failed_window_count"] == len(failures)
    segments = worker_client.get(location + "/segments").json()["segments"]
    failed = [s for s in segments if s["source"] == "retranscription_failed"]
    assert len(failed) == len(failures)
    for s in failed:
        assert s["text"] == s["local_text"] == s["original_text"]
        assert s["retranscribed_text"] is None and s["error"]["retryable"] is False
    transcript = worker_client.get(location + "/transcript").json()
    assert transcript["text"] == "\n".join(s["text"] for s in segments)
    assert worker_client.get(location + "/transcript?format=txt").content == transcript[
        "text"
    ].encode("utf-8")
    with TestClient(create_app(config), base_url="http://127.0.0.1") as restarted:
        assert restarted.get(location + "/transcript").json() == transcript
        assert restarted.get(location + "/segments").json()["segments"] == segments


@pytest.mark.parametrize(
    "stage,code",
    [
        ("transcribe", "TRANSCRIPTION_FAILED"),
        ("selection", "SELECTION_FAILED"),
        ("merge", "MERGE_FAILED"),
    ],
)
def test_pipeline_failure_is_a_saved_job_failure(worker_client, config, stage, code):
    location = submit(worker_client)
    with Worker(config, pipeline=MockPipeline(fail_stage=stage)) as worker:
        assert worker.run_once()
    job = worker_client.get(location).json()
    assert job["outcome"] == "failure" and job["error"]["code"] == code
    assert job["progress_percent"] is None
    assert worker_client.get(location + "/transcript").status_code == 409


def test_queued_job_keeps_original_budget_snapshot(worker_client, config):
    first = submit(worker_client)
    assert (
        worker_client.patch(
            "/v1/admin/settings", json={"expected_revision": 1, "budget_ratio": 0.0}
        ).status_code
        == 200
    )
    second = submit(worker_client)
    with Worker(config) as worker:
        assert worker.run_once() and worker.run_once()
    assert worker_client.get(first).json()["metrics"]["attempted_window_count"] == 2
    assert worker_client.get(second).json()["metrics"]["attempted_window_count"] == 0
    assert worker_client.get(second).json()["outcome"] == "success"
    segments = worker_client.get(second + "/segments").json()["segments"]
    assert all(s["source"] == "local" and s["text"] == s["original_text"] for s in segments)


def test_single_worker_lock_and_api_restart_do_not_interrupt_owner(
    worker_client, worker_app, config
):
    location = submit(worker_client)
    with Worker(config) as first:
        claimed = first.store.claim(first.worker_id)
        assert claimed is not None
        with pytest.raises(WorkerAlreadyRunning):
            with Worker(config):
                pass
        with TestClient(create_app(config), base_url="http://127.0.0.1") as second_api:
            assert second_api.get(location).json()["status"] == "running"
        assert first.store.get_job(claimed.job_id).worker_id == first.worker_id
        assert not first.store.fail(
            claimed.job_id,
            "not-the-owner",
            ErrorInfo(code="TEST", message="test", retryable=False),
        )
    # Only the next lock-owning worker may recover the abandoned running job.
    with Worker(config):
        pass
    recovered = worker_client.get(location).json()
    assert recovered["outcome"] == "failure" and recovered["error"]["code"] == "WORKER_INTERRUPTED"


def test_claim_is_atomic_and_allows_only_one_running_job(worker_client, config):
    submit(worker_client)
    submit(worker_client)
    with Worker(config) as worker:
        with ThreadPoolExecutor(max_workers=2) as pool:
            claims = list(pool.map(worker.store.claim, [worker.worker_id, worker.worker_id]))
        assert sum(claim is not None for claim in claims) == 1


@pytest.mark.parametrize("role", ["result_json", "result_txt"])
def test_missing_or_corrupted_results_are_not_success_responses(
    worker_client, worker_app, config, role
):
    location = submit(worker_client)
    with Worker(config) as worker:
        worker.run_once()
    file = worker_app.state.store.file(location.rsplit("/", 1)[1], role)
    path = config.data_dir / file.relative_path
    if role == "result_json":
        body = bytearray(path.read_bytes())
        body[-1] ^= 1
        path.write_bytes(body)
    else:
        path.unlink()
    for suffix in ("/transcript", "/segments", "/transcript?format=txt"):
        response = worker_client.get(location + suffix)
        assert response.status_code == 500 and response.json()["error"]["code"] == "STORAGE_ERROR"


def test_result_commit_failure_rolls_back_all_result_rows(worker_client, worker_app, config):
    location = submit(worker_client)

    def fail_insert(_connection, _cursor, statement, _parameters, _context, _many):
        if statement.lstrip().upper().startswith("INSERT INTO SEGMENTS"):
            raise OSError("synthetic result commit failure")

    with Worker(config) as worker:
        event.listen(worker.store.engine, "after_cursor_execute", fail_insert)
        try:
            with pytest.raises(WorkerStorageError):
                worker.run_once()
        finally:
            event.remove(worker.store.engine, "after_cursor_execute", fail_insert)
    job = worker_client.get(location).json()
    assert job["outcome"] == "failure" and job["error"]["code"] == "STORAGE_ERROR"
    with Session(worker_app.state.store.engine) as session:
        assert session.exec(select(SegmentRow)).all() == []
        assert session.exec(select(WindowRow)).all() == []
        assert [f.role for f in session.exec(select(JobFileRow)).all()] == ["input"]
    assert worker_client.get(location + "/transcript").status_code == 409


def test_file_publication_failure_never_marks_success(worker_client, config):
    class FailingFiles(ManagedFiles):
        def publish(self, result):
            raise OSError("synthetic disk error")

    location = submit(worker_client)
    with Worker(config, files=FailingFiles(config.data_dir)) as worker:
        with pytest.raises(WorkerStorageError):
            worker.run_once()
    assert worker_client.get(location).json()["outcome"] == "failure"


def test_invalid_engine_contract_is_rejected(worker_client, config):
    class BadPipeline(MockPipeline):
        def process(self, context):
            result = super().process(context)
            result.segments[0].text = "unexpected unselected replacement"
            return result

    location = submit(worker_client)
    with Worker(config, pipeline=BadPipeline()) as worker:
        worker.run_once()
    assert worker_client.get(location).json()["error"]["code"] == "MERGE_FAILED"


def test_second_result_file_failure_cannot_expose_partial_output(
    worker_client, config, monkeypatch
):
    import stt_service.adapters.files as files_module

    original_replace = files_module.os.replace

    def fail_txt(source, target):
        if target.name == "result.txt":
            raise OSError("synthetic second publication failure")
        return original_replace(source, target)

    location = submit(worker_client)
    monkeypatch.setattr(files_module.os, "replace", fail_txt)
    with Worker(config) as worker:
        with pytest.raises(WorkerStorageError):
            worker.run_once()
    folder = config.data_dir / "jobs" / location.rsplit("/", 1)[1]
    assert (folder / "result.json").exists()
    assert not (folder / "result.txt").exists()
    assert not list(folder.glob("*.part"))
    assert worker_client.get(location).json()["outcome"] == "failure"
    assert worker_client.get(location + "/transcript").status_code == 409


def test_error_after_successful_commit_cannot_overwrite_completed_job(
    worker_client, config, monkeypatch
):
    location = submit(worker_client)
    with Worker(config) as worker:
        original_complete = worker.store.complete

        def complete_then_raise(*args):
            original_complete(*args)
            raise OSError("synthetic post-commit error")

        monkeypatch.setattr(worker.store, "complete", complete_then_raise)
        with pytest.raises(WorkerStorageError):
            worker.run_once()
    assert worker_client.get(location).json()["outcome"] == "success"
    assert worker_client.get(location + "/transcript").status_code == 200
    with Worker(config) as restarted:
        assert restarted.run_once() is False
    assert worker_client.get(location).json()["outcome"] == "success"


def test_unknown_duration_is_checked_by_worker(config):
    class Unknown:
        def inspect(self, _path, _extension):
            return MediaInspection(media=MediaInfo(format_name="wav", duration_ms=None))

    with TestClient(create_app(config, Unknown()), base_url="http://127.0.0.1") as client:
        location = submit(client)
        with Worker(config, inspector=StubInspector()) as worker:
            worker.run_once()
        assert client.get(location).json()["duration_ms"] == 1000


def test_v2_schema_migration_adds_worker_tables_and_rolls_back(config):
    config.prepare()
    from stt_service.adapters.db.store import Store

    store = Store(config.data_dir)
    store.initialize()
    store.close()
    with closing(sqlite3.connect(config.data_dir / "service.sqlite3")) as db:
        for table in ("segments", "retranscription_windows", "worker_runtime"):
            db.execute(f"DROP TABLE {table}")
        for column in ("metrics_json", "cost_json", "worker_id"):
            db.execute(f"ALTER TABLE jobs DROP COLUMN {column}")
        db.execute("PRAGMA user_version=2")
        db.commit()
    store = Store(config.data_dir)

    def fail_alter(_connection, _cursor, statement, _parameters, _context, _many):
        if statement.lstrip().upper().startswith("ALTER TABLE"):
            raise OSError("synthetic migration interruption")

    event.listen(store.engine, "after_cursor_execute", fail_alter)
    try:
        with pytest.raises(OSError):
            store.initialize()
    finally:
        event.remove(store.engine, "after_cursor_execute", fail_alter)
        store.close()
    with closing(sqlite3.connect(config.data_dir / "service.sqlite3")) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 2
        assert "metrics_json" not in {c[1] for c in db.execute("PRAGMA table_info(jobs)")}
    store = Store(config.data_dir)
    try:
        store.initialize()
        assert store.settings()[0] == 1
    finally:
        store.close()
    with closing(sqlite3.connect(config.data_dir / "service.sqlite3")) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
