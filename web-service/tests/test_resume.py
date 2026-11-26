"""Internal resume integration; every inference/API response is a test double."""

import json
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from uuid import uuid4

import httpx
import pytest
from conftest import StubInspector, wave_bytes
from sqlalchemy import event, text
from test_checkpoints import setup_job, submit
from test_llm import envelope, select, selected_client
from test_local_v1 import profile
from test_media_integration import FFMPEG, FFPROBE
from test_vertex import assessor, vertex_profile, vertex_response, vertex_with_positions

from stt_service.adapters.db.store import SCHEMA_VERSION, Store
from stt_service.adapters.engines.v1 import V1Transcriber
from stt_service.adapters.files import ManagedFiles
from stt_service.application.resume import ResumeService
from stt_service.config import RuntimeConfig
from stt_service.domain.models import ServiceError
from stt_service.worker import Worker, WorkerStorageError


def service(config):
    return ResumeService(config, Store(config.data_dir), ManagedFiles(config.data_dir))


def enqueue(resumer, job_id, **kwargs):
    plan = resumer.preview(job_id)
    return resumer.enqueue(
        job_id,
        request_key=str(uuid4()),
        expected_plan_revision=plan.revision,
        **kwargs,
    )


def failing_second(tmp_path):
    calls = []

    def respond(request):
        calls.append(json.loads(request.content))
        return (
            httpx.Response(200, json=envelope(request)) if len(calls) == 1 else httpx.Response(503)
        )

    config, pipeline = setup_job(tmp_path, respond)
    return config, pipeline, calls


def test_resume_only_missing_batches_uses_original_context_and_keeps_fifo_and_results(tmp_path):
    config, pipeline, calls = failing_second(tmp_path)
    with selected_client(config) as api:
        path = submit(api)
        parent_id = path.rsplit("/", 1)[-1]
        with Worker(config, inspector=StubInspector(), pipeline=pipeline) as worker:
            assert worker.run_once()
        before = api.get(path).json()
        original_txt = api.get(path + "/transcript?format=txt").content
        select(api, "none")
        ahead = api.post("/v1/jobs", files={"file": ("ahead.wav", b"other")}).json()["job_id"]
        resumer = service(config)
        child = enqueue(resumer, parent_id)
        assert child.settings_revision == before["settings_revision"]
        assert child.parent_job_id == child.root_job_id == parent_id
        assert not (config.data_dir / "jobs" / child.job_id / "input.wav").exists()

        def success(request):
            calls.append(json.loads(request.content))
            return httpx.Response(200, json=envelope(request))

        pipeline.risk_providers["ollama"].transport = httpx.MockTransport(success)
        original = pipeline.local.process

        def local(context):
            assert str(context.job_id) == ahead, "A resumed baseline must not run STT"
            return original(context)

        pipeline.local.process = local
        with Worker(config, inspector=StubInspector(), pipeline=pipeline) as worker:
            assert worker.run_once()
            assert api.get(f"/v1/jobs/{ahead}").json()["status"] == "completed"
            assert api.get(f"/v1/jobs/{child.job_id}").json()["status"] == "queued"
            assert worker.run_once()
        job = api.get(f"/v1/jobs/{child.job_id}").json()
        assert job["outcome"] == "success" and job["llm_provider"] == "ollama"
        assert api.get(f"/v1/jobs/{child.job_id}/transcript?format=txt").content == original_txt
        units = job["timings"]["reused_units"]
        assert {(u["stage"], u["unit_id"], u["source_job_id"]) for u in units} == {
            ("local_transcription", "transcript", parent_id),
            ("llm_risk", "ollama-000001", parent_id),
        }
        collection = api.get(f"/v1/jobs/{child.job_id}/segments").json()
        assert collection["llm"]["request_count"] == 2
        assert collection["llm"]["reused_batch_count"] == 1
        payloads = [json.loads(call["messages"][1]["content"]) for call in calls]
        assert [p["segments"][0]["segment_id"] for p in payloads] == ["s0", "s1", "s1", "s2"]
        assert {p["transcript_id"] for p in payloads} == {parent_id}
        assert api.get(path).json() == before
        resumer.store.close()
    with selected_client(config) as api:
        assert api.get(path).json() == before
        assert api.get(f"/v1/jobs/{child.job_id}").json() == job


