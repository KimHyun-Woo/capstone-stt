import json
import socket
import wave
from dataclasses import replace
from uuid import uuid4

import pytest
from conftest import wave_bytes
from fastapi.testclient import TestClient
from playwright.sync_api import expect
from sqlmodel import Session
from test_browser import browser  # noqa: F401 — shared Playwright fixture
from test_local_v2 import configuration
from test_media_integration import FFMPEG, FFPROBE, live_server
from v2_fixture import internal_gap_document

from stt_service.adapters.engines.long90_replay import template
from stt_service.comparison_cer import build_report
from stt_service.config import RuntimeConfig
from stt_service.domain.audio_review import AudioReviewProfile
from stt_service.domain.transcript_v2 import V2Document
from stt_service.main import create_app
from stt_service.worker import Worker

pytestmark = pytest.mark.skipif(not FFMPEG or not FFPROBE, reason="media tools required")


class RecordedReview:
    profile = AudioReviewProfile(connection_revision="synthetic-v1")

    def __init__(self):
        self.calls = []

    def review(self, wav, transcript, *, enable_gap_slots):
        with wave.open(str(wav), "rb") as audio:
            assert (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) == (
                16000,
                1,
                2,
            )
        assert [s.segment_id for s in transcript.segments] == [2, 5]
        self.calls.append(enable_gap_slots)
        return {"5": "오늘 회의를", "2": "어제 회의를"}


def review_config(tmp_path) -> RuntimeConfig:
    return replace(configuration(tmp_path, mode="audio_review"), audio_reviewer=RecordedReview())


def select_review(client, provider="vertex_gemini"):
    path = "/v1/admin/settings"
    return client.patch(
        path,
        json={
            "expected_revision": client.get(path).json()["revision"],
            "local_stt_provider": "v2",
            "audio_review_provider": provider,
        },
    )


@pytest.mark.parametrize("legacy_consent", [False, True])
def test_recorded_review_snapshot_replay_and_results(tmp_path, legacy_consent):
    config = review_config(tmp_path)
    app = create_app(config)
    with TestClient(app, base_url="http://127.0.0.1") as api:
        wav = {"file": ("test.wav", wave_bytes(10))}
        assert select_review(api).status_code == 200
        wrong_provider = api.post("/v1/jobs", files=wav, data={"confirm_clova_audio": "true"})
        assert wrong_provider.json()["error"]["code"] == "EXTERNAL_CONFIRMATION_REQUIRED"
        headers = {"Idempotency-Key": str(uuid4())}
        fields = {"enable_gap_slots": "true"}
        if legacy_consent:
            fields["confirm_gemini_audio"] = "true"
        accepted = api.post("/v1/jobs", files=wav, data=fields, headers=headers)
        assert accepted.status_code == 202, accepted.text
        path = accepted.headers["location"]
        job = app.state.store.get_job(accepted.json()["job_id"])
        snapshot = json.loads(job.settings_snapshot_json)
        assert snapshot["gemini_audio_confirmed"] is False
        if legacy_consent:
            # Simulate a job persisted before recorded responses stopped requiring consent.
            snapshot["gemini_audio_confirmed"] = True
            job.settings_snapshot_json = json.dumps(snapshot)
            with Session(app.state.store.engine) as session:
                session.add(job)
                session.commit()
        duplicate = api.post("/v1/jobs", files=wav, data={"enable_gap_slots": "true"})
        assert duplicate.json()["existing_job_id"] == accepted.json()["job_id"]
        assert select_review(api, "none").is_success
        replay = api.post("/v1/jobs", files=wav, data=fields, headers=headers)
        assert replay.headers["idempotency-replayed"] == "true" and replay.json() == accepted.json()
        changed_fields = dict(fields, confirm_gemini_audio="false" if legacy_consent else "true")
        assert api.post("/v1/jobs", files=wav, data=changed_fields, headers=headers).status_code == 409
        assert (
            api.post("/v1/jobs", files=wav, data=fields).json()["error"]["code"]
            == "EXTERNAL_CONFIRMATION_REQUIRED"
        )
        with Worker(config) as worker:
            assert worker.run_once()
        job = api.get(path).json()
        assert job["outcome"] == "success", job
        assert job["audio_review_mode"] == "recorded_response"
        assert job["audio_review_provider"] == "vertex_gemini" and job["enable_gap_slots"]
        assert job["cost"]["actual_external_request_count"] == 0
        assert config.audio_reviewer.calls == [True]
        assert len((tmp_path / "calls.txt").read_text().splitlines()) == 1
        assert sum(s["stage"] == "audio_normalization" for s in job["timings"]["stages"]) == 1
    with TestClient(create_app(config), base_url="http://127.0.0.1") as api:
        collection = api.get(path + "/segments").json()
        assert collection["audio_review_mode"] == "recorded_response"
        segments = collection["segments"]
        assert [(s["segment_id"], s["local_text"], s["text"], s["source"]) for s in segments] == [
            ("2", "오늘 회의를", "어제 회의를", "gemini_reviewed"),
            ("5", "오늘 회의를", "오늘 회의를", "gemini_reviewed"),
        ]
        assert (
            api.get(path + "/transcription-v2").json()["transcription"]["segments"][0]["words"][0][
                "text"
            ]
            == "오늘"
        )
        final = "어제 회의를\n오늘 회의를"
        transcript = api.get(path + "/transcript").json()
        assert (
            transcript["audio_review_mode"] == "recorded_response" and transcript["text"] == final
        )
        assert api.get(path + "/transcript?format=txt").content == final.encode()
        comparison = api.get(path + "/comparison").json()
        assert [change["segment_id"] for change in comparison["changes"]] == ["2"]
        assert comparison["cost"]["savings_ratio"] is None
        assert comparison["cost"]["reason"] == "음성 검수 모의 실행 · 외부 요청 0회"


