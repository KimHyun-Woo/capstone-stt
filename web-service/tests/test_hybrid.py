import io
import json
import wave

import httpx
import pytest

from stt_service.adapters.engines.clova import ClipResult, ClovaClient, ClovaStopped, cut_wav
from stt_service.domain.models import ErrorInfo
from stt_service.domain.results import Confidence, Segment
from stt_service.domain.selection import SelectionConfig
from stt_service.hybrid import run_hybrid


def seg(sid, start, end, text, nll):
    return Segment(
        segment_id=sid,
        start_ms=start,
        end_ms=end,
        original_text=text,
        local_text=text,
        retranscribed_text=None,
        text=text,
        source="local",
        confidence=Confidence(kind="whisper_mean_token_nll", value=nll, higher_is_better=False),
        error=None,
    )


SEGMENTS = [
    seg("s1", 0, 10000, "가나다", 0.1),
    seg("s2", 10000, 20000, "라마바", 2.0),
    seg("s3", 20000, 30000, "사아자", 1.0),
    seg("s4", 30000, 40000, "차카타", 3.0),
]


# ---------- cut_wav ----------


def make_wav(path, seconds, rate=16000, channels=1):
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(channels)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(bytes(2 * channels * rate * seconds))


def frames(data):
    with wave.open(io.BytesIO(data), "rb") as audio:
        return audio.getnframes(), audio.getframerate(), audio.getnchannels()


def test_cut_wav_takes_exact_range(tmp_path):
    make_wav(tmp_path / "a.wav", 3)
    assert frames(cut_wav(tmp_path / "a.wav", 500, 2000)) == (24000, 16000, 1)


def test_cut_wav_clamps_to_file_end(tmp_path):
    make_wav(tmp_path / "a.wav", 1)
    assert frames(cut_wav(tmp_path / "a.wav", 500, 5000))[0] == 8000


def test_cut_wav_rejects_non_normalized(tmp_path):
    make_wav(tmp_path / "a.wav", 1, rate=44100)
    with pytest.raises(Exception):
        cut_wav(tmp_path / "a.wav", 0, 500)


# ---------- ClovaClient ----------


def client_with(responses):
    calls = []

    def handler(request):
        calls.append(request)
        item = responses[min(len(calls), len(responses)) - 1]
        if isinstance(item, Exception):
            raise item
        status, body = item
        return httpx.Response(status, json=body)

    client = ClovaClient(
        "https://clovaspeech-gw.ncloud.com/external/v1/1/abcdefghijklmnop",
        "k" * 20,
        retry_delay_seconds=0,
        transport=httpx.MockTransport(handler),
    )
    return client, calls


OK = {
    "result": "COMPLETED",
    "segments": [
        {"start": 0, "end": 900, "text": " 안녕 "},
        {"start": 900, "end": 1500, "text": "하세요"},
    ],
}


def test_success_joins_segment_texts_and_sends_key_header():
    client, calls = client_with([(200, OK)])
    result = client.transcribe(b"wav")
    assert (result.text, result.error, result.attempts) == ("안녕 하세요", None, 1)
    assert calls[0].url.path.endswith("/recognizer/upload")
    assert calls[0].headers["X-CLOVASPEECH-API-KEY"] == "k" * 20
    assert b'"completion": "sync"' in calls[0].content
    assert b'"diarization": {"enable": false}' in calls[0].content


def test_temporary_error_retries_once_then_succeeds():
    client, calls = client_with([(503, {}), (200, OK)])
    result = client.transcribe(b"wav")
    assert result.text == "안녕 하세요" and result.attempts == 2 and len(calls) == 2


def test_temporary_error_twice_fails():
    client, calls = client_with([httpx.ReadTimeout("t"), httpx.ReadTimeout("t")])
    result = client.transcribe(b"wav")
    assert result.text is None and result.error.code == "PROVIDER_TIMEOUT" and len(calls) == 2


