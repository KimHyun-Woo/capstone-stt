"""Submission identity, durable receipts and atomic duplicate detection; no inference services."""

import io
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from threading import Barrier
from uuid import uuid4

import httpx
import pytest
from conftest import StubInspector
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, select
from test_resume import FailedPublish, service
from test_worker import LongInspector

from stt_service.adapters.db.models import IntakeReservationRow, RequestKeyRow
from stt_service.adapters.db.store import SCHEMA_VERSION, Store
from stt_service.adapters.engines.mock import MockPipeline
from stt_service.main import create_app
from stt_service.worker import Worker, WorkerStorageError


def post(client, key=None, payload=b"same synthetic bytes", name="fixture.wav", policy=None):
    return client.post(
        "/v1/jobs",
        files={"file": (name, payload, "audio/wav")},
        headers={"Idempotency-Key": key} if key else {},
        data={"duplicate_policy": policy} if policy is not None else {},
    )


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_receipt_is_original_after_completion_settings_change_and_reopen(config):
    key = str(uuid4())
    with TestClient(create_app(config, StubInspector()), base_url="http://127.0.0.1") as api:
        original = post(api, key)
        assert original.status_code == 202
        assert "idempotency-replayed" not in original.headers
        original_job = api.get(original.headers["location"]).json()
        with Worker(config, inspector=StubInspector()) as worker:
            worker.run_once()
        assert api.get(original.headers["location"]).json()["status"] == "completed"
        assert (
            api.patch(
                "/v1/admin/settings", json={"expected_revision": 1, "budget_ratio": 0.1}
            ).status_code
            == 200
        )

    class NoInspection:
        def inspect(self, *_):
            pytest.fail("A completed receipt replay must not inspect with current tools/settings")

    with TestClient(create_app(config, NoInspection()), base_url="http://127.0.0.1") as api:
        replayed = post(api, key, name="renamed.wav")
        assert replayed.status_code == original.status_code
        assert replayed.content == original.content
        assert replayed.headers["location"] == original.headers["location"]
        assert replayed.headers["idempotency-replayed"] == "true"
        assert len(api.get("/v1/jobs").json()["items"]) == 1
        assert (
            api.get(original.headers["location"]).json()["settings_revision"]
            == original_job["settings_revision"]
        )
    assert len(list((config.data_dir / "jobs").iterdir())) == 1
    assert not list((config.data_dir / "uploads").iterdir())


def test_failed_admission_receipt_preserves_original_201(client):
    key = str(uuid4())
    first = post(client, key, payload=b"")
    assert first.status_code == 201 and first.json()["error"]["code"] == "EMPTY_AUDIO"
    replayed = post(client, key, payload=b"")
    assert (replayed.status_code, replayed.content) == (201, first.content)
    # A new request after overall failure may create a separate failed job.
    other = post(client, str(uuid4()), payload=b"")
    assert other.status_code == 201 and other.json()["job_id"] != first.json()["job_id"]


@pytest.mark.parametrize("change", ["bytes", "format", "policy"])
def test_same_key_different_content_conflicts_without_new_data(client, config, change):
    key = str(uuid4())
    first = post(client, key)
    kwargs = (
        {"payload": b"different"}
        if change == "bytes"
        else {"name": "fixture.mp3"}
        if change == "format"
        else {"policy": "create"}
    )
    response = post(client, key, **kwargs)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    assert post(client, key).content == first.content
    assert len(list((config.data_dir / "jobs").iterdir())) == 1
    assert not list((config.data_dir / "uploads").iterdir())


def test_replay_uses_no_pending_slot_at_full_queue(config):
    config = replace(config, max_pending_jobs=1)
    app = create_app(config, StubInspector())
    with TestClient(app, base_url="http://127.0.0.1") as api:
        key = str(uuid4())
        first = post(api, key)
        assert post(api, str(uuid4()), payload=b"other").status_code == 503
        with app.state.admission.reserve(128, request_key=key) as lease:
            assert lease.replaying
            state = app.state.admission.status()
            assert (state["queued_count"], state["reserved_count"], state["active_uploads"]) == (
                1,
                0,
                1,
            )
        assert post(api, key).content == first.content
        assert app.state.store.queue_positions() == {first.json()["job_id"]: 1}


@pytest.mark.anyio
async def test_in_progress_key_rejects_before_read_without_another_reservation(config):
    app = create_app(config, StubInspector())
    consumed = []
    key = str(uuid4())

    async def body():
        consumed.append(True)
        yield b"not consumed"

    async with app.router.lifespan_context(app):
        with app.state.admission.reserve(128, request_key=key):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url="http://127.0.0.1"
            ) as api:
                response = await api.post(
                    "/v1/jobs",
                    headers={
                        "Idempotency-Key": key,
                        "content-type": "multipart/form-data; boundary=b",
                    },
                    content=body(),
                )
                assert response.status_code == 409
                assert response.json()["error"]["code"] == "REQUEST_IN_PROGRESS"
                assert response.headers["retry-after"] == "2"
            assert app.state.admission.status()["active_uploads"] == 1
        assert consumed == []