def test_unconfigured_adapter_and_invalid_results(tmp_path):
    config = review_config(tmp_path)
    with TestClient(
        create_app(replace(config, audio_reviewer=None)), base_url="http://127.0.0.1"
    ) as api:
        assert not api.get("/v1/admin/settings").json()["audio_review_ready"]
        assert select_review(api).json()["error"]["code"] == "ENGINE_UNAVAILABLE"
    with TestClient(create_app(config), base_url="http://127.0.0.1") as api:
        assert select_review(api).is_success
        rejected = api.patch(
            "/v1/admin/settings", json={"expected_revision": 2, "cloud_stt_provider": "clova"}
        )
        assert rejected.status_code == 422 and rejected.json()["error"]["code"] == "INVALID_REQUEST"
        receipt = api.post(
            "/v1/jobs",
            files={"file": ("test.wav", wave_bytes(10))},
        )
        path = receipt.headers["location"]
        recorded = config.audio_reviewer.review
        config.audio_reviewer.review = lambda *a, **kw: {"wrong": "unexpected"}
        with Worker(config) as worker:
            worker.run_once()
        partial = api.get(path).json()
        assert partial["outcome"] == "partial_success"
        assert [
            s["status"] for s in partial["timings"]["stages"] if s["stage"] == "audio_review"
        ] == ["failed"]
        data = api.get(path + "/segments").json()
        assert data["audio_review_error"]["code"] == "ENGINE_CONTRACT_INVALID"
        assert all(
            s["local_text"] == s["text"] and s["source"] == "local" for s in data["segments"]
        )
        config.audio_reviewer.review = recorded
        plan = api.get(path + "/resume-plan").json()
        assert (
            plan["available"]
            and plan["from_stage"] == "audio_review"
            and not plan["external_requests_required"]
        )
        resumed = api.post(
            path + "/resume",
            headers={"Idempotency-Key": str(uuid4())},
            json={"expected_plan_revision": plan["plan_revision"]},
        )
        assert resumed.status_code == 202, resumed.text
        with Worker(config) as worker:
            assert worker.run_once()
        assert api.get(resumed.headers["location"]).json()["outcome"] == "success"
        assert len((tmp_path / "calls.txt").read_text().splitlines()) == 1


