"""Admission races, durable FIFO, cancellation and space ownership; no paid services."""

import io
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import anyio
import httpx
import pytest
from conftest import StubInspector
from fastapi.testclient import TestClient
from sqlmodel import Session, select
from test_intake import submit
from test_upload_stream import multipart_parts
from test_worker_process import wait_for

from stt_service.adapters.admission import AdmissionControl
from stt_service.adapters.db.models import IntakeReservationRow, JobRow
from stt_service.adapters.db.store import Store
from stt_service.config import RuntimeConfig
from stt_service.domain.models import ErrorInfo, ServiceError
from stt_service.main import create_app
from stt_service.worker import Worker, WorkerStorageError


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_limit_defaults_and_environment(tmp_path, monkeypatch):
    config = RuntimeConfig(data_dir=tmp_path)
    assert (config.max_pending_jobs, config.max_concurrent_uploads) == (10, 2)
    assert config.max_stored_bytes == 64 * 1024**3
    assert config.min_free_disk_bytes == 1024**3
    assert config.upload_idle_timeout_seconds == 60
    monkeypatch.setenv("STT_DATA_DIR", str(tmp_path))
    for name, value in {
        "STT_MAX_PENDING_JOBS": "3",
        "STT_MAX_CONCURRENT_UPLOADS": "1",
        "STT_MAX_STORED_BYTES": "2097152",
        "STT_MIN_FREE_DISK_BYTES": "0",
        "STT_UPLOAD_IDLE_TIMEOUT_SECONDS": "2.5",
    }.items():
        monkeypatch.setenv(name, value)
    changed = RuntimeConfig.from_env()
    assert (changed.max_pending_jobs, changed.max_concurrent_uploads) == (3, 1)
    assert (changed.max_stored_bytes, changed.min_free_disk_bytes) == (2097152, 0)
    assert changed.upload_idle_timeout_seconds == 2.5
    assert changed.max_duration_ms == 180 * 60 * 1000


@pytest.mark.parametrize(
    "field,value",
    [
        ("max_pending_jobs", 0),
        ("max_pending_jobs", True),
        ("max_concurrent_uploads", -1),
        ("max_stored_bytes", 0),
        ("min_free_disk_bytes", -1),
        ("upload_idle_timeout_seconds", 0),
        ("upload_idle_timeout_seconds", float("nan")),
        ("upload_idle_timeout_seconds", True),
    ],
)
def test_invalid_limits_fail_before_start(tmp_path, field, value):
    with pytest.raises(ValueError):
        RuntimeConfig(data_dir=tmp_path, **{field: value})


def test_queue_cap_cancellation_persistence_and_no_result(config):
    config = replace(config, max_pending_jobs=2)
    app = create_app(config, StubInspector())
    with TestClient(app, base_url="http://127.0.0.1") as client:
        first, second = submit(client), submit(client)
        rejected = submit(client)
        assert rejected.status_code == 503
        assert rejected.json()["error"]["code"] == "QUEUE_FULL"
        assert rejected.headers["retry-after"] == "2"
        assert "job_id" not in rejected.json()
        state = client.get("/v1/queue").json()
        assert (state["queued_count"], state["reserved_count"], state["active_uploads"]) == (
            2,
            0,
            0,
        )
        assert not state["accepting_jobs"] and "QUEUE_FULL" in state["reasons"]
        assert str(config.data_dir) not in json.dumps(state)
        assert client.get("/v1/admin/settings").json()["limits"]["max_pending_jobs"] == 2
        first_path, second_path = first.headers["location"], second.headers["location"]
        before = client.get(first_path).json()
        cancelled = client.post(first_path + "/cancel")
        assert cancelled.status_code == 200
        saved = cancelled.json()
        assert saved["status"] == "cancelled" and saved["outcome"] is None
        assert saved["started_at"] is None and saved["completed_at"]
        assert saved["timings"]["total_elapsed_ms"] is not None
        assert saved["timings"]["worker_elapsed_ms"] is None
        assert saved["queue_position"] is None
        assert client.post(first_path + "/cancel").json() == saved
        assert client.get(second_path).json()["queue_position"] == 1
        assert app.state.store.get_job(saved["job_id"]).workspace_reserved_bytes == 0
        assert (
            config.data_dir / app.state.store.file(saved["job_id"], "input").relative_path
        ).read_bytes() == b"fixture"
        for suffix in ("/transcript", "/transcript?format=txt", "/segments"):
            response = client.get(first_path + suffix)
            assert response.status_code == 409
            assert response.json()["error"]["code"] == "JOB_CANCELLED"
        third = submit(client)
        assert third.status_code == 202
        assert (
            client.get(third.headers["location"]).json()["queue_sequence"]
            > before["queue_sequence"]
        )
        assert not list((config.data_dir / "uploads").iterdir())
    with TestClient(create_app(config, StubInspector()), base_url="http://127.0.0.1") as reopened:
        assert reopened.get(first_path).json() == saved


