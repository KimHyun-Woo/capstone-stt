"""Durability and failure injection only; no real models or external requests."""

import json
import sqlite3
from contextlib import closing
from uuid import uuid4

import httpx
import pytest
from conftest import StubInspector
from sqlalchemy import event
from test_llm import baseline, envelope, select, selected_client
from test_local_v1 import profile

from stt_service.adapters.db.store import SCHEMA_VERSION, Store
from stt_service.adapters.engines.llm import OllamaRiskAssessor
from stt_service.adapters.engines.local import ConfiguredPipeline
from stt_service.adapters.files import ManagedFiles
from stt_service.config import RuntimeConfig
from stt_service.domain.llm import OllamaRiskConfig
from stt_service.domain.models import ServiceError
from stt_service.domain.results import PipelineResult
from stt_service.worker import Worker, WorkerStorageError


def setup_job(tmp_path, response):
    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        local_engine=profile(tmp_path),
        local_llm=OllamaRiskConfig(model="TEST DOUBLE", batch_size=1),
    )
    assessor = OllamaRiskAssessor(config.local_llm, transport=httpx.MockTransport(response))
    pipeline = ConfiguredPipeline(config, risk_providers={"ollama": assessor})

    def three_segments(context):
        value = baseline(context).model_dump(mode="json")
        original = value["segments"][0]
        value["segments"] = [
            original | {"segment_id": f"s{i}", "start_ms": i * 300, "end_ms": (i + 1) * 300}
            for i in range(3)
        ]
        return PipelineResult.model_validate(value)

    pipeline.local.process = three_segments
    return config, pipeline


def submit(api):
    select(api, "ollama")
    return api.post("/v1/jobs", files={"file": ("fixture.wav", b"synthetic")}).headers["location"]


def test_partial_llm_keeps_baseline_and_only_valid_batches_after_restart(tmp_path):
    calls = []

    def response(request):
        calls.append(request)
        return (
            httpx.Response(200, json=envelope(request)) if len(calls) == 1 else httpx.Response(503)
        )

    config, pipeline = setup_job(tmp_path, response)
    with selected_client(config) as api:
        path = submit(api)
        with Worker(config, inspector=StubInspector(), pipeline=pipeline) as worker:
            assert worker.run_once()
            rows = worker.store.checkpoints(path.rsplit("/", 1)[-1])
        assert {(row.stage, row.unit_id) for row in rows} == {
            ("local_baseline", "transcript"),
            ("llm_batch", "ollama-000001"),
            ("final_candidate", "result"),
        }
        job = api.get(path).json()
        assert len(calls) == 2 and job["outcome"] == "partial_success"
        assert job["warnings"][0]["stage"] == "llm_risk"
        assert job["metrics"]["attempted_window_count"] == 0
        txt = api.get(path + "/transcript?format=txt").content
        assert txt.decode() == "\n".join(["😀원문 그대로"] * 3)
        assert all(
            item["llm_assessment"] is None
            for item in api.get(path + "/segments").json()["segments"]
        )
    with selected_client(config) as api:
        assert api.get(path).json() == job
        assert api.get(path + "/transcript?format=txt").content == txt
    files = ManagedFiles(config.data_dir)
    for row in rows:
        manifest = json.loads(row.manifest_json)
        assert manifest["schema_version"] == "web-checkpoint-0.1"
        assert len(manifest["input_sha256"]) == len(manifest["settings_sha256"]) == 64
        body = json.loads(files.read_verified(row))
        if row.stage == "local_baseline":
            assert body["llm"] is None and body["outcome"] == "success"
        if row.stage == "llm_batch":
            assert body["inputs"][0]["segment_id"] == "s0"


@pytest.mark.parametrize("failed_stage", ["local_baseline", "llm_batch", "final_candidate"])
def test_checkpoint_storage_failure_stops_pipeline_without_claiming_partial_success(
    tmp_path, monkeypatch, failed_stage
):
    calls = []

    def response(request):
        calls.append(request)
        return httpx.Response(200, json=envelope(request))

    config, pipeline = setup_job(tmp_path, response)
    with selected_client(config) as api:
        path = submit(api)
        with Worker(config, inspector=StubInspector(), pipeline=pipeline) as worker:
            original = worker.store.record_checkpoint

            def fail(row, worker_id):
                if row.stage == failed_stage:
                    raise OSError("test-only checkpoint storage failure")
                original(row, worker_id)

            monkeypatch.setattr(worker.store, "record_checkpoint", fail)
            with pytest.raises(WorkerStorageError):
                worker.run_once()
            assert all(
                row.stage != failed_stage
                for row in worker.store.checkpoints(path.rsplit("/", 1)[-1])
            )
        job = api.get(path).json()
        assert job["outcome"] == "failure" and job["error"]["code"] == "STORAGE_ERROR"
        assert api.get(path + "/transcript").status_code == 409
        assert (
            len(calls) == {"local_baseline": 0, "llm_batch": 1, "final_candidate": 3}[failed_stage]
        )


