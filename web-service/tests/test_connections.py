"""Provider management with fake secrets, synthetic media and HTTP doubles only."""

import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import requests
from conftest import StubInspector
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, select
from test_llm import baseline
from test_local_v1 import profile

from stt_service.adapters.adc_binding import BoundAdcHeaders, capture_adc
from stt_service.adapters.db.models import ConnectionProbeRow, ConnectionVersionRow
from stt_service.adapters.db.store import SCHEMA_VERSION, Store
from stt_service.config import RuntimeConfig
from stt_service.domain.connections import VersionAction
from stt_service.domain.llm import VertexRiskConfig
from stt_service.domain.models import ServiceError, utc_now
from stt_service.main import create_app
from stt_service.worker import Worker

ROOT = Path(__file__).resolve().parents[1]
BASE = "/v1/admin/connections"
KEY = "TEST_ONLY_KEY_abcdefghijklmnopqrstuvwxyz"
URL = "https://clovaspeech-gw.ncloud.com/external/v1/12345/TEST_ONLY_INVOKE_PATH_1234"


def admin(client):
    response = client.get(BASE + "/session")
    assert response.status_code == 200 and "HttpOnly" in response.headers["set-cookie"]
    client.headers.update(
        {"X-STT-CSRF": response.json()["csrf_token"], "Origin": str(client.base_url).rstrip("/")}
    )
    return client


def vertex_config(**changes):
    return dict(
        auth_mode="api_key",
        project_id=None,
        location="global",
        model="gemini-TEST".lower(),
        max_requests_per_job=8,
        max_output_tokens=2048,
        allow_text_export=True,
        **changes,
    )


def row(response, provider="vertex_gemini"):
    assert response.status_code == 200, response.text
    return next(item for item in response.json()["connections"] if item["provider"] == provider)


def save(client, *, provider="vertex_gemini", revision=0, key=KEY, config=None, **extra):
    return client.post(
        f"{BASE}/{provider}",
        json=dict(
            expected_revision=revision,
            config=config
            or (
                vertex_config()
                if provider == "vertex_gemini"
                else dict(language="ko-KR", allow_audio_export=True)
            ),
            secret=key,
            **extra,
        ),
    )


def publish(client, value, provider="vertex_gemini"):
    return row(
        client.post(
            f"{BASE}/{provider}/{value['draft_version']}/publish",
            json={"expected_revision": value["revision"]},
        ),
        provider,
    )


def probe(client, identifier, key=None, provider="vertex_gemini", **consent):
    return client.post(
        f"{BASE}/{provider}/{identifier}/probe",
        headers={"Idempotency-Key": key or str(uuid4())},
        json={"confirm_export": True, "confirm_cost": True, **consent},
    )


def test_management_requires_bound_session_origin_csrf_and_no_store(client):
    rejected = save(client)
    assert rejected.status_code == 403 and rejected.headers["cache-control"] == "no-store"
    admin(client)
    bad = save(client, config={"bad": KEY})
    assert bad.status_code == 422 and KEY not in bad.text
    cross = client.post(
        BASE + "/vertex_gemini", headers={"Origin": "http://other.invalid"}, json={"secret": KEY}
    )
    assert cross.status_code == 422 and cross.headers["cache-control"] == "no-store"
    assert client.get(BASE, headers={"X-STT-CSRF": "wrong"}).status_code == 403
    oversized = client.post(BASE + "/vertex_gemini", content=b"x" * 32769)
    assert oversized.status_code == 413
    assert client.get(BASE).headers["cache-control"] == "no-store"


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI")
def test_real_dpapi_save_is_write_only_and_rotation_is_versioned(client, app, config):
    admin(client)
    first_response = save(client)
    first = row(first_response)
    assert KEY not in first_response.text and "secret_blob" not in first_response.text
    identifier = first["draft_version"]
    with Session(app.state.store.engine) as session:
        stored = session.get(ConnectionVersionRow, identifier)
        assert KEY.encode() not in stored.secret_blob
        assert KEY not in repr(stored)
    assert app.state.connections.resolve_vertex(identifier)[1]("unused", None) == {
        "x-goog-api-key": KEY
    }
    assert client.post(f"{BASE}/vertex_gemini/{identifier}/check").json()["state"] == "local_ready"
    applied = publish(client, first)
    second = row(save(client, revision=applied["revision"], key=KEY + "_NEW"))
    assert second["active_version"] == identifier and second["draft_version"] != identifier
    assert len(second["versions"]) == 2
    assert save(client, revision=0).status_code == 409
    for path in config.data_dir.glob("service.sqlite3*"):
        assert KEY.encode() not in path.read_bytes()