def test_fifo_uses_commit_sequence_even_if_clock_goes_back(client, app):
    first, second = submit(client), submit(client)
    first_id, second_id = first.json()["job_id"], second.json()["job_id"]
    with Session(app.state.store.engine) as session:
        row = session.get(JobRow, second_id)
        row.created_at = "2000-01-01T00:00:00.000000Z"
        session.add(row)
        session.commit()
    claimed = app.state.store.claim("owner")
    assert claimed.job_id == first_id
    assert client.post(first.headers["location"] + "/cancel").status_code == 409
    app.state.store.fail(first_id, "owner", ErrorInfo(code="TEST", message="test", retryable=False))
    assert app.state.store.claim("owner").job_id == second_id


def test_cancel_and_claim_race_has_one_winner(client, app):
    identifier = submit(client).json()["job_id"]
    barrier = Barrier(2)

    def cancel():
        barrier.wait()
        try:
            return app.state.store.cancel(identifier).status
        except ServiceError as exc:
            return exc.info.code

    def claim():
        barrier.wait()
        return app.state.store.claim("owner")

    with ThreadPoolExecutor(2) as pool:
        cancelled, claimed = pool.submit(cancel), pool.submit(claim)
        outcome, row = cancelled.result(), claimed.result()
    assert (outcome == "cancelled" and row is None) or (
        outcome == "JOB_NOT_CANCELLABLE" and row.job_id == identifier
    )
    final = app.state.store.get_job(identifier)
    assert final.status in ("running", "cancelled")
    assert (final.status == "cancelled") == (final.workspace_reserved_bytes == 0)


def test_completed_cannot_cancel_and_worker_releases_booking(client, app, config):
    path = submit(client).headers["location"]
    with Worker(config, inspector=StubInspector()) as worker:
        assert worker.run_once()
    assert client.get(path).json()["outcome"] == "success"
    assert client.post(path + "/cancel").status_code == 409
    assert client.post(f"/v1/jobs/{uuid4()}/cancel").status_code == 404
    assert app.state.store.get_job(path.rsplit("/", 1)[-1]).workspace_reserved_bytes == 0
    assert client.get("/v1/queue").json()["reserved_bytes"] == 0


def test_upload_slots_are_shared_and_live_lease_is_not_recovered(app, client, config):
    other_store = Store(config.data_dir)
    other = AdmissionControl(config, other_store)
    try:
        with app.state.admission.reserve(128) as first, other.reserve(128):
            (first.directory / "spool-live.part").write_bytes(b"live")
            other.recover()
            assert (first.directory / "spool-live.part").read_bytes() == b"live"
            rejected = submit(client)
            assert rejected.status_code == 429
            assert rejected.json()["error"]["code"] == "REQUEST_LIMIT_EXCEEDED"
            assert client.get("/v1/queue").json()["active_uploads"] == 2
        assert client.get("/v1/queue").json()["active_uploads"] == 0
        assert submit(client).status_code == 202
    finally:
        other_store.close()