@pytest.mark.parametrize("same_key", [True, False])
def test_concurrent_resume_requests_create_one_active_child(tmp_path, same_key):
    config, pipeline, _calls = failing_second(tmp_path)
    with selected_client(config) as api:
        parent_id = submit(api).rsplit("/", 1)[-1]
        with Worker(config, inspector=StubInspector(), pipeline=pipeline) as worker:
            worker.run_once()
        resumer = service(config)
        plan = resumer.preview(parent_id)
        keys = [str(uuid4()), str(uuid4())]
        if same_key:
            keys[1] = keys[0]

        def attempt(key):
            try:
                return resumer.enqueue(
                    parent_id, request_key=key, expected_plan_revision=plan.revision
                ).job_id
            except ServiceError as exc:
                return exc.info.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, keys))
        if same_key:
            assert len(set(results)) == 1 and results[0] not in {
                "RESUME_IN_PROGRESS",
                "RESUME_PLAN_CHANGED",
            }
        else:
            assert results.count("RESUME_IN_PROGRESS") == 1
        child_id = next(value for value in results if value != "RESUME_IN_PROGRESS")
        replay = attempt(keys[results.index(child_id)])
        assert replay == child_id
        with pytest.raises(ServiceError) as conflict:
            resumer.enqueue(
                parent_id,
                request_key=keys[results.index(child_id)],
                expected_plan_revision=plan.revision,
                confirm_external_requests=True,
            )
        assert conflict.value.info.code == "IDEMPOTENCY_CONFLICT"
        assert len(api.get("/v1/jobs").json()["items"]) == 2
        resumer.store.close()


def test_repeated_failure_reuses_units_from_each_ancestor(tmp_path):
    config, pipeline, calls = failing_second(tmp_path)
    with selected_client(config) as api:
        root_id = submit(api).rsplit("/", 1)[-1]
        with Worker(config, inspector=StubInspector(), pipeline=pipeline) as worker:
            worker.run_once()
        resumer = service(config)
        child = enqueue(resumer, root_id)
        remaining = []

        def one_more(request):
            remaining.append(request)
            return (
                httpx.Response(200, json=envelope(request))
                if len(remaining) == 1
                else httpx.Response(503)
            )

        pipeline.local.process = lambda _: pytest.fail("No STT on any resumed baseline")
        pipeline.risk_providers["ollama"].transport = httpx.MockTransport(one_more)
        with Worker(config, inspector=StubInspector(), pipeline=pipeline) as worker:
            worker.run_once()
        assert api.get(f"/v1/jobs/{child.job_id}").json()["outcome"] == "partial_success"
        grandchild = enqueue(resumer, child.job_id)
        with pytest.raises(ServiceError) as active:
            resumer.enqueue(root_id, request_key=str(uuid4()), expected_plan_revision="0" * 64)
        assert active.value.info.code == "RESUME_IN_PROGRESS"
        pipeline.risk_providers["ollama"].transport = httpx.MockTransport(
            lambda request: httpx.Response(200, json=envelope(request))
        )
        with Worker(config, inspector=StubInspector(), pipeline=pipeline) as worker:
            worker.run_once()
        job = api.get(f"/v1/jobs/{grandchild.job_id}").json()
        assert job["root_job_id"] == root_id and job["parent_job_id"] == child.job_id
        assert job["outcome"] == "success"
        llm = api.get(f"/v1/jobs/{grandchild.job_id}/segments").json()["llm"]
        assert llm["request_count"] == 1 and llm["reused_batch_count"] == 2
        assert {u["source_job_id"] for u in job["timings"]["reused_units"]} == {
            root_id,
            child.job_id,
        }
        assert len(calls) == len(remaining) == 2
        resumer.store.close()


@pytest.mark.parametrize("damage", ["input", "baseline", "profile", "manifest"])
def test_invalid_resume_artifact_or_configuration_is_rejected_before_enqueue(tmp_path, damage):
    config, pipeline, calls = failing_second(tmp_path)
    with selected_client(config) as api:
        path = submit(api)
        job_id = path.rsplit("/", 1)[-1]
        with Worker(config, inspector=StubInspector(), pipeline=pipeline) as worker:
            worker.run_once()
        resumer = service(config)
        if damage == "input":
            (config.data_dir / "jobs" / job_id / "input.wav").write_bytes(b"modified!")
        elif damage == "baseline":
            row = next(
                row for row in resumer.store.checkpoints(job_id) if row.stage == "local_baseline"
            )
            resumer.files.resolve(job_id, row.relative_path).unlink()
        elif damage == "profile":
            resumer.config = replace(
                config, local_llm=config.local_llm.model_copy(update={"model": "changed"})
            )
        else:
            with resumer.store.engine.begin() as connection:
                connection.execute(
                    text("UPDATE checkpoints SET manifest_json='{}' WHERE stage='local_baseline'")
                )
        with pytest.raises(ServiceError) as rejected:
            resumer.preview(job_id)
        assert rejected.value.info.code == "RESUME_NOT_AVAILABLE"
        assert len(api.get("/v1/jobs").json()["items"]) == 1 and len(calls) == 2
        resumer.store.close()