@pytest.mark.parametrize(
    "bad",
    [
        "http://clovaspeech-gw.ncloud.com/external/v1/1/abcdefghijklmnop",
        "https://evil.invalid/external/v1/1/abcdefghijklmnop",
        "https://clovaspeech-gw.ncloud.com.evil.invalid/external/v1/1/abcdefghijklmnop",
        "https://clovaspeech-gw.ncloud.com@evil.invalid/external/v1/1/abcdefghijklmnop",
        "https://clovaspeech-gw.ncloud.com:443/external/v1/1/abcdefghijklmnop",
        URL + "?key=x",
        URL + "/recognizer/upload",
        "https://127.0.0.1/external/v1/1/abcdefghijklmnop",
    ],
)
def test_clova_rejects_arbitrary_or_ambiguous_destinations(client, bad):
    admin(client)
    response = save(client, provider="clova", invoke_url=bad)
    assert response.status_code == 422 and bad not in response.text and KEY not in response.text


def test_profile_validation_and_legacy_adc_fingerprint_stay_compatible(client):
    admin(client)
    invalid = vertex_config()
    invalid.update(project_id="test-project")
    assert save(client, config=invalid).status_code == 422
    old = dict(
        project_id="test-project",
        model="gemini-test",
        max_requests_per_job=8,
        max_output_tokens=2048,
    )
    profile_value = VertexRiskConfig(**old)
    # Frozen from the pre-audio ADC profile at afad99d; new model fields must not change it.
    expected = "df59e83dd62522cbadf172dce312a93e5aec54564162d01088114af924981d93"
    assert profile_value.fingerprint == expected
    assert (
        VertexRiskConfig(
            **old,
            allow_job_audio_export=True,
            audio_max_requests_per_job=4,
            audio_max_hedge_calls=1,
        ).fingerprint
        == expected
    )


def test_adc_check_is_local_and_account_source_change_is_not_inherited(
    client, app, tmp_path, monkeypatch
):
    target = tmp_path / "adc.json"
    target.write_text(
        json.dumps(
            dict(
                type="authorized_user",
                client_id="TEST_CLIENT",
                client_secret="TEST_SECRET",
                refresh_token="TEST_REFRESH",
                quota_project_id="test-project",
            )
        )
    )
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(target))
    admin(client)
    profile_value = vertex_config()
    profile_value.update(auth_mode="adc", project_id="test-project")
    value = row(save(client, key=None, config=profile_value))
    identifier = value["draft_version"]
    assert client.post(f"{BASE}/vertex_gemini/{identifier}/check").json()["state"] == "local_ready"
    original = capture_adc()
    data = json.loads(target.read_text())
    data.update(token="REFRESHED_ACCESS", expiry="tomorrow")
    target.write_text(json.dumps(data))
    assert BoundAdcHeaders(original).check()["token"] == "REFRESHED_ACCESS"
    data["refresh_token"] = "OTHER_ACCOUNT_OR_REAUTH"
    target.write_text(json.dumps(data))
    check = client.post(f"{BASE}/vertex_gemini/{identifier}/check")
    assert check.json()["state"] == "error"
    assert (
        client.post(
            f"{BASE}/vertex_gemini/{identifier}/publish",
            json={"expected_revision": value["revision"]},
        ).status_code
        == 503
    )
    assert str(target) not in client.get(BASE).text
    with pytest.raises(ServiceError):
        app.state.connections.resolve_vertex(identifier)


def test_adc_missing_can_register_but_never_pretends_to_be_ready(client, tmp_path, monkeypatch):
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(tmp_path / "missing"))
    admin(client)
    value = vertex_config()
    value.update(auth_mode="adc", project_id="test-project")
    connection = row(save(client, key=None, config=value))
    assert (
        client.post(f"{BASE}/vertex_gemini/{connection['draft_version']}/check").json()["state"]
        == "error"
    )


