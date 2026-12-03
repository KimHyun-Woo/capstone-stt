"""Standalone zero-dependency unit & adversarial tests for `long90_guards_standalone.py`.

Run directly with:
  python docs/experiments/long90_v2/code/standalone/test_long90_guards_standalone.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from long90_guards_standalone import (
    SegmentSlot,
    dedup_whisper_repetitions,
    insert_gap_slots,
    validate_and_guard_segments_v3,
)


def _rec(
    texts: list[str],
    *,
    finish_reason: str | None = "STOP",
    parse_error: str | None = None,
    block_reason: str | None = None,
) -> dict:
    return {
        "finish_reason": finish_reason,
        "parse_error": parse_error,
        "block_reason": block_reason,
        "segments": [{"id": i, "text": t} for i, t in enumerate(texts)],
    }


def test_core_v2_guards_preserved() -> None:
    # 1. Silent/short draft runaway hallucination MUST reject
    ok, reason, _ = validate_and_guard_segments_v3(["네"], _rec(["가" * 200]))
    assert not ok and reason == "chunk_runaway_expansion", (ok, reason)

    # 2. Severe chunk tail drop (<0.55x)
    drafts = ["가" * 70 for _ in range(7)]
    ok, reason, _ = validate_and_guard_segments_v3(drafts, _rec(["가" * 70] * 3 + [""] * 4))
    assert not ok and reason == "chunk_severe_truncation", (ok, reason)

    # 3. Multi-segment drop even when overall len_ratio >= 0.55
    ok, reason, _ = validate_and_guard_segments_v3(drafts, _rec(["가" * 70] * 5 + [""] * 2))
    assert not ok and reason.startswith("multi_seg_drop"), (ok, reason)

    # 4. Single large segment wipeout without neighbor absorption
    ok, reason, _ = validate_and_guard_segments_v3(drafts, _rec(["가" * 70] * 6 + ["가" * 5]))
    assert not ok and reason == "large_seg_wipeout", (ok, reason)

    # 5. Harmless boundary shift absorbed by neighbor SHOULD pass
    ok, reason, out = validate_and_guard_segments_v3(["가" * 50, "나" * 50], _rec(["가" * 90, "나" * 10]))
    assert ok and reason == "ok" and out is not None, (ok, reason)

    # 6. Duplicate ID / HTTP_ERROR / MAX_TOKENS
    bad = _rec(["가" * 40, "나" * 40])
    bad["segments"][1]["id"] = 0
    ok, reason, _ = validate_and_guard_segments_v3(["가" * 40, "나" * 40], bad)
    assert not ok and reason == "id_out_of_range_or_dup", (ok, reason)

    ok, reason, _ = validate_and_guard_segments_v3(
        ["가" * 40], _rec(["가" * 40], finish_reason="HTTP_ERROR", parse_error="http_exc:ReadTimeout")
    )
    assert not ok and reason.startswith("parse_error:http_exc"), (ok, reason)

    ok, reason, _ = validate_and_guard_segments_v3(["가" * 40], _rec(["가" * 40], finish_reason="MAX_TOKENS"))
    assert not ok and reason == "finish:MAX_TOKENS", (ok, reason)


def test_v3_p0_adversarial_guards() -> None:
    # 7. Explicit Vertex SAFETY block classification (takes priority over empty JSONDecodeError)
    ok, reason, _ = validate_and_guard_segments_v3(
        ["정상 초안 문장입니다"],
        _rec([], finish_reason=None, parse_error="json_error:JSONDecodeError", block_reason="SAFETY"),
    )
    assert not ok and reason == "prompt_blocked:SAFETY", (ok, reason)

    # 8. Real Whisper repetition loop cleaned up by Gemini MUST PASS (previously false-rejected!)
    loop_drafts = [
        "소리를 측정하는 단위가 있는데 " + "반복 구절 예시 " * 15,
        "반복 구절 예시 " * 20,
        "조용한 장소에서 기준을 정합니다.",
        "다른 반복 환각 문장입니다. " * 10,
    ]
    clean_outs = [
        "소리를 측정하는 단위가 있는데 기준 레벨이라고 합니다.",
        "전체적으로 듣는 소리의 기준은 0 dB입니다.",
        "아주 조용한 장소에서 기준을 정합니다.",
        "거기에 따라서 소리의 크기를 로그 스케일로 나타냅니다.",
    ]
    ok, reason, out = validate_and_guard_segments_v3(loop_drafts, _rec(clean_outs))
    assert ok and reason == "ok" and out == clean_outs, (ok, reason)

    # 9. Legitimate 2x emphatic repetition followed by tail drop MUST STILL REJECT
    emph = ["아주 중요합니다 아주 중요합니다 여러분 꼭 기억하세요 " + f"항목{i}" for i in range(6)]
    ok, reason, _ = validate_and_guard_segments_v3(emph, _rec(emph[:2] + [""] * 4))
    assert not ok and reason == "chunk_severe_truncation", (ok, reason)

    # 10. Normal Korean 0.47x half-drop MUST STILL REJECT
    normal = [f"오늘 강의에서는 청각 생리학과 주파수 분석 원리를 설명합니다 번호{i}" for i in range(8)]
    ok, reason, _ = validate_and_guard_segments_v3(normal, _rec(normal[:3] + ["오늘 강의에서는"] + [""] * 4))
    assert not ok and reason == "chunk_severe_truncation", (ok, reason)

    # 11. Repetition-loop segment wiped completely to "" unabsorbed MUST REJECT
    ok, reason, _ = validate_and_guard_segments_v3(
        ["반복 구절 예시 " * 15, "정상 두 번째 세그먼트가 여기 길게 들어 있습니다."],
        _rec(["", "정상 두 번째 세그먼트가 여기 길게 들어 있습니다."]),
    )
    assert not ok and reason in ("large_seg_wipeout", "chunk_severe_truncation"), (ok, reason)

    # 12. Repeated single-syllable Whisper loop replaced by real speech MUST PASS (upper bound uses raw)
    ok, reason, _ = validate_and_guard_segments_v3(
        ["으 " * 22, "정상 세그먼트입니다 " * 5],
        _rec(["제트 엔진 소리는 약 백 dB 정도 나오므로 청력 보호에 주의해야 합니다.", "정상 세그먼트입니다 " * 5]),
    )
    assert ok and reason == "ok", (ok, reason)

    # 13. Gemini's OWN output falling into a repetition loop MUST REJECT
    ok, reason, _ = validate_and_guard_segments_v3(
        ["정상 초안 " * 20],
        _rec(["환각 반복 출력 " * 25]),
    )
    assert not ok and reason == "output_repetition_loop", (ok, reason)

    # 14. All-blank chunk of short (<25 char) speech slots MUST reject for half-split retry
    short_5 = ["네 맞아요", "그렇습니다", "알겠습니다", "다음으로", "넘어가죠"]
    ok, reason, out = validate_and_guard_segments_v3(
        short_5, _rec([""] * 5), gap_flags=[False] * 5
    )
    assert not ok and reason == "chunk_severe_truncation" and out is None, (ok, reason, out)

    # 15. Multiple short (<25 char) blank slots losing >45% of chunk chars MUST still reject
    short_mix = ["짧은 발화입니다 일번", "짧은 발화입니다 이번", "짧은 발화입니다 삼번", "짧은 발화입니다 사번", "남은 발화입니다 오번"]
    ok, reason, out = validate_and_guard_segments_v3(
        short_mix, _rec(["", "", "", "", short_mix[-1]]), gap_flags=[False] * 5
    )
    assert not ok and reason == "chunk_severe_truncation" and out is None, (ok, reason, out)


def test_p1_gap_slot_insertion() -> None:
    # 16. Pre-chunking >=4s gap insertion & >16s gap sub-splitting
    segs = [
        SegmentSlot(1000, 10000, "첫 구간"),
        SegmentSlot(24000, 34000, "둘째 구간"),  # 14s gap -> 1 gap slot
        SegmentSlot(36000, 45000, "셋째 구간"),  # 2s gap -> ignored
        SegmentSlot(70000, 80000, "넷째 구간"),  # 25s gap -> 2 split gap slots (<=16s each)
    ]
    out = insert_gap_slots(segs, dur_ms=85000, min_gap_ms=4000, max_slot_ms=16000)
    gaps = [s for s in out if s.is_gap]
    # Expected gaps: [10s-24s] (1), [45s-70s] (2), [80s-85s] trailing (1) = 4 gap slots
    assert len(gaps) == 4, gaps
    assert all(g.local_text == "" for g in gaps)
    assert all(g.end_ms - g.start_ms <= 16000 for g in gaps)
    assert dedup_whisper_repetitions("정상 문장입니다") == "정상 문장입니다"


if __name__ == "__main__":
    test_core_v2_guards_preserved()
    test_v3_p0_adversarial_guards()
    test_p1_gap_slot_insertion()
    print("ALL_15_STANDALONE_LONG90_V3_GUARD_TESTS_PASSED")