def test_stale_plan_and_commit_failure_do_not_leave_half_resumed_job(tmp_path):
    config, pipeline, _calls = failing_second(tmp_path)
    with selected_client(config) as api:
        job_id = submit(api).rsplit("/", 1)[-1]
        with Worker(config, inspector=StubInspector(), pipeline=pipeline) as worker:
            worker.run_once()
        resumer = service(config)
        plan = resumer.preview(job_id)

        def fail(_c, _cursor, statement, _params, _context, _many):
            if statement.startswith("INSERT INTO resume_requests"):
                raise OSError("test-only request-key commit failure")

        event.listen(resumer.store.engine, "before_cursor_execute", fail)
        with pytest.raises(OSError):
            resumer.enqueue(job_id, request_key=str(uuid4()), expected_plan_revision=plan.revision)
        event.remove(resumer.store.engine, "before_cursor_execute", fail)
        assert len(api.get("/v1/jobs").json()["items"]) == 1
        with resumer.store.engine.begin() as connection:
            connection.execute(
                text("UPDATE jobs SET error_json=:error WHERE job_id=:id"),
                {
                    "error": '{"code":"TEST_CHANGED","message":"changed","retryable":false}',
                    "id": job_id,
                },
            )
        with pytest.raises(ServiceError) as stale:
            resumer.enqueue(job_id, request_key=str(uuid4()), expected_plan_revision=plan.revision)
        assert stale.value.info.code == "RESUME_PLAN_CHANGED"
        assert len(api.get("/v1/jobs").json()["items"]) == 1
        resumer.store.close()


def test_queued_resume_rechecks_integrity_and_public_entry_requires_contract(tmp_path):
    config, pipeline, calls = failing_second(tmp_path)
    with selected_client(config) as api:
        job_id = submit(api).rsplit("/", 1)[-1]
        with Worker(config, inspector=StubInspector(), pipeline=pipeline) as worker:
            worker.run_once()
        resumer = service(config)
        child = enqueue(resumer, job_id)
        row = next(
            row for row in resumer.store.checkpoints(job_id) if row.stage == "local_baseline"
        )
        resumer.files.resolve(job_id, row.relative_path).unlink()
        with Worker(config, inspector=StubInspector(), pipeline=pipeline) as worker:
            worker.run_once()
        assert api.get(f"/v1/jobs/{child.job_id}").json()["error"]["code"] == "RESUME_NOT_AVAILABLE"
        assert len(calls) == 2
        assert "/v1/jobs/{job_id}/resume" in api.get("/openapi.json").json()["paths"]
        assert api.post(f"/v1/jobs/{job_id}/resume", json={}).status_code == 422
        with pytest.raises(ServiceError) as forbidden:
            resumer.preview(job_id, principal="another-user")
        assert forbidden.value.info.code == "JOB_NOT_FOUND"
        resumer.store.close()


class FailedPublish(ManagedFiles):
    def publish(self, _result):
        raise OSError("test-only publish failure")