def test_legacy_file_configuration_survives_draft_registration(tmp_path):
    original = VertexRiskConfig(
        project_id="test-project",
        model="gemini-old",
        allow_text_export=True,
        max_requests_per_job=8,
        max_output_tokens=2048,
    )
    config = RuntimeConfig(
        data_dir=tmp_path / "data", local_engine=profile(tmp_path), vertex_llm=original
    )
    app = create_app(config, StubInspector())
    with TestClient(app, base_url="http://127.0.0.1") as client:
        admin(client)
        draft = row(save(client))
        assert (
            client.get("/v1/admin/settings").json()["llm_models"]["vertex_gemini"] == "gemini-old"
        )
        assert (
            client.patch(
                "/v1/admin/settings",
                json={
                    "expected_revision": 1,
                    "local_stt_provider": "v1",
                    "llm_provider": "vertex_gemini",
                },
            ).status_code
            == 200
        )
        identifier = client.post("/v1/jobs", files={"file": ("old.wav", b"synthetic")}).json()[
            "job_id"
        ]
        job = app.state.store.get_job(identifier)
        assert json.loads(job.settings_snapshot_json)["vertex_connection_version"] is None
        assert (
            json.loads(job.settings_snapshot_json)["llm_profile_revision"] == original.fingerprint
        )
        publish(client, draft)
        newer = client.post("/v1/jobs", files={"file": ("new.wav", b"synthetic")}).json()["job_id"]
        assert newer != identifier
        assert (
            json.loads(app.state.store.get_job(newer).settings_snapshot_json)[
                "vertex_connection_version"
            ]
            == draft["draft_version"]
        )


def test_prepared_probe_is_never_automatically_reissued(client, app):
    admin(client)
    identifier = row(save(client))["draft_version"]
    key = str(uuid4())
    with Session(app.state.store.engine) as session:
        session.add(
            ConnectionProbeRow(
                provider="vertex_gemini",
                version_id=identifier,
                request_key=key,
                created_at=utc_now(),
            )
        )
        session.commit()
    app.state.connections.transport = httpx.MockTransport(
        lambda _: pytest.fail("Prepared/unknown calls must never auto retry")
    )
    response = probe(client, identifier, key)
    assert response.status_code == 200 and response.json()["state"] == "prepared"


def test_adc_uses_pinned_grant_not_cached_file_token_and_auth_http_is_bounded(
    tmp_path, monkeypatch
):
    target = tmp_path / "adc.json"
    target.write_text(
        json.dumps(
            dict(
                type="authorized_user",
                client_id="TEST_CLIENT",
                client_secret="TEST_SECRET",
                refresh_token="PINNED_GRANT",
                token="OTHER_ACCOUNT_TOKEN",
                expiry="2099-01-01T00:00:00Z",
            )
        )
    )
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(target))
    loaded, sent = [], []

    class Credentials:
        def before_request(self, request, _method, _url, headers):
            request("https://oauth2.googleapis.com/token", method="POST", body=b"synthetic grant")
            headers["authorization"] = "Bearer TEST_ONLY"

    def load(value, **kwargs):
        loaded.append(value)
        assert "token" not in value and "expiry" not in value
        assert value["refresh_token"] == "PINNED_GRANT"
        return Credentials(), None

    def send(session, request, **kwargs):
        sent.append(request)
        assert (
            not session.trust_env and kwargs["allow_redirects"] is False and kwargs["timeout"] == 15
        )
        response = requests.Response()
        response.status_code = 302
        response._content = b"{}"
        return response

    monkeypatch.setattr(
        "stt_service.adapters.adc_binding.google.auth.load_credentials_from_dict", load
    )
    monkeypatch.setattr(requests.Session, "send", send)
    binding = BoundAdcHeaders(capture_adc())
    assert (
        binding("https://aiplatform.googleapis.com/", "test-project")["authorization"]
        == "Bearer TEST_ONLY"
    )
    binding("https://aiplatform.googleapis.com/", "test-project")
    assert len(loaded) == 1 and len(sent) == 2


