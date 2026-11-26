import copy
import json

import pytest

from stt_service.domain.transcription import Transcript, strict_json


def example():
    return {
        "segments": [
            {
                "segment_id": 3,
                "tokens": [
                    {"token_id": 10, "nll": 0.2},
                    {"token_id": 11, "nll": 0.6},
                    {"token_id": 12, "nll": 3.0},
                ],
                "words": [
                    {
                        "start_sec": 0.10001,
                        "end_sec": 0.4,
                        "text": "오늘 회의를",
                        "token_indices": [0],
                        "nll": 0.2,
                    },
                    {
                        "start_sec": 0.4,
                        "end_sec": 0.9,
                        "text": "진행합니다.",
                        "token_indices": [0, 1],
                        "nll": 0.4,
                    },
                ],
            }
        ]
    }


def test_preserves_seconds_gaps_shared_bpe_unused_tokens_and_union_mean():
    value = example()
    parsed = Transcript.model_validate(strict_json(json.dumps(value).encode()))
    parsed.validate_duration(1)
    assert parsed.model_dump() == value
    assert parsed.segments[0].segment_id == 3
    assert parsed.segments[0].text == "오늘 회의를 진행합니다."
    # Shared token counted once; unused whitespace token excluded. Not word mean 0.3.
    assert parsed.segments[0].mean_token_nll == pytest.approx(0.4)
    assert Transcript.model_validate({"segments": []}).segments == []
    with pytest.raises(ValueError):
        parsed.validate_duration(0.8)


def test_finite_large_nll_mean_does_not_overflow():
    value = example()
    for token in value["segments"][0]["tokens"]:
        token["nll"] = 1e308
    for word in value["segments"][0]["words"]:
        word["nll"] = 1e308
    parsed = Transcript.model_validate(value)
    assert parsed.segments[0].mean_token_nll == 1e308


@pytest.mark.parametrize(
    "field,value",
    [
        ("start_sec", True),
        ("end_sec", float("inf")),
        ("end_sec", 0.1),
        ("text", " "),
        ("text", " 오늘"),
        ("text", "\ud800"),
        ("token_indices", []),
        ("token_indices", [0, 0]),
        ("token_indices", [1, 0]),
        ("token_indices", [-1]),
        ("token_indices", [True]),
        ("token_indices", [3]),
        ("nll", -1),
        ("nll", True),
        ("nll", 0.4),
        ("nll", float("nan")),
    ],
)
def test_invalid_word_contract(field, value):
    data = example()
    data["segments"][0]["words"][0][field] = value
    with pytest.raises(ValueError):
        Transcript.model_validate(data)


@pytest.mark.parametrize(
    "field,value", [("token_id", True), ("token_id", -1), ("nll", -0.1), ("nll", "0.2")]
)
def test_invalid_token_contract(field, value):
    data = example()
    data["segments"][0]["tokens"][0][field] = value
    with pytest.raises(ValueError):
        Transcript.model_validate(data)


@pytest.mark.parametrize(
    "mutation",
    [
        "id_bool",
        "id_zero",
        "empty_words",
        "empty_tokens",
        "extra",
        "overlap",
        "duplicate_id",
        "reversed_ids",
    ],
)
def test_segment_and_global_order_contract(mutation):
    data = example()
    segment = data["segments"][0]
    if mutation == "id_bool":
        segment["segment_id"] = True
    elif mutation == "id_zero":
        segment["segment_id"] = 0
    elif mutation.startswith("empty_"):
        segment[mutation.removeprefix("empty_")] = []
    elif mutation == "extra":
        data["status"] = "success"
    else:
        second = copy.deepcopy(segment)
        second["segment_id"] = (
            4 if mutation == "overlap" else 3 if mutation == "duplicate_id" else 2
        )
        if mutation != "overlap":
            for word in second["words"]:
                word["start_sec"] += 1
                word["end_sec"] += 1
        data["segments"].append(second)
    with pytest.raises(ValueError):
        Transcript.model_validate(data)


@pytest.mark.parametrize(
    "raw",
    [
        b'\xef\xbb\xbf{"segments":[]}',
        b'{"segments":[],"segments":[]}',
        b'{"x":NaN}',
        b'{"x":Infinity}',
        b"{}{}",
        b"\xff",
    ],
)
def test_strict_json_rejects_ambiguous_encoding_and_nonstandard_json(raw):
    with pytest.raises((ValueError, UnicodeError)):
        strict_json(raw)