@pytest.mark.parametrize("key", ["short", "x" * 129, "has space in this key"])
def test_invalid_key_is_rejected_without_intake(client, app, key):
    assert post(client, key).status_code == 422
    assert app.state.admission.status()["active_uploads"] == 0
    assert app.state.store.list_jobs(20, 0) == []


def test_duplicate_default_and_intentional_create_join_queue_tail(client):
    first = post(client, str(uuid4()))
    duplicate = post(client, str(uuid4()), name="different-name.wav")
    assert duplicate.status_code == 409
    body = duplicate.json()
    assert body["error"]["code"] == "DUPLICATE_FILE"
    assert body["existing_job_id"] == first.json()["job_id"]
    assert body["status_url"] == first.headers["location"]
    rerun = post(client, str(uuid4()), policy="create")
    assert rerun.status_code == 202 and rerun.json()["job_id"] != first.json()["job_id"]
    old, new = (client.get(x.headers["location"]).json() for x in (first, rerun))
    assert new["queue_sequence"] > old["queue_sequence"]


def test_duplicate_comparison_uses_effective_values_not_revision(client):
    original = post(client)
    client.patch("/v1/admin/settings", json={"expected_revision": 1, "budget_ratio": 0.2})
    different = post(client)
    assert different.status_code == 202
    client.patch("/v1/admin/settings", json={"expected_revision": 2, "budget_ratio": 0.5})
    same = post(client)
    assert same.status_code == 409 and same.json()["existing_job_id"] == original.json()["job_id"]
    # Equal names with distinct bytes/formats are independent inputs.
    assert post(client, payload=b"other bytes").status_code == 202
    assert post(client, name="fixture.mp3").status_code == 202


@pytest.mark.parametrize("state", ["running", "success", "partial_success", "failure", "cancelled"])
def test_duplicate_eligibility_by_state(client, app, config, state):
    if state == "partial_success":
        app.state.jobs.inspector = LongInspector()
    path = post(client).headers["location"]
    if state == "running":
        app.state.store.claim("owner")
    elif state == "cancelled":
        client.post(path + "/cancel")
    else:
        pipeline = (
            MockPipeline(fail_stage="transcribe")
            if state == "failure"
            else MockPipeline(failed_windows=frozenset({"w0002"}))
            if state == "partial_success"
            else MockPipeline()
        )
        with Worker(config, inspector=LongInspector(), pipeline=pipeline) as worker:
            worker.run_once()
        assert client.get(path).json()["outcome"] == state
    response = post(client)
    assert response.status_code == (202 if state in {"failure", "cancelled"} else 409)


@pytest.mark.parametrize("same_key", [True, False])
def test_concurrent_registration_is_atomic_for_key_and_file(config, same_key):
    barrier = Barrier(2)
    key = str(uuid4())

    class RaceInspector(StubInspector):
        def inspect(self, *args):
            if not same_key:
                barrier.wait(timeout=5)
            return super().inspect(*args)

    apps = [create_app(config, RaceInspector()), create_app(config, RaceInspector())]
    with (
        TestClient(apps[0], base_url="http://127.0.0.1") as first,
        TestClient(apps[1], base_url="http://127.0.0.1") as second,
    ):

        def send(api):
            if same_key:
                barrier.wait(timeout=5)
            return post(api, key if same_key else str(uuid4()))

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(send, (first, second)))
        assert len(first.get("/v1/jobs").json()["items"]) == 1
        assert any(result.status_code == 202 for result in results)
        assert all(result.status_code in {202, 409} for result in results)
        if same_key:
            assert (
                post(first, key).json()["job_id"]
                == first.get("/v1/jobs").json()["items"][0]["job_id"]
            )
        else:
            assert sorted(result.status_code for result in results) == [202, 409]
            assert (
                next(result for result in results if result.status_code == 409).json()["error"][
                    "code"
                ]
                == "DUPLICATE_FILE"
            )
    assert len(list((config.data_dir / "jobs").iterdir())) == 1
    assert not list((config.data_dir / "uploads").iterdir())


def test_key_and_duplicate_scope_follow_server_principal(client, app):
    key = str(uuid4())
    with app.state.admission.reserve(128, request_key=key, principal="other") as lease:
        foreign = app.state.jobs.accept(io.BytesIO(b"same synthetic bytes"), "fixture.wav", lease)
    response = post(client, key)
    assert response.status_code == 202 and response.json()["job_id"] != foreign.job.job_id
    assert post(client, key).content == response.content