@pytest.mark.parametrize("outcome", ["success", "auth", "limit", "redirect", "lost"])
def test_probe_has_explicit_consent_one_attempt_and_sanitized_response(client, app, outcome):
    admin(client)
    identifier = row(save(client))["draft_version"]
    calls = []

    def respond(request):
        calls.append(request)
        assert (
            str(request.url)
            == "https://aiplatform.googleapis.com/v1/publishers/google/models/gemini-test:generateContent"
        )
        assert request.headers["x-goog-api-key"] == KEY and "authorization" not in request.headers
        assert KEY not in str(request.url)
        gen_cfg = json.loads(request.content)["generationConfig"]
        assert gen_cfg["maxOutputTokens"] == 32
        assert gen_cfg["thinkingConfig"] == {"thinkingBudget": 0}
        with Session(app.state.store.engine) as session:
            assert session.exec(select(ConnectionProbeRow)).one().state == "prepared"
        if outcome == "lost":
            raise httpx.ReadTimeout("do not expose " + KEY)
        status = {"auth": 403, "limit": 429, "redirect": 302}.get(outcome, 200)
        return httpx.Response(
            status,
            headers={"Location": "https://evil.invalid/"},
            json={
                "candidates": [{"content": {"parts": [{"text": KEY}]}}],
                "usageMetadata": {"totalTokenCount": 9},
                "error": {"message": KEY},
            },
        )

    app.state.connections.transport = httpx.MockTransport(respond)
    assert probe(client, identifier, confirm_cost=False).status_code == 409
    assert not calls
    key = str(uuid4())
    first = probe(client, identifier, key)
    assert first.status_code == 200
    assert first.json()["state"] == (
        "response_received"
        if outcome == "success"
        else "unknown"
        if outcome == "lost"
        else "failed"
    )
    assert KEY not in first.text and len(calls) == 1
    assert probe(client, identifier, key).json() == first.json() and len(calls) == 1


def test_clova_probe_is_synthetic_and_does_not_enable_normal_stt(client, app):
    admin(client)
    identifier = row(save(client, provider="clova", invoke_url=URL), "clova")["draft_version"]
    calls = []

    def respond(request):
        calls.append(request)
        assert str(request.url) == URL + "/recognizer/upload"
        assert request.headers["X-CLOVASPEECH-API-KEY"] == KEY
        body = request.read()
        assert b"RIFF" in body and b'"completion": "sync"' in body
        assert b'"diarization": {"enable": false}' in body
        return httpx.Response(
            200,
            json={
                "result": "COMPLETED",
                "text": "synthetic",
                "segments": [{"start": 0, "end": 1000, "text": "synthetic"}],
            },
        )

    app.state.connections.transport = httpx.MockTransport(respond)
    result = probe(client, identifier, provider="clova")
    assert result.json()["report"]["sent_audio_ms"] == 1000 and len(calls) == 1
    assert URL not in client.get(BASE).text
    assert (
        "clova" not in client.get("/v1/admin/settings").json()["supported_providers"]["cloud_stt"]
    )