def test_simultaneous_reservations_never_exceed_pending_cap(config):
    config = replace(config, max_pending_jobs=1)
    app = create_app(config, StubInspector())
    with TestClient(app, base_url="http://127.0.0.1"):
        barrier = Barrier(2)

        def reserve():
            barrier.wait()
            try:
                return app.state.admission.open(1)
            except ServiceError as exc:
                return exc.info.code

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: reserve(), range(2)))
        leases = [result for result in results if not isinstance(result, str)]
        assert len(leases) == 1 and "QUEUE_FULL" in results
        leases[0].close()


@pytest.mark.anyio
async def test_full_queue_rejects_before_consuming_body(config):
    app = create_app(replace(config, max_pending_jobs=1), StubInspector())
    consumed = []

    async def body():
        consumed.append(True)
        yield b"must not read"

    async with app.router.lifespan_context(app):
        with app.state.admission.reserve(1):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url="http://127.0.0.1"
            ) as api:
                response = await api.post(
                    "/v1/jobs",
                    content=body(),
                    headers={"content-type": "multipart/form-data; boundary=boundary"},
                )
                assert response.status_code == 503
        assert consumed == []
        assert app.state.store.list_jobs(20, 0) == []


@pytest.mark.anyio
@pytest.mark.parametrize("declared", [None, "1"])
async def test_stream_reserves_unknown_or_underreported_length_before_writes(config, declared):
    app = create_app(config, StubInspector())
    headers = {"content-type": "multipart/form-data; boundary=boundary"}
    if declared:
        headers["content-length"] = declared

    async def body():
        for part in multipart_parts(b"x" * 4000):
            yield part

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://127.0.0.1"
        ) as api:
            response = await api.post("/v1/jobs", content=body(), headers=headers)
            assert response.status_code == 202
            row = app.state.store.get_job(response.json()["job_id"])
            assert row.size_bytes == 4000 and row.workspace_reserved_bytes > 0
            assert (await api.get("/v1/queue")).json()["active_uploads"] == 0
    assert not list((config.data_dir / "uploads").iterdir())


@pytest.mark.anyio
async def test_idle_upload_times_out_and_releases_lease(config):
    config = replace(config, upload_idle_timeout_seconds=0.03)
    app = create_app(config, StubInspector())

    async def body():
        yield multipart_parts(b"x")[0]
        await anyio.sleep(0.2)
        yield b"unreachable"

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://127.0.0.1"
        ) as api:
            response = await api.post(
                "/v1/jobs",
                content=body(),
                headers={"content-type": "multipart/form-data; boundary=boundary"},
            )
            assert response.status_code == 408
            assert response.json()["error"]["code"] == "UPLOAD_TIMEOUT"
            assert (await api.get("/v1/queue")).json()["active_uploads"] == 0
            assert (await api.get("/v1/jobs")).json()["items"] == []
    assert not list((config.data_dir / "uploads").iterdir())


@pytest.mark.parametrize("limit", ["quota", "free_disk"])
def test_space_rejection_has_no_job_or_orphan_files(config, monkeypatch, limit):
    if limit == "quota":
        config = replace(config, max_stored_bytes=1024**2)
    else:
        monkeypatch.setattr(
            "stt_service.adapters.admission.shutil.disk_usage",
            lambda _: type("Usage", (), {"free": 0})(),
        )
    app = create_app(config, StubInspector())
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = submit(client)
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "STORAGE_CAPACITY_EXCEEDED"
        assert app.state.store.list_jobs(10, 0) == []
        assert client.get("/v1/queue").json()["active_uploads"] == 0
        assert not list((config.data_dir / "jobs").iterdir())
        assert not list((config.data_dir / "uploads").iterdir())


