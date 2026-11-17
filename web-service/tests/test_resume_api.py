"""Public resume plans and consent; all models and Vertex responses are doubles."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from uuid import uuid4

import httpx
import pytest
from conftest import StubInspector
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_llm import select, selected_client
from test_resume import FailedPublish, failing_second, vertex_worker
from test_vertex import vertex_profile, vertex_response

from stt_service.main import create_app
from stt_service.worker import Worker, WorkerStorageError


def failed_save(api, config):
    path = api.post("/v1/jobs", files={"file": ("fixture.wav", b"synthetic")}).headers["location"]
    with Worker(config, inspector=StubInspector(), files=FailedPublish(config.data_dir)) as worker:
        with pytest.raises(WorkerStorageError):
            worker.run_once()
    return path


def resume(api, path, plan, key=None, consent=False, **extra):
    return api.post(
        path + "/resume",
        headers={"Idempotency-Key": key or str(uuid4())},
        json={
            "expected_plan_revision": plan["plan_revision"],
            "confirm_external_requests": consent,
            **extra,
        },
    )


def test_public_plan_and_receipt_replay_after_completion_preserve_parent(client, config):
    path = failed_save(client, config)
    before = client.get(path).json()
    plan = client.get(path + "/resume-plan").json()
    assert plan["available"] and plan["from_stage"] == "result_save"
    assert not plan["external_requests_required"] and plan["estimated_extra_cost"] is None
    assert [x["stage"] for x in plan["reused_units"]] == ["final_candidate"]
    assert [x["stage"] for x in plan["execute_units"]] == ["result_save"]
    text_value = str(plan)
    assert str(config.data_dir) not in text_value
    assert all(
        word not in text_value
        for word in ("relative_path", "manifest_json", "settings_snapshot", "sha256")
    )
    key = str(uuid4())
    accepted = resume(client, path, plan, key)
    assert accepted.status_code == 202
    assert accepted.json()["parent_job_id"] == before["job_id"]
    assert accepted.json()["root_job_id"] == before["root_job_id"]
    assert "idempotency-replayed" not in accepted.headers
    child = client.get(accepted.headers["location"]).json()
    assert child["parent_job_id"] == before["job_id"]
    assert child["queue_sequence"] > before["queue_sequence"]
    repeated = resume(client, path, plan, key)
    assert (
        repeated.content == accepted.content and repeated.headers["idempotency-replayed"] == "true"
    )
    with Worker(config, inspector=StubInspector()) as worker:
        worker.processor.pipeline.process = lambda _: pytest.fail(
            "Only saved results should publish"
        )
        worker.run_once()
    assert client.get(accepted.headers["location"]).json()["outcome"] == "success"
    assert resume(client, path, plan, key).content == accepted.content
    assert client.get(path).json() == before


def test_active_resume_is_returned_without_new_child(client, config):
    path = failed_save(client, config)
    plan = client.get(path + "/resume-plan").json()
    first = resume(client, path, plan)
    blocked = resume(client, path, plan)
    assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "RESUME_IN_PROGRESS"
    assert blocked.json()["existing_job_id"] == first.json()["job_id"]
    current = client.get(path + "/resume-plan").json()
    assert not current["available"] and current["existing_job_id"] == first.json()["job_id"]
    assert len(client.get("/v1/jobs").json()["items"]) == 2


@pytest.mark.parametrize("same_key", [True, False])
def test_concurrent_public_resume_preserves_one_child_and_replay_header(
    client, app, config, monkeypatch, same_key
):
    path = failed_save(client, config)
    plan = client.get(path + "/resume-plan").json()
    barrier = Barrier(2)
    preview = app.state.resumer.preview

    def synchronized(*args, **kwargs):
        value = preview(*args, **kwargs)
        barrier.wait(timeout=5)
        return value

    monkeypatch.setattr(app.state.resumer, "preview", synchronized)
    key = str(uuid4())
    with ThreadPoolExecutor(2) as pool:
        results = list(
            pool.map(
                lambda _: resume(client, path, plan, key if same_key else str(uuid4())), range(2)
            )
        )
    assert len(client.get("/v1/jobs").json()["items"]) == 2
    if same_key:
        assert all(result.status_code == 202 for result in results)
        assert results[0].content == results[1].content
        assert sorted(
            result.headers.get("idempotency-replayed", "false") for result in results
        ) == ["false", "true"]
    else:
        assert sorted(result.status_code for result in results) == [202, 409]
        rejected = next(result for result in results if result.status_code == 409)
        accepted = next(result for result in results if result.status_code == 202)
        assert rejected.json()["existing_job_id"] == accepted.json()["job_id"]


@pytest.mark.parametrize("change", ["confirmation", "plan"])
def test_same_resume_key_different_options_conflicts(client, config, change):
    path = failed_save(client, config)
    plan = client.get(path + "/resume-plan").json()
    key = str(uuid4())
    assert resume(client, path, plan, key).status_code == 202
    changed = dict(plan, plan_revision="f" * 64) if change == "plan" else plan
    response = resume(client, path, changed, key, consent=change == "confirmation")
    assert (
        response.status_code == 409 and response.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    )


def test_changed_plan_requires_read_and_new_confirmation(client, app, config):
    path = failed_save(client, config)
    plan = client.get(path + "/resume-plan").json()
    with app.state.store.engine.begin() as connection:
        connection.execute(
            text("UPDATE jobs SET error_json=:error WHERE job_id=:id"),
            {
                "error": '{"code":"TEST","message":"changed","retryable":false}',
                "id": path.rsplit("/", 1)[-1],
            },
        )
    response = resume(client, path, plan)
    assert response.status_code == 409 and response.json()["error"]["code"] == "RESUME_PLAN_CHANGED"
    assert len(client.get("/v1/jobs").json()["items"]) == 1
    updated = client.get(path + "/resume-plan").json()
    assert updated["plan_revision"] != plan["plan_revision"]


@pytest.mark.parametrize("state", ["queued", "success", "cancelled", "unsupported_failure"])
def test_non_resumable_state_returns_reason_without_action(client, config, state):
    path = client.post("/v1/jobs", files={"file": ("fixture.wav", b"synthetic")}).headers[
        "location"
    ]
    if state == "cancelled":
        client.post(path + "/cancel")
    elif state in {"success", "unsupported_failure"}:
        from stt_service.adapters.engines.mock import MockPipeline

        with Worker(
            config,
            inspector=StubInspector(),
            pipeline=MockPipeline(
                fail_stage="transcribe" if state == "unsupported_failure" else None
            ),
        ) as worker:
            worker.run_once()
    response = client.get(path + "/resume-plan")
    assert response.status_code == 200
    assert not response.json()["available"] and response.json()["reason"]
    assert not response.json()["reused_units"]


def test_resume_requires_key_strict_options_and_no_client_plan_override(client, config):
    path = failed_save(client, config)
    plan = client.get(path + "/resume-plan").json()
    assert (
        client.post(
            path + "/resume", json={"expected_plan_revision": plan["plan_revision"]}
        ).status_code
        == 422
    )
    assert resume(client, path, plan, consent="true").status_code == 422
    assert resume(client, path, plan, checkpoints=[]).status_code == 422
    assert client.get(f"/v1/jobs/{uuid4()}/resume-plan").status_code == 404
    assert len(client.get("/v1/jobs").json()["items"]) == 1


def test_resume_uses_common_queue_limit_and_replays_at_full_queue(client, config):
    path = failed_save(client, config)
    plan = client.get(path + "/resume-plan").json()
    ahead = client.post("/v1/jobs", files={"file": ("other.wav", b"other")}).headers["location"]
    with TestClient(
        create_app(replace(config, max_pending_jobs=1), StubInspector()),
        base_url="http://127.0.0.1",
    ) as limited:
        key = str(uuid4())
        assert resume(limited, path, plan, key).json()["error"]["code"] == "QUEUE_FULL"
        limited.post(ahead + "/cancel")
        first = resume(limited, path, plan, key)
        assert first.status_code == 202
        assert resume(limited, path, plan, key).content == first.content


def test_vertex_scope_consent_and_only_missing_batches_execute(tmp_path):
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
        path = api.post("/v1/jobs", files={"file": ("fixture.wav", b"synthetic")}).headers[
            "location"
        ]
        with vertex_worker(config, pipeline.local.process, respond) as worker:
            worker.run_once()
        original = api.get(path).json()
        txt = api.get(path + "/transcript?format=txt").content
        plan = api.get(path + "/resume-plan").json()
        assert len(calls) == 2
        assert plan["available"] and plan["external_requests_required"]
        assert plan["max_external_requests"] == 2 and plan["external_text_chars"] > 0
        assert plan["external_segment_ids"] == ["s1", "s2"]
        assert plan["external_history_count"] == 2
        rejected = resume(api, path, plan)
        assert (
            rejected.status_code == 409
            and rejected.json()["error"]["code"] == "EXTERNAL_CONFIRMATION_REQUIRED"
        )
        assert len(api.get("/v1/jobs").json()["items"]) == 1 and len(calls) == 2
        accepted = resume(api, path, plan, consent=True)
        assert accepted.status_code == 202

        def second(request):
            calls.append(request)
            return httpx.Response(200, json=vertex_response(request))

        with vertex_worker(config, lambda _: pytest.fail("STT must be reused"), second) as worker:
            worker.run_once()
        assert len(calls) == 4
        assert api.get(accepted.headers["location"]).json()["outcome"] == "success"
        assert api.get(path).json() == original
        assert api.get(path + "/transcript?format=txt").content == txt
