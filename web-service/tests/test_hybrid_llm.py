import json
import wave

import httpx
import pytest
from test_transcript_v2 import V2

from stt_service import hybrid_llm
from stt_service.adapters.transcript_v2 import load_v2
from stt_service.hybrid import main

CONFIG = {
    "auth_mode": "api_key",
    "model": "gemini-test",
    "allow_text_export": True,
    "max_requests_per_job": 3,
    "max_output_tokens": 1024,
    "api_key": "fake-key",
}


def _compact_span(text: str, span: dict) -> dict:
    if "span_text" in span:
        return span
    start, end = span["start_char"], span["end_char"]
    phrase = text[start:end] if 0 <= start < end <= len(text) else "__OUT_OF_BOUNDS__"
    return {
        "span_text": phrase,
        "code": "P",
        "score": span["risk_score"],
        "hint": (span.get("reasons") or [""])[0],
    }


def fake_gemini(spans_by_id, seen=None, finish="STOP", drop_ids=(), extra_items=()):
    """Answer like Vertex generateContent with compact span_text items per segment."""

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        body = json.loads(request.content)
        batch = json.loads(body["contents"][0]["parts"][0]["text"])["segments"]
        items = []
        for item in batch:
            sid = item["id"]
            if sid in drop_ids:
                continue
            raw_spans = spans_by_id.get(sid, [])
            if raw_spans:
                items.append(
                    {
                        "id": sid,
                        "spans": [_compact_span(item["text"], sp) for sp in raw_spans],
                    }
                )
        items.extend(extra_items)
        answer = {"items": items}
        envelope = {
            "candidates": [
                {
                    "content": {"parts": [{"text": json.dumps(answer, ensure_ascii=False)}]},
                    "finishReason": finish,
                }
            ],
            "usageMetadata": {"totalTokenCount": 42},
        }
        return httpx.Response(200, json=envelope)

    return httpx.MockTransport(handler)


def write_config(tmp_path, **changes):
    path = tmp_path / "vertex.json"
    path.write_text(json.dumps(CONFIG | changes), encoding="utf-8")
    return path


def test_assess_sends_key_as_header_and_attaches_spans(tmp_path):
    seen = []
    spans = {"1": [{"start_char": 0, "end_char": 2, "risk_score": 0.9, "reasons": ["x"]}]}
    assessor = hybrid_llm.load_gemini(write_config(tmp_path), transport=fake_gemini(spans, seen))
    segments, _ = load_v2(V2)
    block = hybrid_llm.assess(assessor, segments)
    assert seen[0].headers["x-goog-api-key"] == "fake-key"
    assert "fake-key" not in json.dumps(block)
    assert block["total_tokens"] == 42
    attached = hybrid_llm.attach(segments, block["assessments"])
    assert attached[0].llm_assessment.spans[0].risk_score == 0.9
    assert attached[1].llm_assessment.spans == []


def test_attach_rejects_spans_outside_text():
    segments, _ = load_v2(V2)
    bad = [
        {
            "segment_id": "4",
            "spans": [{"start_char": 0, "end_char": 99, "risk_score": 1, "reasons": ["x"]}],
        }
    ]
    with pytest.raises(ValueError):
        hybrid_llm.attach(segments, bad)