@pytest.mark.skipif(os.name != "nt", reason="DPAPI across worker processes")
def test_rotated_versions_are_frozen_and_used_by_separate_worker(tmp_path):
    config = RuntimeConfig(data_dir=tmp_path / "data", local_engine=profile(tmp_path))
    app = create_app(config, StubInspector())
    with TestClient(app, base_url="http://127.0.0.1") as client:
        admin(client)
        first = publish(client, row(save(client)))
        selected = client.patch(
            "/v1/admin/settings",
            json={
                "expected_revision": 1,
                "local_stt_provider": "v1",
                "llm_provider": "vertex_gemini",
            },
        )
        assert selected.status_code == 200
        one = client.post("/v1/jobs", files={"file": ("one.wav", b"synthetic")}).json()["job_id"]
        second = publish(client, row(save(client, revision=first["revision"], key=KEY + "_SECOND")))
        two = client.post("/v1/jobs", files={"file": ("two.wav", b"synthetic")}).json()["job_id"]
        old = first["active_version"]
        denied = client.post(
            f"{BASE}/vertex_gemini/{old}/revoke",
            json={"expected_revision": second["revision"], "confirm_invalidate_resume": True},
        )
        assert denied.status_code == 409
        stopped = row(
            client.post(
                f"{BASE}/vertex_gemini/disable", json={"expected_revision": second["revision"]}
            )
        )
        assert client.get("/v1/admin/settings").json()["llm_provider"] == "none"
        engine = tmp_path / "engine.json"
        engine.write_text(config.local_engine.model_dump_json())
        script = tmp_path / "worker.py"
        script.write_text(
            """import json,sys
from pathlib import Path
import httpx
sys.path.insert(0,sys.argv[2])
from conftest import StubInspector
from test_llm import baseline
from stt_service.config import RuntimeConfig
from stt_service.domain.local_engine import V1EngineConfig
from stt_service.worker import Worker
config=RuntimeConfig(data_dir=Path(sys.argv[1]),local_engine=V1EngineConfig.model_validate_json(Path(sys.argv[3]).read_bytes()))
seen=[]
def respond(request):
 key=request.headers['x-goog-api-key']
 seen.append('second' if key.endswith('_SECOND') else 'first')
 data=json.loads(json.loads(request.content)['contents'][0]['parts'][0]['text'])
 result={'items':[{'id':s['id'],'spans':[]} for s in data['segments']]}
 return httpx.Response(200,json={'candidates':[{'finishReason':'STOP','content':{'parts':[{'text':json.dumps(result)}]}}]})
with Worker(config,inspector=StubInspector()) as worker:
 worker.connections.transport=httpx.MockTransport(respond)
 worker.processor.pipeline.local.process=baseline
 assert worker.run_once() and worker.run_once()
assert seen==['first','second'],seen
""",
            encoding="utf-8",
        )
        process = subprocess.run(
            [sys.executable, str(script), str(config.data_dir), str(ROOT / "tests"), str(engine)],
            capture_output=True,
            timeout=20,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        assert process.returncode == 0, process.stderr.decode(errors="replace")
        assert all(client.get(f"/v1/jobs/{x}").json()["outcome"] == "success" for x in (one, two))
        with Session(app.state.store.engine) as session:
            from stt_service.adapters.db.models import JobRow

            assert (
                json.loads(session.get(JobRow, one).settings_snapshot_json)[
                    "vertex_connection_version"
                ]
                == old
            )
            assert (
                json.loads(session.get(JobRow, two).settings_snapshot_json)[
                    "vertex_connection_version"
                ]
                == second["active_version"]
            )
        assert (
            client.post(
                f"{BASE}/vertex_gemini/{old}/revoke",
                json={"expected_revision": stopped["revision"], "confirm_invalidate_resume": True},
            ).status_code
            == 200
        )


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI")
def test_resume_after_rotation_and_disable_uses_original_credential_without_stt(tmp_path):
    config = RuntimeConfig(data_dir=tmp_path / "data", local_engine=profile(tmp_path))
    app = create_app(config, StubInspector())
    keys = []

    def fail(request):
        keys.append(request.headers["x-goog-api-key"])
        return httpx.Response(503)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        admin(client)
        original = publish(client, row(save(client)))
        assert (
            client.patch(
                "/v1/admin/settings",
                json={
                    "expected_revision": 1,
                    "local_stt_provider": "v1",
                    "llm_provider": "vertex_gemini",
                },
            ).status_code
            == 200
        )
        parent = client.post("/v1/jobs", files={"file": ("one.wav", b"synthetic")}).headers[
            "location"
        ]
        with Worker(config, inspector=StubInspector()) as worker:
            worker.connections.transport = httpx.MockTransport(fail)
            worker.processor.pipeline.local.process = baseline
            assert worker.run_once()
        before = client.get(parent).json()
        before_txt = client.get(parent + "/transcript?format=txt").content
        assert before["outcome"] == "partial_success"
        rotated = publish(
            client, row(save(client, revision=original["revision"], key=KEY + "_SECOND"))
        )
        assert (
            client.post(
                BASE + "/vertex_gemini/disable",
                json={"expected_revision": rotated["revision"]},
            ).status_code
            == 200
        )
        assert client.get("/v1/admin/settings").json()["llm_provider"] == "none"
        plan = client.get(parent + "/resume-plan").json()
        assert plan["available"] and plan["from_stage"] == "llm_risk"
        assert plan["external_requests_required"]
        receipt = client.post(
            parent + "/resume",
            headers={"Idempotency-Key": str(uuid4())},
            json={
                "expected_plan_revision": plan["plan_revision"],
                "confirm_external_requests": True,
            },
        )
        assert receipt.status_code == 202, receipt.text

        def success(request):
            keys.append(request.headers["x-goog-api-key"])
            payload = json.loads(json.loads(request.content)["contents"][0]["parts"][0]["text"])
            result = {
                "items": [
                    {"id": segment["id"], "spans": []}
                    for segment in payload["segments"]
                ]
            }
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "finishReason": "STOP",
                            "content": {"parts": [{"text": json.dumps(result)}]},
                        }
                    ]
                },
            )

        with Worker(config, inspector=StubInspector()) as worker:
            worker.connections.transport = httpx.MockTransport(success)
            worker.processor.pipeline.local.process = lambda _: pytest.fail(
                "Resume must reuse the original local baseline"
            )
            assert worker.run_once()
        assert client.get(receipt.headers["location"]).json()["outcome"] == "success"
        assert keys == [KEY, KEY]
        assert client.get(parent).json() == before
        assert client.get(parent + "/transcript?format=txt").content == before_txt