@pytest.mark.parametrize("rollback", [False, True])
def test_v4_upgrade_preserves_results_and_rolls_back_new_schema(config, rollback):
    with selected_client(config) as api:
        path = api.post("/v1/jobs", files={"file": ("fixture.wav", b"synthetic")}).headers[
            "location"
        ]
        with Worker(config, inspector=StubInspector()) as worker:
            assert worker.run_once()
        txt = api.get(path + "/transcript?format=txt").content
    database = config.data_dir / "service.sqlite3"
    with closing(sqlite3.connect(database)) as db:
        db.execute("DROP TABLE checkpoints")
        db.execute("ALTER TABLE jobs DROP COLUMN warnings_json")
        db.execute("PRAGMA user_version=4")
        db.commit()
    store = Store(config.data_dir)

    def fail(_c, _cur, statement, _params, _ctx, _many):
        if statement.startswith("PRAGMA user_version="):
            raise OSError("test-only migration failure")

    if rollback:
        event.listen(store.engine, "after_cursor_execute", fail)
        with pytest.raises(OSError):
            store.initialize()
        event.remove(store.engine, "after_cursor_execute", fail)
        with closing(sqlite3.connect(database)) as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == 4
            assert "warnings_json" not in [row[1] for row in db.execute("PRAGMA table_info(jobs)")]
            assert not db.execute(
                "SELECT name FROM sqlite_master WHERE name='checkpoints'"
            ).fetchall()
    store.initialize()
    store.close()
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    with selected_client(config) as api:
        assert api.get(path).json()["warnings"] == []
        assert api.get(path + "/transcript?format=txt").content == txt


def test_checkpoint_integrity_and_input_hash_are_checked(tmp_path):
    config, pipeline = setup_job(tmp_path, lambda _: pytest.fail("No network on modified input"))
    with selected_client(config) as api:
        path = submit(api)
        job_id = path.rsplit("/", 1)[-1]
        (config.data_dir / "jobs" / job_id / "input.wav").write_bytes(b"modified!")
        with Worker(config, inspector=StubInspector(), pipeline=pipeline) as worker:
            assert worker.run_once()
            assert worker.store.checkpoints(job_id) == []
        assert api.get(path).json()["error"]["code"] == "TRANSCRIPTION_FAILED"
    # Artifact verification rejects changed bytes even when the size is unchanged.
    files = ManagedFiles(config.data_dir)
    artifact = files.write_checkpoint(job_id, {"text": "valid"})
    target = files.resolve(job_id, artifact.relative_path)
    target.write_bytes(b"x" * artifact.size_bytes)
    with pytest.raises(ServiceError, match="해시"):
        files.read_verified(artifact)


def test_worker_interruption_preserves_local_checkpoint_without_replaying_llm(tmp_path):
    calls = []

    def crash(request):
        calls.append(request)
        raise SystemExit("test-only interruption during LLM")

    config, pipeline = setup_job(tmp_path, crash)
    with selected_client(config) as api:
        path = submit(api)
        job_id = path.rsplit("/", 1)[-1]
        with Worker(config, inspector=StubInspector(), pipeline=pipeline) as worker:
            with pytest.raises(SystemExit):
                worker.run_once()
        with Worker(config, inspector=StubInspector(), pipeline=pipeline) as worker:
            assert not worker.run_once()
            rows = worker.store.checkpoints(job_id)
        assert len(calls) == 1
        assert [row.stage for row in rows] == ["local_baseline"]
        assert (
            json.loads(ManagedFiles(config.data_dir).read_verified(rows[0]))["outcome"] == "success"
        )
        assert api.get(path).json()["error"]["code"] == "WORKER_INTERRUPTED"


def test_invalid_local_baseline_is_rejected_before_checkpoint_or_llm(tmp_path):
    config, pipeline = setup_job(tmp_path, lambda _: pytest.fail("No LLM on wrong baseline"))
    pipeline.local.process = lambda context: baseline(context).model_copy(
        update={"job_id": uuid4()}
    )
    with selected_client(config) as api:
        path = submit(api)
        with Worker(config, inspector=StubInspector(), pipeline=pipeline) as worker:
            assert worker.run_once()
            assert worker.store.checkpoints(path.rsplit("/", 1)[-1]) == []
        assert api.get(path).json()["error"]["code"] == "MERGE_FAILED"