def test_api_key_mode_needs_a_key(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    config = dict(CONFIG)
    config.pop("api_key")
    path = tmp_path / "v.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    with pytest.raises(SystemExit):
        hybrid_llm.load_gemini(path)


def _audio(tmp_path):
    audio = tmp_path / "a.wav"
    with wave.open(str(audio), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(bytes(32000 * 20))
    transcript = tmp_path / "t.json"
    transcript.write_text(json.dumps(V2, ensure_ascii=False), encoding="utf-8")
    return audio, transcript


def test_cli_gemini_changes_choice_and_report_can_be_reused(tmp_path, monkeypatch):
    # Without LLM segment 4 wins (see test_transcript_v2). Gemini flags segment 1 strongly.
    spans = {
        "1": [
            {"start_char": 0, "end_char": 6, "risk_score": 1.0, "reasons": ["x"]},
            {"start_char": 0, "end_char": 999, "risk_score": 1.0, "reasons": ["x"]},
        ]
    }
    real = hybrid_llm.load_gemini
    monkeypatch.setattr(
        hybrid_llm, "load_gemini", lambda path, **kw: real(path, transport=fake_gemini(spans), **kw)
    )
    audio, transcript = _audio(tmp_path)
    common = ["--audio", str(audio), "--transcript", str(transcript), "--budget", "0.5"]
    first = tmp_path / "first.json"
    assert (
        main(common + ["--gemini", str(write_config(tmp_path)), "--dry-run", "--out", str(first)])
        == 0
    )
    report = json.loads(first.read_text(encoding="utf-8"))
    assert report["selection"]["scorer"] == "nll_word_llm"
    assert [w["segment_id"] for w in report["windows"]] == ["1"]
    assert report["llm"]["assessments"]
    assert report["llm"]["position_filter"]["segments"] == [
        {"segment_id": "1", "reasons": [{"code": "offset_out_of_bounds", "count": 1}]}
    ]

    # Reuse the saved spans with λ=0: back to the NLL-only choice, no Gemini call.
    monkeypatch.setattr(hybrid_llm, "load_gemini", lambda path, **kw: pytest.fail("called Gemini"))
    second = tmp_path / "second.json"
    args = common + [
        "--llm-from",
        str(first),
        "--llm-weight",
        "0",
        "--dry-run",
        "--out",
        str(second),
    ]
    assert main(args) == 0
    again = json.loads(second.read_text(encoding="utf-8"))
    assert [w["segment_id"] for w in again["windows"]] == ["4"]
    assert again["llm"]["position_filter"] == report["llm"]["position_filter"]


def test_cli_gemini_failure_stops_before_clova(tmp_path, monkeypatch):
    real = hybrid_llm.load_gemini
    broken = httpx.MockTransport(lambda request: httpx.Response(500))
    monkeypatch.setattr(
        hybrid_llm, "load_gemini", lambda path, **kw: real(path, transport=broken, **kw)
    )
    audio, transcript = _audio(tmp_path)
    out = tmp_path / "o.json"
    with pytest.raises(SystemExit, match="CLOVA 호출 안 함"):
        main(
            ["--audio", str(audio), "--transcript", str(transcript)]
            + ["--gemini", str(write_config(tmp_path)), "--out", str(out)]
        )
    assert not out.exists()


def test_bad_spans_and_unknown_ids_are_repaired_not_fatal(tmp_path):
    spans = {"1": [{"start_char": 0, "end_char": 99, "risk_score": 1.0, "reasons": ["x"]}]}
    transport = fake_gemini(
        spans,
        drop_ids=("4",),
        extra_items=[{"id": "unknown-99", "spans": []}],
    )
    assessor = hybrid_llm.load_gemini(write_config(tmp_path), transport=transport)
    segments, _ = load_v2(V2)
    block = hybrid_llm.assess(assessor, segments)
    assert block["repairs"] == {"span_outside_text": 1, "unknown_or_duplicate_id": 1}
    assert all(a["spans"] == [] for a in block["assessments"])


def test_cli_failure_explains_cause_without_text(tmp_path, monkeypatch, capsys):
    real = hybrid_llm.load_gemini
    transport = fake_gemini({}, finish="MAX_TOKENS")
    monkeypatch.setattr(
        hybrid_llm, "load_gemini", lambda path, **kw: real(path, transport=transport, **kw)
    )
    audio, transcript = _audio(tmp_path)
    with pytest.raises(SystemExit) as stop:
        main(
            ["--audio", str(audio), "--transcript", str(transcript)]
            + ["--gemini", str(write_config(tmp_path)), "--out", str(tmp_path / "o.json")]
        )
    message = str(stop.value)
    assert "Blocked/incomplete" in message and "'http_status': 200" in message
    assert "회의를" not in message