@pytest.mark.browser
def test_browser_audio_review_per_recording_and_download(tmp_path, browser, monkeypatch):  # noqa: F811
    config = configuration(tmp_path, mode="audio_review")
    profile_path = tmp_path / "v2-profile.json"
    profile_path.write_text(config.local_engine.model_dump_json(), encoding="utf-8")
    fixture_path = tmp_path / "review.json"
    fixture_path.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "segment_id": "2",
                        "start_ms": 100,
                        "end_ms": 900,
                        "local_text": "오늘 회의를",
                        "text": "어제 회의를",
                    },
                    {
                        "segment_id": "5",
                        "start_ms": 9100,
                        "end_ms": 9900,
                        "local_text": "오늘 회의를",
                        "text": "오늘 회의를",
                    },
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("STT_LOCAL_ENGINE_CONFIG", str(profile_path))
    monkeypatch.setenv("STT_AUDIO_REVIEW_FIXTURE", str(fixture_path))
    monkeypatch.setenv("STT_DATA_DIR", str(config.data_dir))
    monkeypatch.setenv("STT_FFMPEG", FFMPEG)
    config = RuntimeConfig.from_env()
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        port = candidate.getsockname()[1]
    with live_server(config.data_dir, port) as api:
        page = browser.new_page()
        try:
            page.goto(str(api.base_url) + "/settings")
            page.locator("#local-provider").select_option("v2")
            page.locator("#audio-review-provider").select_option("vertex_gemini")
            page.locator("#save-settings").click()
            expect(page.locator("#settings-success")).to_contain_text("저장")
            page.goto(str(api.base_url))
            page.locator("#audio-file").set_input_files(
                [
                    {
                        "name": f"synthetic-{i}.wav",
                        "mimeType": "audio/wav",
                        "buffer": wave_bytes(10 + i),
                    }
                    for i in range(2)
                ]
            )
            gaps = page.get_by_label("전사가 비어 있는 구간도 Gemini로 검수")
            expect(gaps).to_have_count(2)
            expect(gaps.first).not_to_be_checked()
            expect(page.locator("#upload-items input[type=checkbox]")).to_have_count(2)
            expect(page.locator("#upload-items")).not_to_contain_text("과금")
            gaps.first.check()
            expect(gaps.last).not_to_be_checked()
            expect(page.locator("#submit-upload")).to_be_enabled()
            page.locator("#submit-upload").click()
            links = page.locator('#upload-items a[href^="/jobs/"]')
            expect(links).to_have_count(2)
            expect(page.locator("#upload-items li").first).to_contain_text("Gemini 음성 검수 · 모의")
            with Worker(config) as worker:
                assert worker.run_once() and worker.run_once()
            accepted = [
                api.get(link.get_attribute("href").replace("/jobs/", "/v1/jobs/")).json()
                for link in links.all()
            ]
            assert [item["enable_gap_slots"] for item in accepted] == [True, False]
            page.locator("#audio-file").set_input_files(
                {"name": "synthetic-1.wav", "mimeType": "audio/wav", "buffer": wave_bytes(11)}
            )
            page.locator("#submit-upload").click()
            duplicate = page.locator('#upload-items [data-status="duplicate"]')
            expect(duplicate).to_contain_text("저장된 검수 응답")
            expect(duplicate).not_to_contain_text("추가 비용")
            links.first.click()
            expect(page.locator("#transcript-text")).to_have_text("어제 회의를\n오늘 회의를")
            page.locator("#job-review summary").first.click()
            row = page.locator('[data-segment-id="2"].segment')
            expect(row).to_contain_text("오늘 회의를")
            expect(row).to_contain_text("어제 회의를")
            with page.expect_download() as download:
                page.locator("#download-txt").click()
            assert download.value.path().read_bytes() == "어제 회의를\n오늘 회의를".encode()
        finally:
            page.close()