@pytest.mark.parametrize(
    "fault", ["INSERT INTO request_keys", "UPDATE request_keys SET fingerprint"]
)
def test_key_or_job_commit_failure_rolls_back_everything(client, app, config, fault):
    key = str(uuid4())

    def fail(_c, _cur, statement, _params, _context, _many):
        if statement.startswith(fault):
            raise OSError("test-only receipt persistence failure")

    event.listen(app.state.store.engine, "after_cursor_execute", fail)
    try:
        response = post(client, key)
        assert response.status_code == 500
    finally:
        event.remove(app.state.store.engine, "after_cursor_execute", fail)
    assert app.state.store.list_jobs(20, 0) == []
    assert not list((config.data_dir / "jobs").iterdir())
    assert not list((config.data_dir / "uploads").iterdir())
    assert post(client, key).status_code == 202


def test_replay_keeps_upload_limits_and_cleans_request_link(client, app, config):
    key = str(uuid4())
    first = post(client, key)
    assert post(client, key, payload=b"x" * (config.max_file_bytes + 1)).status_code == 413
    assert post(client, key).content == first.content
    with Session(app.state.store.engine) as session:
        rows = session.exec(select(RequestKeyRow)).all()
        assert len(rows) == 1 and rows[0].reservation_id is None
        assert session.exec(select(IntakeReservationRow)).all() == []


def test_openapi_documents_key_and_option(client):
    operation = client.get("/openapi.json").json()["paths"]["/v1/jobs"]["post"]
    assert any(parameter["name"] == "Idempotency-Key" for parameter in operation["parameters"])
    properties = operation["requestBody"]["content"]["multipart/form-data"]["schema"]["properties"]
    assert properties["duplicate_policy"]["enum"] == ["reject", "create"]


@pytest.mark.parametrize(
    "failed_statement",
    [
        None,
        "ALTER TABLE intake_reservations ADD COLUMN",
        "CREATE TABLE request_keys",
        "INSERT INTO request_keys",
        "PRAGMA user_version=",
    ],
)
def test_v7_transition_keeps_resume_keys_and_original_files(client, config, failed_statement):
    parent = post(client).json()["job_id"]
    with Worker(config, inspector=StubInspector(), files=FailedPublish(config.data_dir)) as worker:
        with pytest.raises(WorkerStorageError):
            worker.run_once()
    resumer = service(config)
    key = str(uuid4())
    plan = resumer.preview(parent)
    child = resumer.enqueue(parent, request_key=key, expected_plan_revision=plan.revision)
    resumer.store.close()
    database = config.data_dir / "service.sqlite3"
    with closing(sqlite3.connect(database)) as db:
        db.execute("DROP TABLE request_keys")
        db.execute("ALTER TABLE intake_reservations DROP COLUMN replaying")
        db.execute("PRAGMA user_version=7")
        db.commit()
    store = Store(config.data_dir)

    def fail(_c, _cur, statement, _params, _context, _many):
        if failed_statement and statement.lstrip().startswith(failed_statement):
            raise OSError("test-only v8 transition failure")

    if failed_statement:
        event.listen(store.engine, "after_cursor_execute", fail)
        try:
            with pytest.raises(OSError, match="test-only v8 transition failure"):
                store.initialize()
        finally:
            event.remove(store.engine, "after_cursor_execute", fail)
        with closing(sqlite3.connect(database)) as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == 7
            assert (
                db.execute("SELECT name FROM sqlite_master WHERE name='request_keys'").fetchall()
                == []
            )
            assert "replaying" not in {
                row[1] for row in db.execute("PRAGMA table_info(intake_reservations)")
            }
    store.initialize()
    replayed = service(config)
    try:
        assert (
            replayed.enqueue(parent, request_key=key, expected_plan_revision=plan.revision).job_id
            == child.job_id
        )
        assert replayed.load(store.get_job(child.job_id)) is not None
        with closing(sqlite3.connect(database)) as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []
            assert db.execute("SELECT job_id FROM request_keys").fetchall() == [(child.job_id,)]
    finally:
        replayed.store.close()
        store.close()


def test_response_failure_after_real_commit_reuses_durable_receipt(
    client, app, config, monkeypatch
):
    key = str(uuid4())
    register = app.state.store.register

    def commit_then_fail(*args, **kwargs):
        register(*args, **kwargs)
        raise OSError("test-only response lost after commit")

    with monkeypatch.context() as patch:
        patch.setattr(app.state.store, "register", commit_then_fail)
        assert post(client, key).status_code == 500
    jobs = client.get("/v1/jobs").json()["items"]
    assert len(jobs) == 1
    replayed = post(client, key)
    assert replayed.status_code == 202 and replayed.json()["job_id"] == jobs[0]["job_id"]
    assert len(list((config.data_dir / "jobs").iterdir())) == 1


@pytest.mark.parametrize("policy", ["CREATE", "", "invalid", "x" * 17])
def test_invalid_option_releases_key_and_files(client, app, config, policy):
    key = str(uuid4())
    assert post(client, key, policy=policy).status_code in {400, 422}
    assert app.state.store.list_jobs(20, 0) == []
    assert app.state.admission.status()["active_uploads"] == 0
    assert not list((config.data_dir / "uploads").iterdir())
    assert post(client, key).status_code == 202
