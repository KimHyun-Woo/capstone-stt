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
    seen = []

    def handler(req):
        seen.append(req.content.decode("utf-8", errors="ignore"))
        return httpx.Response(
            200, json={"result": "COMPLETED", "segments": [{"start": 0, "end": 10, "text": "하나"}]}
        )

    transport = httpx.MockTransport(handler)
    client = ClovaClient("https://example.test", "example", transport=transport)
    result = client.transcribe_once(b"audio")
    assert result.error is None and result.text == "하나"
    assert result.segments == parse_recognition(
        {"result": "COMPLETED", "segments": [{"start": 0, "end": 10, "text": "하나"}]}
    ).segments
    assert '"wordAlignment": false' in seen[0]

    client.transcribe_once(b"audio", word_alignment=True)
    assert '"wordAlignment": true' in seen[1]


def test_crossing_word_resolves_adjacent_overlap_and_rejects_gap_or_multi_span():
    # Majority overlap across a zero-gap splice assigns each word without discarding segments.
    rows = assigned(
        [
            {
                "start": 0,
                "end": 19,
                "text": "가나다, 라",
                "words": [[0, 4, "가"], [4, 11, "나다,"], [11, 19, "라"]],
            }
        ]
    )
    assert rows["a"].replacement == "가나다,"
    assert rows["b"].replacement == "라"

    # Majority inside piece b beats minor spillover into the adjacent silence gap.
    rows_gap_minor = assigned(
        [{"start": 10, "end": 21, "text": "하나 둘", "words": [[10, 15, "하나"], [15, 21, "둘"]]}]
    )
    assert rows_gap_minor["b"].replacement == "하나 둘"

    # Majority inside the silence gap stays mapping_failed.
    rows_gap_major = assigned(
        [{"start": 10, "end": 24, "text": "하나 둘", "words": [[10, 19, "하나"], [19, 24, "둘"]]}]
    )
    assert rows_gap_major["b"].state == "mapping_failed"

    # A single word spanning 3+ pieces stays mapping_failed.
    rows_wide = assigned(
        [{"start": 0, "end": 30, "text": "긴단어", "words": [[5, 27, "긴단어"]]}]
    )
    assert rows_wide["a"].state == rows_wide["b"].state == rows_wide["c"].state == "mapping_failed"


def test_clova_stage_enables_word_alignment_only_for_multi_segment_clips(tmp_path):
    from conftest import wave_bytes

    from stt_service.adapters.engines.clova_web import ClovaStage
    from stt_service.domain.clova import ClovaTarget
    from stt_service.domain.clova_batch import plan_clips

    wav = tmp_path / "sample.wav"
    wav.write_bytes(wave_bytes(5))
    seen = []

    def handler(req):
        seen.append(req.content.decode("utf-8", errors="ignore"))
        return httpx.Response(200, json={"result": "COMPLETED", "text": "확인"})

    client = ClovaClient("https://example.test", "example", transport=httpx.MockTransport(handler))
    t1 = ClovaTarget(window_id="w0001", segment_id="s1", start_ms=0, end_ms=1000)
    t2 = ClovaTarget(window_id="w0002", segment_id="s2", start_ms=1000, end_ms=2000)
    (single_clip,) = plan_clips("individual", ["s1"], [t1], ())
    (multi_clip,) = plan_clips("concatenated", ["s1", "s2"], [t1, t2], ())

    ClovaStage._send(client, wav, t1, single_clip)
    ClovaStage._send(client, wav, t1, multi_clip)
    assert '"wordAlignment": false' in seen[0]
    assert '"wordAlignment": true' in seen[1]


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
