import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from stt_service.adapters.engines.clova import ClovaClient, parse_recognition
from stt_service.clova_batch_compare import replay_responses, timeline
from stt_service.domain.clova_batch import BatchClip, ClipPiece
from stt_service.domain.clova_mapping import assign_response

CLIP = BatchClip(
    (
        ClipPiece("a", 100, 110, 0),
        ClipPiece("b", 310, 320, 10),
        ClipPiece(None, 320, 325, 20),
        ClipPiece("c", 325, 335, 25),
    )
)


def assigned(segments):
    return assign_response(CLIP, parse_recognition({"result": "COMPLETED", "segments": segments}))


def test_crossing_without_words_blocks_only_touched_segments():
    rows = assigned(
        [
            {"start": 0, "end": 3, "text": "일부"},
            {"start": 4, "end": 15, "text": "경계 발화"},
            {"start": 20, "end": 24, "text": "공백 속 소리"},
            {"start": 25, "end": 28, "text": "세"},
            {"start": 28, "end": 35, "text": "번째"},
        ]
    )
    assert rows["a"].state == rows["b"].state == "mapping_failed"
    assert rows["c"].replacement == "세 번째"


def test_crossing_words_preserve_exact_surface_and_boundary():
    rows = assigned(
        [
            {
                "start": 0,
                "end": 19,
                "text": "가나다, 라",
                "words": [[0, 4, "가"], [4, 10, "나다,"], [10, 19, "라"]],
            }
        ]
    )
    assert rows["a"].replacement == "가나다,"
    assert rows["b"].replacement == "라"
    assert rows["c"].state == "empty"


@pytest.mark.parametrize(
    "words",
    [
        [[0, 5, "가"], [10, 19, "틀림"]],
        [[0, 5, "가"], [4, 19, "나"]],
        [[0, 5, "가"]],
        [[False, 5, "가"]],
    ],
)
def test_insufficient_word_evidence_keeps_locals(words):
    rows = assigned([{"start": 0, "end": 19, "text": "가 나", "words": words}])
    assert rows["a"].state == rows["b"].state == "mapping_failed"
    assert rows["c"].state == "empty"


@pytest.mark.parametrize(
    "body",
    [
        {"text": "시각 없음"},
        {"text": "시각 없는 발화", "segments": [{"start": 0, "end": 10, "text": ""}]},
        {"segments": [{"start": True, "end": 10, "text": "하나"}]},
        {"segments": [{"start": 0, "end": 36, "text": "하나"}]},
        {"text": "하나 더", "segments": [{"start": 0, "end": 10, "text": "하나"}]},
    ],
)
def test_unreliable_alignment_falls_back_for_batch(body):
    rec = parse_recognition({"result": "COMPLETED", **body})
    assert all(v.state == "mapping_failed" for v in assign_response(CLIP, rec).values())
    assert assign_response(BatchClip(CLIP.pieces[:1]), rec)["a"].replacement == rec.text


@pytest.mark.parametrize("end", [10, None])
def test_single_target_retains_full_text_when_segments_omit_words(end):
    rec = parse_recognition(
        {
            "result": "COMPLETED",
            "text": "alpha beta",
            "segments": [{"start": 0, "end": end, "text": "alpha"}],
        }
    )
    assert assign_response(BatchClip(CLIP.pieces[:1]), rec)["a"].replacement == "alpha beta"
    assert all(v.state == "mapping_failed" for v in assign_response(CLIP, rec).values())


def test_out_of_range_tail_preserves_independent_assignment():
    clip = BatchClip((ClipPiece("a", 0, 1000, 0), ClipPiece("b", 1400, 2400, 1000)))
    rec = parse_recognition(
        {
            "result": "COMPLETED",
            "segments": [
                {"start": 0, "end": 1000, "text": "첫째"},
                {"start": 1000, "end": 2001, "text": "둘째"},
            ],
        }
    )
    rows = assign_response(clip, rec)
    assert rows["a"].replacement == "첫째"
    assert rows["b"].state == "mapping_failed"


def test_unordered_fragments_in_one_segment_leave_other_segments_empty():
    rows = assigned([{"start": 3, "end": 8, "text": "하나"}, {"start": 0, "end": 4, "text": "둘"}])
    assert rows["a"].state == "mapping_failed"
    assert rows["b"].state == rows["c"].state == "empty"


def test_overlapping_responses_invalidate_shared_evidence_only():
    rows = assigned(
        [
            {"start": 0, "end": 10, "text": "첫째"},
            {"start": 9, "end": 20, "text": "둘째"},
            {"start": 25, "end": 35, "text": "셋째"},
        ]
    )
    assert rows["a"].state == rows["b"].state == "mapping_failed"
    assert rows["c"].replacement == "셋째"


def test_real_adapter_entrypoint_retains_times():
    body = {"result": "COMPLETED", "segments": [{"start": 0, "end": 10, "text": "하나"}]}
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=body))
    result = ClovaClient("https://example.test", "example", transport=transport).transcribe_once(
        b"audio"
    )
    assert result.error is None and result.text == "하나"
    assert result.segments == parse_recognition(body).segments


def test_saved_multi_clip_replay_keeps_uncertain_local_and_rejects_wrong_job(tmp_path):
    result = SimpleNamespace(
        job_id=uuid4(),
        segments=[
            SimpleNamespace(segment_id=s, start_ms=i * 20, end_ms=i * 20 + 10, local_text=s)
            for i, s in enumerate(("a", "b", "c", "d"))
        ],
    )
    manifest = timeline("continuous", [CLIP], str(result.job_id))
    file = tmp_path / "clip-0001.json"
    file.write_text(
        json.dumps(
            {
                "result": "COMPLETED",
                "segments": [
                    {"start": 0, "end": 14, "text": "경계"},
                    {"start": 25, "end": 35, "text": "교정"},
                ],
            }
        ),
        encoding="utf-8",
    )
    report = replay_responses(tmp_path, result, manifest, [CLIP])
    assert report["text"] == "a\nb\n교정\nd"
    assert [r["state"] for r in report["segments"]] == [
        "mapping_failed",
        "mapping_failed",
        "replaced",
        "not_selected",
    ]
    file.write_text('{"result":"FAILED"}', encoding="utf-8")
    assert replay_responses(tmp_path, result, manifest, [CLIP])["segments"][2]["state"] == "failed"
    with pytest.raises(ValueError):
        replay_responses(tmp_path, result, manifest | {"job_id": str(uuid4())}, [CLIP])
