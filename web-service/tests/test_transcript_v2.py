import json
import math
import wave

import pytest

from stt_service.adapters.transcript_v2 import TranscriptFormatError, load_v2
from stt_service.domain.selection import SCORERS, SelectionConfig, WordScore, select_segments
from stt_service.hybrid import main

# Contract example (출력 계약 v1 §4) plus a second segment and a skipped id.
V2 = {
    "segments": [
        {
            "segment_id": 1,
            "tokens": [
                {"token_id": 8920, "nll": 0.1},
                {"token_id": 7822, "nll": 0.3},
                {"token_id": 22980, "nll": 0.2},
                {"token_id": 673, "nll": 0.4},
                {"token_id": 18855, "nll": 0.6},
            ],
            "words": [
                {
                    "start_sec": 1.5,
                    "end_sec": 3.0,
                    "text": "오늘",
                    "token_indices": [0, 1],
                    "nll": 0.2,
                },
                {
                    "start_sec": 3.0,
                    "end_sec": 10.0,
                    "text": "회의를",
                    "token_indices": [2, 3, 4],
                    "nll": 0.4,
                },
            ],
        },
        {"segment_id": 2, "tokens": [], "words": []},  # normal empty chunk
        {
            "segment_id": 4,  # id 3 dropped upstream
            "tokens": [{"token_id": 1, "nll": 2.0}],
            "words": [
                {
                    "start_sec": 15.0,
                    "end_sec": 16.0,
                    "text": "시작합니다.",
                    "token_indices": [0],
                    "nll": 2.0,
                }
            ],
        },
    ]
}


def test_load_builds_segments_from_word_times():
    segments, words = load_v2(V2)
    assert [s.segment_id for s in segments] == ["1", "4"]
    first = segments[0]
    assert (first.start_ms, first.end_ms) == (1500, 10000)
    assert first.local_text == first.text == first.original_text == "오늘 회의를"
    assert first.confidence.value == pytest.approx(0.32)  # mean of all token NLL, not of word means
    assert words["1"] == [WordScore("오늘", 0.2), WordScore("회의를", 0.4)]
    assert "2" not in words


@pytest.mark.parametrize(
    "broken",
    [
        {},
        {"segments": [{"segment_id": "1", "tokens": [], "words": []}]},
        {
            "segments": [
                {
                    "segment_id": 1,
                    "tokens": [],
                    "words": [{"start_sec": 2, "end_sec": 1, "text": "a", "nll": 0}],
                }
            ]
        },
        {
            "segments": [
                {
                    "segment_id": 1,
                    "tokens": [],
                    "words": [{"start_sec": 0, "end_sec": 1, "text": " ", "nll": 0}],
                }
            ]
        },
        {
            "segments": [
                {
                    "segment_id": 1,
                    "tokens": [],
                    "words": [{"start_sec": 0, "end_sec": 1, "text": "a", "nll": float("nan")}],
                }
            ]
        },
    ],
)
def test_bad_files_are_rejected(broken):
    with pytest.raises(TranscriptFormatError):
        load_v2(broken)


def test_word_scorer_uses_each_word_nll():
    segments, words = load_v2(V2)
    scored = SCORERS["nll_word"](segments[0], SelectionConfig(), words["1"])
    expected = 2 * (1 - math.exp(-0.2)) + 3 * (1 - math.exp(-0.4))
    assert scored.score == pytest.approx(expected)
    # segment-mean scorer differs: 5 chars x (1 - e^-0.32)
    assert SCORERS["nll"](segments[0], SelectionConfig()).score == pytest.approx(
        5 * (1 - math.exp(-0.32))
    )


def test_word_scorer_falls_back_without_words():
    segments, _ = load_v2(V2)
    config = SelectionConfig(scorer="nll_word")
    assert SCORERS["nll_word"](segments[0], config, None).score == pytest.approx(
        SCORERS["nll"](segments[0], config).score
    )


def test_select_with_words_prefers_uncertain_segment():
    segments, words = load_v2(V2)
    chosen = select_segments(segments, 1, SelectionConfig(scorer="nll_word"), words)
    assert [c.segment_id for c in chosen] == ["4"]


def test_cli_dry_run_reads_v2_transcript(tmp_path, capsys):
    audio = tmp_path / "a.wav"
    with wave.open(str(audio), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(bytes(32000 * 20))
    transcript = tmp_path / "t.json"
    transcript.write_text(json.dumps(V2, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "out.json"
    code = main(
        [
            "--audio",
            str(audio),
            "--transcript",
            str(transcript),
            "--budget",
            "0.5",
            "--dry-run",
            "--out",
            str(out),
        ]
    )
    assert code == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["selection"]["scorer"] == "nll_word"
    assert [w["segment_id"] for w in report["windows"]] == ["4"]
    assert "CLOVA 호출 없음" in capsys.readouterr().out