def test_auth_error_stops_without_retry():
    client, calls = client_with([(401, {})])
    with pytest.raises(ClovaStopped):
        client.transcribe(b"wav")
    assert len(calls) == 1


def test_bad_request_and_bad_body_do_not_retry():
    client, calls = client_with([(400, {})])
    assert client.transcribe(b"wav").error.code == "PROVIDER_REQUEST_FAILED" and len(calls) == 1
    client, calls = client_with([(200, {"result": "FAILED"})])
    assert client.transcribe(b"wav").error.code == "PROVIDER_RESPONSE_INVALID" and len(calls) == 1


def test_timing_quirks_do_not_fail_the_clip():
    body = {
        "result": "COMPLETED",
        "segments": [
            {"start": 100, "end": 100, "text": "가"},  # zero length
            {"start": 1.5, "end": 2.0, "text": "나"},  # float times
        ],
    }
    client, _ = client_with([(200, body)])
    assert client.transcribe(b"wav").text == "가 나"


def test_failed_result_reports_clova_status_words():
    client, _ = client_with([(200, {"result": "FAILED", "message": "Invalid audio"})])
    error = client.transcribe(b"wav").error
    assert "FAILED" in error.message and "Invalid audio" in error.message


def test_used_up_free_time_stops_all_calls():
    message = "제공되는 무료 인식 시간을 초과했습니다. 추가 작업 등록을 위해서는 새로운 도메인을 생성해 주세요."
    client, calls = client_with([(200, {"result": "FAILED", "message": message})])
    with pytest.raises(ClovaStopped) as stop:
        client.transcribe(b"wav")
    assert stop.value.error.code == "PROVIDER_QUOTA_EXCEEDED" and len(calls) == 1


@pytest.mark.parametrize(
    "message",
    [
        "월 무료 인식 한도에 도달했습니다.",
        "Monthly QUOTA reached",
        "Usage LIMIT reached",
        "EXCEEDED monthly allowance",
    ],
)
def test_korean_hando_and_case_insensitive_quota_messages_stop_calls(message):
    client, calls = client_with([(200, {"result": "FAILED", "message": message})])
    with pytest.raises(ClovaStopped) as stop:
        client.transcribe(b"wav")
    assert stop.value.error.code == "PROVIDER_QUOTA_EXCEEDED" and len(calls) == 1

    once_client, once_calls = client_with([(200, {"result": "FAILED", "message": message})])
    result = once_client.transcribe_once(b"wav")
    assert result.text is None and result.attempts == 1 and len(once_calls) == 1
    assert result.error is not None and result.error.code == "PROVIDER_QUOTA_EXCEEDED"


def test_response_above_legacy_1mb_limit_succeeds_by_default():
    big_text = "가" * 400_000  # ~1.2 MB UTF-8 JSON (> legacy 1 MiB limit)
    client, calls = client_with([(200, {"result": "COMPLETED", "text": big_text, "segments": []})])
    result = client.transcribe(b"wav")
    assert result.error is None and result.attempts == 1 and len(calls) == 1
    assert result.text == big_text


def test_response_over_max_response_bytes_fails_without_retry():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"result": "COMPLETED", "text": "a" * 2048, "segments": []})

    client = ClovaClient(
        "https://example.test",
        "k" * 20,
        retry_delay_seconds=0,
        max_response_bytes=1024,
        transport=httpx.MockTransport(handler),
    )
    result = client.transcribe(b"wav")
    assert result.text is None and result.attempts == 1 and len(calls) == 1
    assert result.error is not None and result.error.code == "PROVIDER_RESPONSE_INVALID"
    assert not result.error.retryable

    calls.clear()
    once = client.transcribe_once(b"wav")
    assert once.text is None and once.attempts == 1 and len(calls) == 1
    assert once.error is not None and once.error.code == "PROVIDER_RESPONSE_INVALID"
    assert not once.error.retryable