def test_settings_cannot_enable_vertex_if_connection_disabled_during_save(tmp_path, monkeypatch):
    config = RuntimeConfig(data_dir=tmp_path / "data", local_engine=profile(tmp_path))
    app = create_app(config, StubInspector())
    with TestClient(app, base_url="http://127.0.0.1") as client:
        admin(client)
        connection = publish(client, row(save(client)))
        local = client.patch(
            "/v1/admin/settings", json={"expected_revision": 1, "local_stt_provider": "v1"}
        )
        assert local.status_code == 200
        commit = app.state.store.patch_settings

        def disable_then_save(*args, **kwargs):
            app.state.connections.action(
                "vertex_gemini",
                None,
                VersionAction(expected_revision=connection["revision"]),
                "disable",
            )
            return commit(*args, **kwargs)

        monkeypatch.setattr(app.state.store, "patch_settings", disable_then_save)
        rejected = client.patch(
            "/v1/admin/settings",
            json={"expected_revision": local.json()["revision"], "llm_provider": "vertex_gemini"},
        )
        assert rejected.status_code == 503 and rejected.json()["error"]["code"] == "LLM_UNAVAILABLE"
        settings = client.get("/v1/admin/settings").json()
        assert (
            settings["llm_provider"] == "none" and settings["revision"] == local.json()["revision"]
        )


def test_publishing_non_export_version_turns_off_new_job_llm_without_changing_queued(tmp_path):
    config = RuntimeConfig(data_dir=tmp_path / "data", local_engine=profile(tmp_path))
    app = create_app(config, StubInspector())
    with TestClient(app, base_url="http://127.0.0.1") as client:
        admin(client)
        original = publish(client, row(save(client)))
        assert (
            client.patch(
                "/v1/admin/settings",
                json={
                    "expected_revision": 1,
                    "local_stt_provider": "v1",
                    "llm_provider": "vertex_gemini",
                },
            ).status_code
            == 200
        )
        queued = client.post("/v1/jobs", files={"file": ("one.wav", b"synthetic")}).headers[
            "location"
        ]
        before = client.get(queued).json()
        profile_value = vertex_config()
        profile_value["allow_text_export"] = False
        next_version = publish(
            client,
            row(
                save(client, revision=original["revision"], config=profile_value, key=KEY + "_NEW")
            ),
        )
        assert next_version["active_version"] != original["active_version"]
        settings = client.get("/v1/admin/settings").json()
        assert settings["llm_provider"] == "none" and settings["revision"] == 3
        assert "vertex_gemini" not in settings["supported_providers"]["llm"]
        assert client.get(queued).json() == before


@pytest.mark.parametrize("failure", ["CREATE TABLE connection_heads", "PRAGMA user_version="])
def test_v8_to_v9_rolls_back_without_losing_existing_results(config, failure):
    with TestClient(create_app(config, StubInspector()), base_url="http://127.0.0.1") as client:
        path = client.post("/v1/jobs", files={"file": ("fixture.wav", b"fixture")}).headers[
            "location"
        ]
        with Worker(config, inspector=StubInspector()) as worker:
            worker.run_once()
        original = client.get(path + "/transcript?format=txt").content
    with closing(sqlite3.connect(config.data_dir / "service.sqlite3")) as db:
        for name in (
            "admin_sessions",
            "connection_probes",
            "connection_heads",
            "connection_versions",
        ):
            db.execute(f"DROP TABLE {name}")
        db.execute("PRAGMA user_version=8")
        db.commit()
    store = Store(config.data_dir)

    def fail(_c, _cur, statement, _params, _context, _many):
        if statement.lstrip().startswith(failure):
            raise OSError("synthetic schema failure")

    event.listen(store.engine, "after_cursor_execute", fail)
    with pytest.raises(OSError):
        store.initialize()
    event.remove(store.engine, "after_cursor_execute", fail)
    with closing(sqlite3.connect(config.data_dir / "service.sqlite3")) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 8
        assert (
            db.execute("SELECT name FROM sqlite_master WHERE name='connection_heads'").fetchall()
            == []
        )
    store.initialize()
    store.close()
    with TestClient(create_app(config, StubInspector()), base_url="http://127.0.0.1") as client:
        assert client.get(path + "/transcript?format=txt").content == original
    with closing(sqlite3.connect(config.data_dir / "service.sqlite3")) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
