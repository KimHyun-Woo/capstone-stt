import sqlite3
from contextlib import closing

import pytest
from conftest import StubInspector
from fastapi.testclient import TestClient
from sqlalchemy import event

from stt_service.adapters.db.store import SCHEMA_VERSION, Store
from stt_service.adapters.files import ManagedFiles
from stt_service.domain.timing import (
    JobTimings,
    StageTiming,
    TimingRecorder,
    timing_stage,
    wall_elapsed_ms,
)
from stt_service.main import create_app
from stt_service.worker import Worker, WorkerStorageError


def test_phase_elapsed_uses_monotonic_clock_despite_wall_clock_reversal(monkeypatch):
    ticks = iter([1000000000, 2000000000, 3500000000, 4000000000])
    stamps = iter(
        [
            "2026-11-15T12:00:00Z",
            "2026-11-15T12:01:00Z",
            "2026-11-15T11:59:00Z",
            "2026-11-15T12:02:00Z",
        ]
    )
    monkeypatch.setattr("stt_service.domain.timing.time.perf_counter_ns", lambda: next(ticks))
    monkeypatch.setattr("stt_service.domain.timing.utc_now", lambda: next(stamps))
    reports = []
    with TimingRecorder(reports.append).bind():
        with timing_stage("local_transcription"):
            pass
    assert reports[-1].stages[0].elapsed_ms == 1500
    assert reports[-1].worker_elapsed_ms == 3000
    assert reports[1].stages[0].elapsed_ms is None
    assert wall_elapsed_ms("2026-11-15T12:01:00Z", "2026-11-15T11:59:00Z") is None


def test_mock_timing_is_persisted_without_inventing_real_inference_steps(config):
    with TestClient(create_app(config, StubInspector()), base_url="http://127.0.0.1") as api:
        path = api.post("/v1/jobs", files={"file": ("fixture.wav", b"fixture")}).headers["location"]
        assert api.get(path).json()["timings"]["queue_wait_ms"] is None
        with Worker(config, inspector=StubInspector()) as worker:
            assert worker.run_once()
        job = api.get(path).json()
        timing = job["timings"]
        assert [s["stage"] for s in timing["stages"]] == [
            "input_check",
            "mock_pipeline",
            "result_validation",
            "result_save",
        ]
        assert all(s["status"] == "completed" and s["elapsed_ms"] >= 0 for s in timing["stages"])
        assert timing["worker_elapsed_ms"] >= sum(s["elapsed_ms"] for s in timing["stages"])
        assert timing["queue_wait_ms"] >= 0 and timing["total_elapsed_ms"] >= 0
        text = api.get(path + "/transcript?format=txt").content
    with TestClient(create_app(config, StubInspector()), base_url="http://127.0.0.1") as api:
        assert api.get(path).json() == job
        assert api.get(path + "/transcript?format=txt").content == text


def test_save_failure_preserves_finished_and_failed_phase_timings(config):
    class FailedFiles(ManagedFiles):
        def publish(self, _result):
            raise OSError("test-only file save failure")

    with TestClient(create_app(config, StubInspector()), base_url="http://127.0.0.1") as api:
        path = api.post("/v1/jobs", files={"file": ("fixture.wav", b"fixture")}).headers["location"]
        with Worker(
            config, inspector=StubInspector(), files=FailedFiles(config.data_dir)
        ) as worker:
            with pytest.raises(WorkerStorageError):
                worker.run_once()
        job = api.get(path).json()
        assert job["outcome"] == "failure" and job["error"]["code"] == "STORAGE_ERROR"
        timing = job["timings"]
        assert timing["stages"][-1]["stage"] == "result_save"
        assert timing["stages"][-1]["status"] == "failed"
        assert timing["stages"][-1]["elapsed_ms"] >= 0 and timing["worker_elapsed_ms"] >= 0


def test_recovery_does_not_count_downtime_as_inference(config):
    with TestClient(create_app(config, StubInspector()), base_url="http://127.0.0.1") as api:
        path = api.post("/v1/jobs", files={"file": ("fixture.wav", b"fixture")}).headers["location"]
        with Worker(config) as worker:
            job = worker.store.claim(worker.worker_id)
            worker.store.record_timings(
                job.job_id,
                worker.worker_id,
                JobTimings(
                    worker_started_at="2020-01-01T00:00:00Z",
                    stages=[
                        StageTiming(
                            stage="audio_normalization",
                            status="completed",
                            started_at="2020-01-01T00:00:00Z",
                            completed_at="2020-01-01T00:00:01Z",
                            elapsed_ms=1000,
                        ),
                        StageTiming(stage="local_transcription", started_at="2020-01-01T00:00:01Z"),
                    ],
                ),
            )
        with Worker(config):
            pass
        job = api.get(path).json()
        assert job["error"]["code"] == "WORKER_INTERRUPTED"
        timing = job["timings"]
        assert timing["stages"][0]["elapsed_ms"] == 1000
        assert timing["stages"][1]["status"] == "interrupted"
        assert timing["stages"][1]["elapsed_ms"] is None
        assert timing["worker_elapsed_ms"] is timing["total_elapsed_ms"] is None


def test_timing_storage_failure_prevents_engine_execution(config, monkeypatch):
    with TestClient(create_app(config, StubInspector()), base_url="http://127.0.0.1") as api:
        api.post("/v1/jobs", files={"file": ("fixture.wav", b"fixture")})
        with Worker(config) as worker:

            def failed(*_):
                raise OSError("test-only timing storage failure")

            monkeypatch.setattr(worker.store, "record_timings", failed)
            monkeypatch.setattr(
                worker.processor, "process", lambda _: pytest.fail("Engine must not run")
            )
            with pytest.raises(WorkerStorageError):
                worker.run_once()


@pytest.mark.parametrize("fail_migration", [False, True])
def test_v3_migration_preserves_transcript_and_rolls_back_on_error(config, fail_migration):
    with TestClient(create_app(config, StubInspector()), base_url="http://127.0.0.1") as api:
        path = api.post("/v1/jobs", files={"file": ("fixture.wav", b"fixture")}).headers["location"]
        with Worker(config, inspector=StubInspector()) as worker:
            assert worker.run_once()
        original = api.get(path + "/transcript?format=txt").content
    database = config.data_dir / "service.sqlite3"
    with closing(sqlite3.connect(database)) as db:
        db.execute("ALTER TABLE jobs DROP COLUMN timings_json")
        db.execute("PRAGMA user_version=3")
        db.commit()
    store = Store(config.data_dir)

    def fail(_connection, _cursor, statement, _parameters, _context, _many):
        if statement.upper().startswith("PRAGMA USER_VERSION="):
            raise OSError("test-only migration failure")

    if fail_migration:
        event.listen(store.engine, "after_cursor_execute", fail)
        with pytest.raises(OSError):
            store.initialize()
        event.remove(store.engine, "after_cursor_execute", fail)
        with closing(sqlite3.connect(database)) as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == 3
            assert "timings_json" not in [row[1] for row in db.execute("PRAGMA table_info(jobs)")]
    store.initialize()
    store.close()
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    with TestClient(create_app(config, StubInspector()), base_url="http://127.0.0.1") as api:
        assert api.get(path).json()["timings"] is None
        assert api.get(path + "/transcript?format=txt").content == original
