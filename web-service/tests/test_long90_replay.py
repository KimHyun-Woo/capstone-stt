import base64
import hashlib
import importlib
import json
import shutil
import subprocess
import wave
from pathlib import Path

import pytest
from v2_fixture import internal_gap_document

from stt_service.adapters.engines.long90_replay import (
    Chunk,
    EngineOptions,
    Long90RecordedReviewer,
    plan,
    request_digest,
    template,
)
from stt_service.domain.audio_review import AudioReviewProfile
from stt_service.domain.transcript_v2 import V2Document


def raw_rows(spans):
    rows = []
    for i, (start, end) in enumerate(spans):
        rows.append(
            {
                "segment_id": 2 * i + 2,
                "tokens": [{"token_id": i, "nll": 0.1}],
                "words": [
                    {
                        "start_sec": start,
                        "end_sec": end,
                        "text": f"안건{i}입니다",
                        "nll": 0.1,
                        "token_indices": [0],
                    }
                ],
            }
        )
    return {"vad_regions": [], "segments": rows}


def sample(tmp_path, case):
    if case == "cap":
        data, frames = raw_rows([(0, 105), (109, 110.00051)]), 110 * 16000 + 9
    elif case == "context":
        data, frames = raw_rows([(15 * i, 15 * i + 14.9) for i in range(13)]), 196 * 16000
    elif case == "boundary":
        data, frames = raw_rows([(0, 1), (1, 2), (2, 3)]), 3 * 16000
    else:
        data, frames = internal_gap_document(), 28 * 16000
    wav = tmp_path / "sample.wav"
    with wave.open(str(wav), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", ""))
        pattern = bytes(range(256))
        out.writeframes((pattern * ((frames * 2 + 255) // 256))[: frames * 2])
    return wav, V2Document.model_validate(data)


def saved_responses(case, half, drafts):
    entries = [{"id": i, "text": d or "추가 안건"} for i, d in enumerate(drafts)]
    if case == "halves":
        if half is None:
            return [{"block_reason": "SAFETY"}]
        if half == 1:
            return [{"block_reason": "SAFETY"}] * 2
        entries[0]["text"] = "회의를 마칩니다."
    if case == "boundary" and half is None:
        entries[0]["text"] += " " + drafts[1]
        entries[1]["text"] = ""
    return [{"finish_reason": "STOP", "segments": list(reversed(entries))}]


def recording(wav, raw, case, gaps):
    data = template(wav, raw, gaps, True)
    for request in data["requests"]:
        drafts = [s["draft"] for s in request["payload"]["segments"]]
        request["responses"] = saved_responses(case, request["half"], drafts)
    return data


@pytest.mark.parametrize(("gap_ms", "count"), [(3999, 0), (4000, 1), (8000, 1), (33000, 3)])
def test_gap_thresholds_and_default_hedge(tmp_path, gap_ms, count):
    wav = tmp_path / "pause.wav"
    end = 1 + gap_ms / 1000
    raw = V2Document.model_validate(raw_rows([(0, 1), (end, end + 1)]))
    with wave.open(str(wav), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", ""))
        out.writeframes(bytes(round((end + 1) * 16000) * 2))
    for enabled in (False, True):
        groups = plan(wav, raw, EngineOptions(), enabled)
        gaps = [s for chunk in groups for s in chunk.slots if s.is_gap]
        assert len(gaps) == (count if enabled else 0)
        assert all(g.end_ms - g.start_ms <= 16000 for g in gaps)
    assert not plan(wav, V2Document(segments=[], vad_regions=[]), EngineOptions(), True)
    assert AudioReviewProfile(connection_revision="test").max_hedge_calls == 0


def test_inside_row_and_request_identity(tmp_path):
    wav, raw = sample(tmp_path, "inside")
    reviewer = Long90RecordedReviewer(recording(wav, raw, "inside", True), "test")
    review = reviewer.review(wav, raw, enable_gap_slots=True)
    review.validate_mapping(raw, 28000, True)
    assert [(s.segment_id, s.word_start, s.word_end) for s in review.slots] == [
        ("2", 0, 2),
        (None, None, None),
        ("2", 2, 4),
        ("5", 0, 2),
    ]
    gap = review.slots[1]
    assert (gap.start_ms, gap.end_ms, gap.text) == (8000, 16000, "추가 안건")
    assert review.row_texts()["2"] == "회의를 시작합니다. 첫째 안건입니다."
    # Identical words & times with different PCM must not match a recorded response.
    with wav.open("r+b") as stream:
        stream.seek(48)
        stream.write(b"XY")
    stale = reviewer.review(wav, raw, enable_gap_slots=True)
    assert stale.slots[0].fallback_reason == "parse_error:recorded_response_missing"
    assert stale.slots[-1].fallback_reason is None
    assert not any(s.text for s in stale.slots if s.segment_id is None)


def test_leading_trailing_gaps_and_rejected_spurious_gap(tmp_path):
    wav, _ = sample(tmp_path, "inside")
    raw = V2Document.model_validate(raw_rows([(5, 6), (13, 14)]))
    reviewed = Long90RecordedReviewer(template(wav, raw, True, False), "test").review(
        wav, raw, enable_gap_slots=True
    )
    assert [(s.start_ms, s.end_ms) for s in reviewed.slots if s.segment_id is None] == [
        (0, 5000),
        (6000, 13000),
        (14000, 28000),
    ]
    reviewed.validate_mapping(raw, 28000, True)
    bad = reviewed.slots[0].model_copy(update={"end_ms": 4999})
    with pytest.raises(ValueError, match="Gap ranges"):
        reviewed.model_copy(update={"slots": [bad, *reviewed.slots[1:]]}).validate_mapping(
            raw, 28000, True
        )
    # A pause inside one unsplit speech slot stays within the same audio request.
    doc = raw.model_dump()
    doc["segments"][0]["words"].extend(doc["segments"].pop()["words"])
    single = V2Document.model_validate(doc)
    slots = [s for chunk in plan(wav, single, EngineOptions(), True) for s in chunk.slots]
    assert [(s.start_ms, s.end_ms) for s in slots if s.is_gap] == [(0, 5000), (14000, 28000)]


def test_empty_gaps_and_boundary_repair(tmp_path):
    wav, raw = sample(tmp_path, "inside")
    reviewer = Long90RecordedReviewer(template(wav, raw, True, False), "test")
    blank = reviewer.review(wav, raw, enable_gap_slots=True)
    assert [(s.text, s.fallback_reason) for s in blank.slots if s.segment_id is None] == [
        ("", None)
    ]
    wav, raw = sample(tmp_path, "boundary")
    review = Long90RecordedReviewer(recording(wav, raw, "boundary", False), "test").review(
        wav, raw, enable_gap_slots=False
    )
    assert review.slots[0].boundary_note == "boundary_realigned"
    assert review.slots[1].fallback_reason == "empty_speech"
    assert all(s.text == s.local_text for s in review.slots)


@pytest.fixture(scope="module")
def standalone(tmp_path_factory):
    """Use the actual pinned Git objects when present; this test never fetches data."""
    directory = tmp_path_factory.mktemp("long90-reference")
    repo = Path(__file__).resolve().parents[2]
    version = "ad48368155edcdb403f43c18f1f78e72dd6c7b93"
    base = "docs/experiments/long90_v2/code/standalone"
    if (
        not shutil.which("git")
        or subprocess.run(
            ["git", "cat-file", "-e", f"{version}:{base}/long90_engine.py"],
            cwd=repo,
            capture_output=True,
        ).returncode
    ):
        yield None
        return
    for name in ("long90_engine", "long90_guards_standalone", "long90_cache", "long90_usage"):
        content = subprocess.check_output(["git", "show", f"{version}:{base}/{name}.py"], cwd=repo)
        (directory / (name + ".py")).write_bytes(content)
    with pytest.MonkeyPatch.context() as patch:
        patch.syspath_prepend(str(directory))
        yield importlib.import_module("long90_engine")


@pytest.mark.parametrize(
    ("case", "gaps", "expected_digest"),
    [
        ("inside", False, "f69dcb941540db1d0d7515b175dc8e965b34995269618e1eab0cdd5cbeee45ae"),
        ("inside", True, "e05b690e3401e09d34f662959d3e9dfb60a643399c34bcb5044f725cfd86e558"),
        ("halves", True, "abea090039bed4c750bc7fbd902d887dbad3cd4386cced87508a3988a7716f98"),
        ("boundary", False, "8e9be984db4783d76d0bde840dc45f58133330a800c7930694814957e30c7b59"),
        ("cap", False, "197911d5ded9556b17f13c25b9fe0dd334446385e917d807ea125dcd50a71b18"),
        ("context", False, "f349ff97b7b97a583530e7b69abf3d05f5b79ac75d5c9957551d3773078ad87b"),
    ],
)
def test_against_standalone(tmp_path, standalone, monkeypatch, case, gaps, expected_digest):
    wav, raw = sample(tmp_path, case)
    captured, web_requests = {}, {}
    fixture = recording(wav, raw, case, gaps)
    real_request = Chunk.request

    def capture_web(chunk, *args):
        key = f"test_c{chunk.index:02d}" + (f"_h{chunk.half}" if chunk.half is not None else "")
        web_requests[key] = real_request(chunk, *args)
        return web_requests[key]

    monkeypatch.setattr(Chunk, "request", capture_web)
    result = Long90RecordedReviewer(fixture, "test").review(wav, raw, enable_gap_slots=gaps)
    web_slots = [
        (
            s.chunk,
            s.start_ms,
            s.end_ms,
            s.segment_id is None,
            s.local_text,
            s.text,
            s.fallback_reason,
            s.boundary_note,
        )
        for s in result.slots
    ]
    # Captured from the pinned standalone transport and aligned outputs. Also runs on shallow clones.
    assert request_digest({"requests": web_requests, "slots": web_slots}) == expected_digest
    with wave.open(str(wav), "rb") as audio:
        result.validate_mapping(raw, round(audio.getnframes() / 16), gaps)
    assert max(r["end_frame"] - r["start_frame"] for r in web_requests.values()) <= 105 * 16000
    if case == "halves":
        assert {s.half for s in result.slots} == {0, 1}
        assert result.slots[-1].fallback_reason == "prompt_blocked:SAFETY"
    if standalone is None:
        return
    ref = standalone

    class BodyCaptured(Exception):
        pass

    def intercept(cfg, headers, body, timeout, run):
        raise BodyCaptured(body)

    monkeypatch.setattr(ref, "_single_http_post", intercept)
    monkeypatch.setattr(ref, "silence_http_logs", lambda: None)

    def reply(cfg, headers, **kw):
        # Exercise the standalone's real HTTP-body builder with an intercepted transport.
        with pytest.raises(BodyCaptured) as captured_body:
            ref.call_gemini_chunk(cfg, headers, **kw)
        body = captured_body.value.args[0]
        parts = body["contents"][0]["parts"]
        payload = json.loads(parts[1]["text"])
        clip = base64.b64decode(parts[0]["inlineData"]["data"], validate=True)
        assert parts[0]["inlineData"]["mimeType"] == "audio/wav"
        key = kw["cache_key"]
        captured[key] = {
            "model": cfg.model,
            "location": cfg.location,
            "start_frame": int(kw["clip_start_ms"] * 16),
            "end_frame": int((kw["clip_start_ms"] + kw["duration_ms"]) * 16),
            "audio_sha256": hashlib.sha256(clip).hexdigest(),
            "system": body["systemInstruction"]["parts"][0]["text"],
            "payload": payload,
            "generation": body["generationConfig"],
        }
        half = int(key[-1]) if "_h" in key else None
        replies = saved_responses(case, half, [s["draft"] for s in payload["segments"]])
        return dict(replies[int(bool(kw.get("bypass_cache")))], elapsed_ms=0)

    baseline = ref.load_segments_from_whisper_json(raw.model_dump())
    original = ref.run_long90_pipeline(
        run_id="test",
        wav_path=wav,
        base_segs=baseline,
        cfg=ref.VertexConfig("offline"),
        opts=ref.EngineOptions(enable_gap_slots=gaps),
        headers_factory=lambda *a: {},
        call_fn=reply,
        log=lambda *a: None,
    )
    assert web_requests == captured

    reference_slots = [
        (
            s["chunk"],
            s["start_ms"],
            s["end_ms"],
            s["is_gap"],
            s["local_text"],
            s["long90_text"],
            s["fallback_reason"],
            s["boundary_note"],
        )
        for s in original["segments"]
    ]
    assert web_slots == reference_slots