@pytest.mark.skipif(not FFMPEG or not FFPROBE, reason="synthetic normalization needs FFmpeg")
def test_stt_resume_retains_local_result_when_discovered_llm_batches_exceed_budget(
    tmp_path, monkeypatch
):
    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        ffmpeg=FFMPEG,
        ffprobe=FFPROBE,
        local_engine=profile(tmp_path, "many"),
        vertex_llm=vertex_profile(batch_size=1, max_requests_per_job=2),
    )
    original = V1Transcriber.transcribe
    calls = []

    def first_failure(self, *args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            raise ServiceError("TRANSCRIPTION_FAILED", "test-only first STT failure")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(V1Transcriber, "transcribe", first_failure)
    with selected_client(config) as api:
        select(api, "vertex_gemini")
        parent_id = api.post("/v1/jobs", files={"file": ("fixture.wav", wave_bytes(1))}).json()[
            "job_id"
        ]
        with Worker(config, inspector=StubInspector()) as worker:
            worker.run_once()
        resumer = service(config)
        child = enqueue(resumer, parent_id, confirm_external_requests=True)
        with Worker(config, inspector=StubInspector()) as worker:
            worker.processor.pipeline.risk_providers["vertex_gemini"] = assessor(
                config.vertex_llm, lambda _: pytest.fail("No external requests beyond budget")
            )
            worker.run_once()
        job = api.get(f"/v1/jobs/{child.job_id}").json()
        assert job["outcome"] == "partial_success"
        assert job["warnings"][0]["error"]["code"] == "LLM_REQUEST_LIMIT"
        assert api.get(f"/v1/jobs/{child.job_id}/transcript").status_code == 200
        assert job["cost"]["actual_external_request_count"] == 0
        resumer.store.close()


def vertex_worker(config, local, respond, files=None):
    worker = Worker(config, inspector=StubInspector(), files=files)
    worker.processor.pipeline.local.process = local
    worker.processor.pipeline.risk_providers["vertex_gemini"] = assessor(config.vertex_llm, respond)
    return worker


@pytest.mark.parametrize("filtered", [False, True])
def test_vertex_resume_confirms_only_missing_requests_and_publish_retry_does_not_rebill(
    tmp_path, filtered
):
    base_config, pipeline, _ = failing_second(tmp_path)
    config = replace(
        base_config, local_llm=None, vertex_llm=vertex_profile(batch_size=1, max_requests_per_job=6)
    )
    calls = []

    def respond(request):
        calls.append(request)
        if len(calls) == 1 and filtered:
            return httpx.Response(200, json=vertex_with_positions(request, [[(0, 1), (0, 999)]]))
        return (
            httpx.Response(503)
            if len(calls) == 2
            else httpx.Response(200, json=vertex_response(request))
        )

    with selected_client(config) as api:
        select(api, "vertex_gemini")
        root_id = api.post("/v1/jobs", files={"file": ("fixture.wav", b"synthetic")}).json()[
            "job_id"
        ]
        with vertex_worker(config, pipeline.local.process, respond) as worker:
            worker.run_once()
        resumer = service(config)
        plan = resumer.preview(root_id)
        assert plan.external_requests_required and plan.max_external_requests == 2
        with pytest.raises(ServiceError) as unconfirmed:
            enqueue(resumer, root_id)
        assert unconfirmed.value.info.code == "EXTERNAL_CONFIRMATION_REQUIRED"
        child = enqueue(resumer, root_id, confirm_external_requests=True)
        with vertex_worker(
            config,
            lambda _: pytest.fail("Do not rerun STT"),
            respond,
            FailedPublish(config.data_dir),
        ) as worker:
            with pytest.raises(WorkerStorageError):
                worker.run_once()
        child_state = api.get(f"/v1/jobs/{child.job_id}").json()
        assert len(calls) == 4 and len(child_state["cost"]["llm_usage"]["requests"]) == 2
        saved = resumer.preview(child.job_id)
        assert saved.from_stage == "result_save" and not saved.external_requests_required
        grandchild = enqueue(resumer, child.job_id)
        with vertex_worker(
            config,
            lambda _: pytest.fail("Do not rerun STT"),
            lambda _: pytest.fail("Do not repeat external requests"),
        ) as worker:
            worker.run_once()
        final = api.get(f"/v1/jobs/{grandchild.job_id}").json()
        assert final["outcome"] == ("partial_success" if filtered else "success")
        assert final["cost"]["actual_external_request_count"] == 0
        assert api.get(f"/v1/jobs/{child.job_id}").json() == child_state
        llm = api.get(f"/v1/jobs/{grandchild.job_id}/segments").json()["llm"]
        assert llm["request_count"] == 0 and llm["reused_batch_count"] == 3
        if filtered:
            assert llm["position_filter"]["segments"][0]["reasons"] == [
                {"code": "offset_out_of_bounds", "count": 1}
            ]
            next_plan = api.get(f"/v1/jobs/{grandchild.job_id}/resume-plan").json()
            assert not next_plan["available"] and "잘못된 Gemini 위치만" in next_plan["reason"]
        else:
            assert llm["position_filter"] is None
        assert len(calls) == 4
        assert resumer._history(resumer.store.resume_state(grandchild.job_id)) == 4
        resumer.store.close()


def test_vertex_resume_cannot_reset_lineage_request_limit(tmp_path):
    base_config, pipeline, _ = failing_second(tmp_path)
    config = replace(
        base_config, local_llm=None, vertex_llm=vertex_profile(batch_size=1, max_requests_per_job=3)
    )
    calls = []

    def respond(request):
        calls.append(request)
        return (
            httpx.Response(200, json=vertex_response(request))
            if len(calls) == 1
            else httpx.Response(503)
        )

    with selected_client(config) as api:
        select(api, "vertex_gemini")
        job_id = api.post("/v1/jobs", files={"file": ("fixture.wav", b"synthetic")}).json()[
            "job_id"
        ]
        with vertex_worker(config, pipeline.local.process, respond) as worker:
            worker.run_once()
        resumer = service(config)
        with pytest.raises(ServiceError, match="한도"):
            resumer.preview(job_id)
        assert len(calls) == 2
        resumer.store.close()


@pytest.mark.skipif(not FFMPEG or not FFPROBE, reason="synthetic normalization needs FFmpeg")
def test_stt_resume_reuses_wav_without_running_normalizer(tmp_path, monkeypatch):
    config = RuntimeConfig(
        data_dir=tmp_path / "data", ffmpeg=FFMPEG, ffprobe=FFPROBE, local_engine=profile(tmp_path)
    )
    original = V1Transcriber.transcribe
    calls = []

    def first_failure(self, *args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            raise ServiceError("TRANSCRIPTION_FAILED", "test-only first STT failure")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(V1Transcriber, "transcribe", first_failure)
    with selected_client(config) as api:
        select(api, "none")
        job_id = api.post("/v1/jobs", files={"file": ("fixture.wav", wave_bytes())}).json()[
            "job_id"
        ]
        with Worker(config, inspector=StubInspector()) as worker:
            worker.run_once()
        resumer = service(config)
        assert resumer.preview(job_id).from_stage == "local_transcription"
        child = enqueue(resumer, job_id)
        monkeypatch.setattr(
            "stt_service.adapters.engines.local.exchange",
            lambda *_args, **_kwargs: pytest.fail("Normalization must not repeat"),
        )
        with Worker(config, inspector=StubInspector()) as worker:
            worker.run_once()
        job = api.get(f"/v1/jobs/{child.job_id}").json()
        assert job["outcome"] == "success" and len(calls) == 2
        assert job["timings"]["reused_units"][0]["stage"] == "audio_normalization"
        resumer.store.close()


@pytest.mark.parametrize("changed", ["checkpoints", "request_count", "confirmation"])
def test_modified_execution_plan_fails_closed_before_any_model_request(tmp_path, changed):
    base, pipeline, _ = failing_second(tmp_path)
    config = replace(
        base, local_llm=None, vertex_llm=vertex_profile(batch_size=1, max_requests_per_job=8)
    )
    calls = []

    def respond(request):
        calls.append(request)
        return (
            httpx.Response(200, json=vertex_response(request))
            if len(calls) == 1
            else httpx.Response(503)
        )

    with selected_client(config) as api:
        select(api, "vertex_gemini")
        parent_id = api.post("/v1/jobs", files={"file": ("fixture.wav", b"synthetic")}).json()[
            "job_id"
        ]
        with vertex_worker(config, pipeline.local.process, respond) as worker:
            worker.run_once()
        resumer = service(config)
        child = enqueue(resumer, parent_id, confirm_external_requests=True)
        plan = json.loads(child.resume_plan_json)
        if changed == "checkpoints":
            plan["checkpoints"] = []
        elif changed == "request_count":
            plan["max_external_requests"] += 1
        else:
            plan["external_confirmed"] = False
        with resumer.store.engine.begin() as connection:
            connection.execute(
                text("UPDATE jobs SET resume_plan_json=:plan WHERE job_id=:id"),
                {"plan": json.dumps(plan), "id": child.job_id},
            )
        with vertex_worker(
            config,
            lambda _: pytest.fail("No STT on invalid plan"),
            lambda _: pytest.fail("No external call on invalid plan"),
        ) as worker:
            worker.run_once()
        assert api.get(f"/v1/jobs/{child.job_id}").json()["error"]["code"] == "RESUME_NOT_AVAILABLE"
        assert len(calls) == 2
        resumer.store.close()


def test_prepared_external_request_remains_in_lineage_budget_after_interruption(tmp_path):
    base, pipeline, _ = failing_second(tmp_path)
    config = replace(
        base, local_llm=None, vertex_llm=vertex_profile(batch_size=1, max_requests_per_job=3)
    )
    calls = []

    def crash(request):
        calls.append(request)
        raise SystemExit("test-only lost response after preparation")

    with selected_client(config) as api:
        select(api, "vertex_gemini")
        parent_id = api.post("/v1/jobs", files={"file": ("fixture.wav", b"synthetic")}).json()[
            "job_id"
        ]
        with vertex_worker(config, pipeline.local.process, crash) as worker:
            with pytest.raises(SystemExit):
                worker.run_once()
        with vertex_worker(config, pipeline.local.process, crash) as worker:
            assert not worker.run_once()
        original = api.get(f"/v1/jobs/{parent_id}").json()
        assert original["cost"]["actual_external_request_count"] is None
        resumer = service(config)
        with pytest.raises(ServiceError, match="한도"):
            resumer.preview(parent_id)
        assert len(calls) == 1
        assert api.get(f"/v1/jobs/{parent_id}").json() == original
        resumer.store.close()


@pytest.mark.parametrize("rollback", [False, True])
def test_v5_migration_preserves_artifacts_and_can_enqueue_referenced_input(config, rollback):
    with selected_client(config) as api:
        success_path = api.post("/v1/jobs", files={"file": ("first.wav", b"first")}).headers[
            "location"
        ]
        with Worker(config, inspector=StubInspector()) as worker:
            worker.run_once()
        original_txt = api.get(success_path + "/transcript?format=txt").content
        parent_id = api.post("/v1/jobs", files={"file": ("second.wav", b"second")}).json()["job_id"]
        with Worker(
            config, inspector=StubInspector(), files=FailedPublish(config.data_dir)
        ) as worker:
            with pytest.raises(WorkerStorageError):
                worker.run_once()
    database = config.data_dir / "service.sqlite3"
    # Synthetic fixture only: reconstruct exact v5 columns/constraints from metadata.
    with closing(sqlite3.connect(database)) as db:
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("DROP TABLE resume_requests")
        for table, removed in (
            ("jobs", {"parent_job_id", "root_job_id", "resume_plan_json"}),
            ("job_files", {"source_job_id"}),
        ):
            sql = db.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
            inner = sql[sql.index("(") + 1 : sql.rindex(")")]
            parts = re.split(r",\s*\n", inner)
            parts = [
                part
                for part in parts
                if not any(
                    part.strip().startswith(name + " ")
                    or part.strip().startswith(f"FOREIGN KEY({name})")
                    for name in removed
                )
            ]
            db.execute(f"CREATE TABLE legacy_{table} (" + ",\n".join(parts) + ")")
            columns = [
                row[1] for row in db.execute(f"PRAGMA table_info({table})") if row[1] not in removed
            ]
            names = ",".join(columns)
            db.execute(f"INSERT INTO legacy_{table} ({names}) SELECT {names} FROM {table}")
            db.execute(f"DROP TABLE {table}")
            db.execute(f"ALTER TABLE legacy_{table} RENAME TO {table}")
        db.execute("PRAGMA user_version=5")
        db.commit()
    store = Store(config.data_dir)

    def fail(_c, _cur, statement, _params, _context, _many):
        if statement.startswith("PRAGMA user_version="):
            raise OSError("test-only schema version write failure")

    if rollback:
        event.listen(store.engine, "after_cursor_execute", fail)
        with pytest.raises(OSError):
            store.initialize()
        event.remove(store.engine, "after_cursor_execute", fail)
        with closing(sqlite3.connect(database)) as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == 5
            assert "parent_job_id" not in {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
            assert not db.execute(
                "SELECT name FROM sqlite_master WHERE name='resume_requests'"
            ).fetchall()
    store.initialize()
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    with selected_client(config) as api:
        assert api.get(success_path + "/transcript?format=txt").content == original_txt
        resumer = ResumeService(config, store, ManagedFiles(config.data_dir))
        child = enqueue(resumer, parent_id)
        with Worker(config, inspector=StubInspector()) as worker:
            worker.processor.pipeline.process = lambda _: pytest.fail(
                "Only publish the saved candidate"
            )
            worker.run_once()
        assert api.get(f"/v1/jobs/{child.job_id}").json()["outcome"] == "success"
        assert api.get(success_path + "/transcript?format=txt").content == original_txt
    store.close()