@pytest.mark.browser
@pytest.mark.parametrize("fail_gap", [False, True])
def test_long90_internal_gap_in_browser_txt_and_cer(tmp_path, browser, monkeypatch, fail_gap):  # noqa: F811
    config = configuration(tmp_path, mode="internal_gap")
    raw = V2Document.model_validate(internal_gap_document())
    wav = tmp_path / "inside.wav"
    wav.write_bytes(wave_bytes(28))
    fixture = template(wav, raw, True, False)
    response = fixture["requests"][0]["responses"][0]["segments"]
    response[0]["text"] = "회의를 진행합니다."
    response[1]["text"] = "추가 안건"
    response[2]["text"] = ""  # Keep the following speech from the same original row.
    if fail_gap:
        fixture[
            "requests"
        ].clear()  # No primary or half response. Even an empty gap needs a review row.
    fixture_path = tmp_path / "long90.json"
    fixture_path.write_text(json.dumps(fixture), encoding="utf-8")
    profile_path = tmp_path / "engine.json"
    profile_path.write_text(config.local_engine.model_dump_json(), encoding="utf-8")
    for key, value in {
        "STT_LOCAL_ENGINE_CONFIG": profile_path,
        "STT_AUDIO_REVIEW_FIXTURE": fixture_path,
        "STT_DATA_DIR": config.data_dir,
        "STT_FFMPEG": FFMPEG,
    }.items():
        monkeypatch.setenv(key, str(value))
    config = RuntimeConfig.from_env()
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        port = candidate.getsockname()[1]
    with live_server(config.data_dir, port) as api:
        assert select_review(api).is_success
        page = browser.new_page()
        try:
            page.goto(str(api.base_url))
            page.locator("#audio-file").set_input_files(str(wav))
            page.get_by_label("전사가 비어 있는 구간도 Gemini로 검수").check()
            page.locator("#submit-upload").click()
            page.wait_for_url("**/jobs/*")
            jid = page.url.rsplit("/", 1)[1]
            with Worker(config) as worker:
                assert worker.run_once()
            path = "/v1/jobs/" + jid
            assert api.get(path).json()["outcome"] == "partial_success"
            collection = api.get(path + "/segments").json()
            assert [s["segment_id"] for s in collection["segments"]] == ["2", "5"]
            assert [s["segment_id"] for s in collection["review_slots"]] == ["2", None, "2", "5"]
            assert api.get(path + "/transcription-v2").json()["transcription"] == raw.model_dump()
            expected = "회의를 진행합니다.\n추가 안건\n첫째 안건입니다.\n예산을 확인합니다."
            if fail_gap:
                expected = "\n".join(
                    s["local_text"] for s in collection["review_slots"] if s["local_text"]
                )
            assert api.get(path + "/transcript").json()["text"] == expected
            assert [s["segment_id"] for s in api.get(path + "/comparison").json()["changes"]] == (
                [] if fail_gap else ["slot-0-0", "slot-0-1"]
            )
            expect(page.locator("#transcript-text")).to_have_text(expected)
            if fail_gap:
                page.route(
                    "**" + path + "/segments",
                    lambda route: route.fulfill(status=503, json={"detail": "구간 조회 지연"}),
                    times=1,
                )
                page.reload()
                expect(page.locator("#segments-error")).to_be_visible()
                expect(page.locator("#job-partial")).to_contain_text("작업의 일부만 완료")
                expect(page.locator("#review-warning")).to_be_hidden()
                page.locator("#check-resume").click()
                expect(page.locator("#resume-start-stage")).to_contain_text("Gemini 음성 검수")
                expect(page.locator("#resume-consent")).to_be_hidden()
                page.locator("#retry-segments").click()
                expect(page.locator("#job-partial")).to_contain_text("검수 구간 4곳")
            page.locator("#job-review summary").first.click()
            rows = page.locator("#segments-list > li")
            expect(rows).to_have_count(4)
            if fail_gap:
                page.locator('[data-filter="failed"]').click()
                expect(rows.nth(1)).to_be_visible()
                expect(rows.nth(1)).to_contain_text("공백 검수 실패 · 초안 없음")
                expect(page.locator("#timeline-review .failed")).to_have_count(4)
            else:
                expect(rows.nth(1)).to_contain_text("공백에서 추가된 전사")
                expect(rows.nth(2)).to_contain_text("empty_speech")
            page.locator('#timeline-review [data-segment-id="slot-0-1"]').click()
            expect(rows.nth(1)).to_be_focused()
            with page.expect_download() as download:
                page.locator("#download-txt").click()
            assert download.value.path().read_bytes() == expected.encode()
            reference = tmp_path / "reference.txt"
            reference.write_text(expected, encoding="utf-8")
            evidence = build_report(config.data_dir / "jobs" / jid / "result.json", reference)
            assert evidence.final_errors == 0
            assert (evidence.local_errors == 0) is fail_gap
        finally:
            page.close()