@pytest.mark.parametrize("bad_limit", [0, -1, 512, 1023, True, False, 1024.5])
def test_invalid_max_response_bytes_raises_value_error(bad_limit):
    with pytest.raises(ValueError):
        ClovaClient("https://example.test", "k" * 20, max_response_bytes=bad_limit)


def test_empty_recognition_is_empty_text_not_error():
    client, _ = client_with([(200, {"result": "COMPLETED", "segments": []})])
    result = client.transcribe(b"wav")
    assert result.text == "" and result.error is None


# ---------- run_hybrid ----------


def fake_send(results):
    sent = []

    def send(start, end):
        sent.append((start, end))
        item = results.get(start, ClipResult(f"클로바{start}", None, 1, 200))
        if isinstance(item, Exception):
            raise item
        return item

    return send, sent


def test_replaces_selected_segments_and_reports_cost():
    send, sent = fake_send({})
    report = run_hybrid(SEGMENTS, 40000, 0.5, SelectionConfig(), send)
    # 40s -> 3 baseline units, 50% -> 1 unit -> highest NLL segment s4 only
    assert sent == [(30000, 40000)]
    assert report["outcome"] == "success"
    assert [s["source"] for s in report["segments"]] == ["local", "local", "local", "retranscribed"]
    assert report["segments"][3]["text"] == "클로바30000"
    assert report["cost"]["estimated_won"] == 5
    assert report["cost"]["cloud_only_estimated_won"] == 15
    assert report["text"].splitlines()[0] == "가나다"


def test_full_budget_sends_all_scored_in_time_order():
    send, sent = fake_send({})
    report = run_hybrid(SEGMENTS, 60000, 1.0, SelectionConfig(), send)
    assert sent == [(0, 10000), (10000, 20000), (20000, 30000), (30000, 40000)]
    assert report["budget"]["sent_count"] == 4


def test_empty_clova_text_keeps_local():
    send, _ = fake_send({30000: ClipResult("", None, 1, 200)})
    report = run_hybrid(SEGMENTS, 40000, 0.5, SelectionConfig(), send)
    assert report["outcome"] == "success"
    assert report["windows"][0]["status"] == "empty"
    assert report["segments"][3]["source"] == "local"


def test_clip_failure_ends_job_and_keeps_results_so_far():
    error = ErrorInfo(code="PROVIDER_TEMPORARY", message="x", retryable=True)
    send, sent = fake_send({20000: ClipResult(None, error, 2, 503)})
    report = run_hybrid(SEGMENTS, 60000, 1.0, SelectionConfig(), send)
    assert report["outcome"] == "failed" and report["error"]["code"] == "PROVIDER_TEMPORARY"
    assert sent == [(0, 10000), (10000, 20000), (20000, 30000)]  # s4 never sent
    assert [s["source"] for s in report["segments"]] == [
        "retranscribed",
        "retranscribed",
        "local",
        "local",
    ]
    assert report["budget"]["not_sent_count"] == 1
    assert report["cost"]["estimated_won"] == 15


def test_auth_error_stops_remaining_calls():
    stop = ClovaStopped(ErrorInfo(code="PROVIDER_AUTH_FAILED", message="x", retryable=False))
    send, sent = fake_send({0: stop})
    report = run_hybrid(SEGMENTS, 60000, 1.0, SelectionConfig(), send)
    assert sent == [(0, 10000)]
    assert report["outcome"] == "failed" and report["error"]["code"] == "PROVIDER_AUTH_FAILED"
    assert all(s["source"] == "local" for s in report["segments"])


def test_zero_budget_sends_nothing():
    send, sent = fake_send({})
    report = run_hybrid(SEGMENTS, 40000, 0.0, SelectionConfig(), send)
    assert sent == [] and report["outcome"] == "success" and report["cost"]["estimated_won"] == 0


def test_report_is_json_and_has_no_key():
    send, _ = fake_send({})
    text = json.dumps(run_hybrid(SEGMENTS, 40000, 0.5, SelectionConfig(), send), ensure_ascii=False)
    assert "kkkkkkkk" not in text
