"""Zero-KRW unit tests for `run_gemini_longchunk_v2` guards and parallel half-split retry."""

from __future__ import annotations

import sys
import types
from dataclasses import dataclass
from pathlib import Path
from unittest import mock

EXP_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(EXP_ROOT))

import run_gemini_longchunk_v2 as v2


@dataclass
class FakeSeg:
    start_ms: int
    end_ms: int
    local_text: str


def _make_ok_rec(texts: list[str], finish_reason: str = "STOP", parse_error: str | None = None) -> dict:
    return {
        "finish_reason": finish_reason,
        "parse_error": parse_error,
        "segments": [{"id": i, "text": t} for i, t in enumerate(texts)],
        "prompt_tokens": 100,
        "audio_tokens": 80,
        "text_tokens": 20,
        "output_tokens": 50,
        "thoughts_tokens": 0,
        "elapsed_ms": 100.0,
    }


def test_guards() -> None:
    # 1. Silent/short draft runaway hallucination MUST be rejected (previous bug!)
    ok, reason, _ = v2.validate_and_guard_segments(
        ["네"],
        _make_ok_rec(["가" * 200]),
    )
    assert not ok and reason == "chunk_runaway_expansion", (ok, reason)

    # 2. Severe chunk tail drop (<0.55x)
    drafts = ["가" * 70 for _ in range(7)]
    ok, reason, _ = v2.validate_and_guard_segments(
        drafts,
        _make_ok_rec(["가" * 70, "가" * 70, "가" * 70, "", "", "", ""]),
    )
    assert not ok and reason == "chunk_severe_truncation", (ok, reason)

    # 3. Multi-segment drop even when overall len_ratio >= 0.55 (e.g., 5/7 kept = 0.71x, 2 tail segs empty)
    ok, reason, _ = v2.validate_and_guard_segments(
        drafts,
        _make_ok_rec(["가" * 70, "가" * 70, "가" * 70, "가" * 70, "가" * 70, "", ""]),
    )
    assert not ok and reason.startswith("multi_seg_drop"), (ok, reason)

    # 4. Single large segment wipeout without neighbor absorption
    ok, reason, _ = v2.validate_and_guard_segments(
        drafts,
        _make_ok_rec(["가" * 70, "가" * 70, "가" * 70, "가" * 70, "가" * 70, "가" * 70, "가" * 5]),
    )
    assert not ok and reason == "large_seg_wipeout", (ok, reason)

    # 5. Harmless boundary shift absorbed by neighbor SHOULD pass
    ok, reason, out = v2.validate_and_guard_segments(
        ["가" * 50, "나" * 50],
        _make_ok_rec(["가" * 90, "나" * 10]),
    )
    assert ok and reason == "ok" and out is not None, (ok, reason)

    # 6. Duplicate/missing ID mismatch & HTTP_ERROR & MAX_TOKENS
    bad_id_rec = _make_ok_rec(["가" * 40, "나" * 40])
    bad_id_rec["segments"][1]["id"] = 0
    ok, reason, _ = v2.validate_and_guard_segments(["가" * 40, "나" * 40], bad_id_rec)
    assert not ok and reason == "id_out_of_range_or_dup", (ok, reason)

    ok, reason, _ = v2.validate_and_guard_segments(
        ["가" * 40],
        _make_ok_rec(["가" * 40], finish_reason="HTTP_ERROR", parse_error="http_exc:ReadTimeout"),
    )
    assert not ok and reason.startswith("parse_error:http_exc"), (ok, reason)

    ok, reason, _ = v2.validate_and_guard_segments(
        ["가" * 40],
        _make_ok_rec(["가" * 40], finish_reason="MAX_TOKENS"),
    )
    assert not ok and reason == "finish:MAX_TOKENS", (ok, reason)


def test_parallel_half_split_retry() -> None:
    segs = [FakeSeg(i * 15000, (i + 1) * 15000, f"세그먼트{i}" + "가" * 40) for i in range(6)]

    # Case A: primary tail-drops, BOTH halves recover in parallel
    def fake_call_full_recover(cfg, hf, *, cache_key, seg_payloads, **kwargs):
        if cache_key.endswith("_c02"):
            return _make_ok_rec([s["draft"] if i < 2 else "" for i, s in enumerate(seg_payloads)])
        return _make_ok_rec([s["draft"] + "수정" for s in seg_payloads])

    with mock.patch.object(v2, "slice_wav_bytes", return_value=b"RIFFfake"), mock.patch.object(
        v2, "call_gemini_v2", side_effect=fake_call_full_recover
    ):
        res = v2._process_chunk_with_half_retry(
            None,
            None,
            fid="TEST",
            ci=2,
            ch_segs=segs,
            wav_16k=Path("fake.wav"),
            s_ms=0,
            e_ms=90000,
            ctx_before="",
            ctx_after="",
        )
    assert not res["primary_ok"] and res["primary_reason"] == "chunk_severe_truncation", res
    assert res["retry_used"] and res["final_status"] == "retry_full_ok", res
    assert res["retry_recovered_halves"] == 2 and res["retry_failed_halves"] == 0, res
    assert len(res["final_texts"]) == 6 and all(t.endswith("수정") for t in res["final_texts"]), res

    # Case B: primary HTTP_ERROR, left half recovers, right half fails -> partial fallback to draft ONLY on right half
    def fake_call_partial(cfg, hf, *, cache_key, seg_payloads, **kwargs):
        if cache_key.endswith("_c02"):
            return _make_ok_rec([], finish_reason="HTTP_ERROR", parse_error="http_exc:ReadTimeout")
        if cache_key.endswith("_h0"):
            return _make_ok_rec([s["draft"] + "좌수정" for s in seg_payloads])
        return _make_ok_rec([], finish_reason="HTTP_ERROR", parse_error="http_status:503")

    with mock.patch.object(v2, "slice_wav_bytes", return_value=b"RIFFfake"), mock.patch.object(
        v2, "call_gemini_v2", side_effect=fake_call_partial
    ):
        res2 = v2._process_chunk_with_half_retry(
            None,
            None,
            fid="TEST",
            ci=2,
            ch_segs=segs,
            wav_16k=Path("fake.wav"),
            s_ms=0,
            e_ms=90000,
            ctx_before="",
            ctx_after="",
        )
    assert res2["final_status"] == "retry_partial_ok", res2
    assert res2["retry_recovered_halves"] == 1 and res2["retry_failed_halves"] == 1, res2
    assert all(t.endswith("좌수정") for t in res2["final_texts"][:3]), res2["final_texts"]
    assert res2["final_texts"][3:] == [s.local_text for s in segs[3:]], res2["final_texts"]


if __name__ == "__main__":
    test_guards()
    test_parallel_half_split_retry()
    print("ALL_LONG90_V2_GUARD_AND_RETRY_TESTS_PASSED")