def test_storage_lost_after_admission_stops_before_external_llm(tmp_path, monkeypatch):
    from test_checkpoints import setup_job
    from test_checkpoints import submit as local_submit
    from test_llm import selected_client

    calls = []
    config, pipeline = setup_job(tmp_path, lambda request: calls.append(request))
    with selected_client(config) as api:
        path = local_submit(api)
        monkeypatch.setattr(
            "stt_service.adapters.admission.shutil.disk_usage",
            lambda _: type("Usage", (), {"free": 0})(),
        )
        with Worker(config, inspector=StubInspector(), pipeline=pipeline) as worker:
            with pytest.raises(WorkerStorageError):
                worker.run_once()
            assert worker.store.get_job(path.rsplit("/", 1)[-1]).workspace_reserved_bytes == 0
        result = api.get(path).json()
        assert result["outcome"] == "failure"
        assert calls == []
        assert api.get(path + "/transcript").status_code == 409


def test_process_death_recovers_only_owned_temporary_files(app, client, config, tmp_path):
    ready = tmp_path / "ready.json"
    script = tmp_path / "abandoned.py"
    script.write_text(
        """import json, sys
from pathlib import Path
from uuid import uuid4
from stt_service.config import RuntimeConfig
from stt_service.adapters.db.store import Store
from stt_service.adapters.admission import AdmissionControl
config = RuntimeConfig(data_dir=Path(sys.argv[1]), max_file_bytes=8192)
store = Store(config.data_dir)
manager = AdmissionControl(config, store)
lease = manager.open(100, request_key="abandoned-request-key")
(lease.directory / "spool-owned.part").write_bytes(b"temporary")
(lease.directory / "keep.txt").write_bytes(b"unknown")
job_id = str(uuid4())
lease.attach(job_id)
staging = manager.directory("jobs", job_id)
staging.mkdir()
(staging / "input.wav").write_bytes(b"unfinished")
(staging / "keep.txt").write_bytes(b"unknown")
Path(sys.argv[2]).write_text(json.dumps([lease.reservation_id, job_id]))
sys.stdin.read()
""",
        encoding="utf-8",
    )
    environment = os.environ.copy()
    environment["PYTHONUTF8"] = "1"
    process = subprocess.Popen(
        [sys.executable, str(script), str(config.data_dir), str(ready)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=environment,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    try:
        wait_for(lambda: ready.exists() or process.poll() is not None)
        assert ready.exists(), process.communicate(timeout=1)
        reservation, staging_id = json.loads(ready.read_text())
        manager = app.state.admission
        manager.recover()
        assert (manager.directory("uploads", reservation) / "spool-owned.part").exists()
        in_progress = client.post(
            "/v1/jobs",
            files={"file": ("retry.wav", b"retry")},
            headers={"Idempotency-Key": "abandoned-request-key"},
        )
        assert (
            in_progress.status_code == 409
            and in_progress.json()["error"]["code"] == "REQUEST_IN_PROGRESS"
        )
        process.kill()
        process.communicate(timeout=5)
        manager.recover()
        assert not (manager.directory("uploads", reservation) / "spool-owned.part").exists()
        assert (manager.directory("uploads", reservation) / "keep.txt").read_bytes() == b"unknown"
        assert not (manager.directory("jobs", staging_id) / "input.wav").exists()
        assert (manager.directory("jobs", staging_id) / "keep.txt").read_bytes() == b"unknown"
        assert client.get("/v1/queue").json()["active_uploads"] == 0
        retried = client.post(
            "/v1/jobs",
            files={"file": ("retry.wav", b"retry")},
            headers={"Idempotency-Key": "abandoned-request-key"},
        )
        assert retried.status_code == 202
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=5)


def test_committed_job_survives_abandoned_lease_recovery(app, client, config):
    key = str(uuid4())
    lease = app.state.admission.open(128, request_key=key)
    job = app.state.jobs.submit(io.BytesIO(b"committed"), "fixture.wav", lease)
    lease.lock.release()  # simulate request process death after DB commit
    app.state.admission.recover()
    assert (
        config.data_dir / app.state.store.file(job.job_id, "input").relative_path
    ).read_bytes() == b"committed"
    assert app.state.store.get_job(job.job_id).status == "queued"
    replayed = client.post(
        "/v1/jobs", files={"file": ("fixture.wav", b"committed")}, headers={"Idempotency-Key": key}
    )
    assert replayed.status_code == 202 and replayed.json()["job_id"] == job.job_id
    with Session(app.state.store.engine) as session:
        assert session.exec(select(IntakeReservationRow)).all() == []


def test_failed_recovery_keeps_reservation_and_can_retry(app, client, monkeypatch):
    lease = app.state.admission.open(1)
    path = lease.directory / "spool-owned.part"
    path.write_bytes(b"x")
    lease.lock.release()
    original = Path.unlink

    def blocked(self, *args, **kwargs):
        if self == path:
            raise PermissionError("synthetic sharing violation")
        return original(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", blocked)
        app.state.admission.recover()
        with Session(app.state.store.engine) as session:
            assert session.get(IntakeReservationRow, lease.reservation_id) is not None
    app.state.admission.recover()
    assert not path.exists()


def test_existing_booked_work_drains_after_quota_reduction(client, config):
    path = submit(client).headers["location"]
    lowered = replace(config, max_stored_bytes=1)
    with TestClient(
        create_app(lowered, StubInspector()), base_url="http://127.0.0.1"
    ) as restricted:
        assert submit(restricted).status_code == 503
        with Worker(lowered, inspector=StubInspector()) as worker:
            assert worker.run_once()
        assert restricted.get(path).json()["outcome"] == "success"
        assert restricted.get("/v1/queue").json()["reserved_bytes"] == 0
        assert restricted.get("/v1/queue").json()["stored_bytes"] > 1


def test_workspace_growth_cannot_spend_other_job_disk_reservation(client, app, config, monkeypatch):
    first = submit(client).json()["job_id"]
    submit(client)
    claimed = app.state.store.claim("owner")
    assert claimed.job_id == first
    manager = app.state.admission
    state = manager.status()
    # Enough disk for this individual write, but not for all booked work plus growth.
    free = config.min_free_disk_bytes + state["reserved_bytes"]
    monkeypatch.setattr(
        "stt_service.adapters.admission.shutil.disk_usage",
        lambda _: type("Usage", (), {"free": free})(),
    )
    with pytest.raises(ServiceError) as failed:
        manager.ensure_capacity(first, claimed.workspace_reserved_bytes + 1, "owner")
    assert failed.value.info.code == "STORAGE_CAPACITY_EXCEEDED"
    assert (
        app.state.store.get_job(first).workspace_reserved_bytes == claimed.workspace_reserved_bytes
    )


def test_internal_resume_shares_admission_replays_without_new_slot_and_joins_tail(client, config):
    from test_resume import FailedPublish, service

    parent = submit(client).json()["job_id"]
    with Worker(config, inspector=StubInspector(), files=FailedPublish(config.data_dir)) as worker:
        with pytest.raises(WorkerStorageError):
            worker.run_once()
    limited = replace(config, max_pending_jobs=1)
    resumer = service(limited)
    try:
        queued = submit(client).json()["job_id"]
        plan = resumer.preview(parent)
        key = str(uuid4())
        with pytest.raises(ServiceError) as full:
            resumer.enqueue(parent, request_key=key, expected_plan_revision=plan.revision)
        assert full.value.info.code == "QUEUE_FULL"
        resumer.store.cancel(queued)
        before = submit(client).json()["job_id"]
        resumer.store.claim("owner")  # Running jobs do not consume a pending slot.
        child = resumer.enqueue(parent, request_key=key, expected_plan_revision=plan.revision)
        assert child.queue_sequence > resumer.store.get_job(before).queue_sequence
        assert child.workspace_reserved_bytes > 0
        repeated = resumer.enqueue(parent, request_key=key, expected_plan_revision=plan.revision)
        assert repeated.job_id == child.job_id
        assert len(resumer.store.queue_positions()) == 1
    finally:
        resumer.store.close()
