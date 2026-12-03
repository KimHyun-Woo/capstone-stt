"""Standalone `long90_v3` safety guards & pre-chunking gap-slot insertion (stdlib-only).

Zero external dependencies so teammates can import and unit-test directly from the repository:
  python docs/experiments/long90_v2/code/standalone/test_long90_guards_standalone.py

Implements P0 & P1 improvements validated on Blind 20 (355 calls), OOD_EDU_5 (59 calls),
real F221584 #2 half-drop, and far-field low-volume OOD recordings (47 calls):
  1. `dedup_whisper_repetitions`: collapses >=3 consecutive Whisper word n-gram or multi-char
     glued repetition loops to 1 occurrence while leaving normal speech & 2x emphasis intact.
  2. `validate_and_guard_segments_v3`:
     - Explicitly classifies `promptFeedback.blockReason` (`prompt_blocked:<reason>`).
     - Uses dedup draft lengths for LOWER truncation/per-segment drop guards (prevents
       false-positive rollback to Whisper hallucination loops).
     - Uses raw draft lengths for UPPER runaway-expansion guard (prevents false-positive
       rejection when Gemini replaces short repeated filler loops with real speech).
     - Enforces empty-wipeout safeguard (`raw >= 40` dropped to `""` unabsorbed).
     - Guards against severe self-repetition runaway inside Gemini's own output.
  3. `insert_gap_slots`: inserts synthetic empty-draft slots for >=min_gap_ms uncovered gaps
     BEFORE 90s chunk grouping so long gaps are not sliced across chunk boundaries.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

_NON_ALNUM_RE = re.compile(r"[^0-9A-Za-z가-힣]+")
_GLUED_LOOP_RE = re.compile(r"(.{2,15}?)\1{2,}")


@dataclass(frozen=True)
class SegmentSlot:
    start_ms: int
    end_ms: int
    local_text: str
    is_gap: bool = False


def normalize_alnum(text: str) -> str:
    """Keep only Korean Hangul, ASCII alphanumeric chars (lowercased) for length comparison."""
    return _NON_ALNUM_RE.sub("", text or "").lower()


def dedup_whisper_repetitions(text: str, *, min_repeats: int = 3, max_ngram: int = 16) -> str:
    """Collapse pathological Whisper repetition loops (>=3 consecutive identical word n-grams
    or >=3 consecutive multi-char glued loops) down to a single occurrence.
    """
    if not text or not text.strip():
        return text

    raw_tokens = text.split()
    if len(raw_tokens) >= min_repeats:
        norm_tokens = [normalize_alnum(t) or t for t in raw_tokens]
        out_tokens: list[str] = []
        i = 0
        n = len(raw_tokens)
        while i < n:
            collapsed = False
            max_k = min(max_ngram, (n - i) // min_repeats)
            for k in range(1, max_k + 1):
                unit = norm_tokens[i : i + k]
                if not any(unit):
                    continue
                reps = 1
                while (
                    i + (reps + 1) * k <= n
                    and norm_tokens[i + reps * k : i + (reps + 1) * k] == unit
                ):
                    reps += 1
                if reps >= min_repeats:
                    out_tokens.extend(raw_tokens[i : i + k])
                    i += reps * k
                    # Trim trailing truncated fragment of the same loop at segment end
                    rem = 0
                    while rem < k and i + rem < n and norm_tokens[i + rem] == unit[rem]:
                        rem += 1
                    if rem > 0 and i + rem == n:
                        i += rem
                    collapsed = True
                    break
            if not collapsed:
                out_tokens.append(raw_tokens[i])
                i += 1
        text = " ".join(out_tokens)

    def _collapse_glued(m: re.Match[str]) -> str:
        motif = m.group(1)
        if len(set(motif.replace(" ", ""))) >= 2:
            return motif
        return m.group(0)

    return _GLUED_LOOP_RE.sub(_collapse_glued, text)


def insert_gap_slots(
    segs: list[SegmentSlot],
    dur_ms: int,
    *,
    min_gap_ms: int = 4000,
    max_slot_ms: int = 16000,
) -> list[SegmentSlot]:
    """Insert synthetic empty-draft gap slots BEFORE 90s chunking to prevent boundary slicing."""
    out: list[SegmentSlot] = []

    def _append_gap(a_ms: int, b_ms: int) -> None:
        span = b_ms - a_ms
        if span <= 0 or span < min_gap_ms:
            return
        n_parts = max(1, (span + max_slot_ms - 1) // max_slot_ms)
        step = span / n_parts
        for k in range(n_parts):
            ga = int(round(a_ms + k * step))
            gb = int(round(a_ms + (k + 1) * step)) if k + 1 < n_parts else b_ms
            out.append(SegmentSlot(start_ms=ga, end_ms=gb, local_text="", is_gap=True))

    covered_until = 0
    for s in segs:
        _append_gap(covered_until, s.start_ms)
        out.append(s)
        covered_until = max(covered_until, s.end_ms)

    if segs:
        _append_gap(covered_until, dur_ms)

    return out


def validate_and_guard_segments_v3(
    draft_texts: list[str],
    rec: dict[str, Any],
    *,
    gap_flags: list[bool] | None = None,
) -> tuple[bool, str, list[str] | None]:
    """Validate segment-JSON output with asymmetric dedup lower bound, raw upper bound,
    explicit prompt-block classification, empty-wipeout safeguard, and output loop check.
    A recoverable blank returns (False, "empty_speech", aligned provider texts).
    Whole-response rejection returns None for the texts.
    """
    if rec.get("block_reason"):
        return False, f"prompt_blocked:{rec['block_reason']}", None
    if rec.get("parse_error"):
        return False, f"parse_error:{rec['parse_error']}", None
    if rec.get("finish_reason") != "STOP":
        return False, f"finish:{rec.get('finish_reason')}", None

    raw_segs = rec.get("segments")
    n = len(draft_texts)
    if not isinstance(raw_segs, list) or len(raw_segs) != n:
        got = len(raw_segs) if isinstance(raw_segs, list) else -1
        return False, f"seg_count_mismatch:{got}_vs_{n}", None

    by_id: dict[int, str] = {}
    for item in raw_segs:
        if not isinstance(item, dict) or "id" not in item or not isinstance(item.get("text"), str):
            return False, "invalid_seg_item", None
        sid = item["id"]
        if type(sid) is not int:
            return False, "non_int_id", None
        if sid in by_id or sid < 0 or sid >= n:
            return False, "id_out_of_range_or_dup", None
        by_id[sid] = item["text"].strip()

    if len(by_id) != n:
        return False, "missing_ids", None

    out_texts = [by_id[i] for i in range(n)]

    # A structurally valid but partially blank reply can salvage its other slots.
    # Score whole-response loss as before when a caller supplies only raw drafts,
    # when every speech slot is blank, or when multiple blank slots exceed 45% of chunk text.
    gaps = [False] * n if gap_flags is None else gap_flags
    speech_slots = [i for i, (draft, gap) in enumerate(zip(draft_texts, gaps, strict=True))
                    if not gap and draft.strip()]
    missing = [i for i in speech_slots if not out_texts[i]]
    raw_draft_lens = [len(normalize_alnum(t)) for t in draft_texts]
    dedup_draft_lens = [len(normalize_alnum(dedup_whisper_repetitions(t))) for t in draft_texts]
    total_draft_chars = sum(raw_draft_lens)
    missing_chars = sum(raw_draft_lens[i] for i in missing)
    # Keep the existing retry for widespread loss of substantial speech. For a
    # localized omission with remaining verified speech, check truncation on filled slots.
    if (
        gap_flags is not None
        and missing
        and len(missing) < len(speech_slots)
        and (
            len(missing) == 1
            or (all(raw_draft_lens[i] < 25 for i in missing) and missing_chars <= total_draft_chars * 0.45)
        )
    ):
        for i in missing:
            raw_draft_lens[i] = dedup_draft_lens[i] = 0
    out_lens = [len(normalize_alnum(t)) for t in out_texts]
    out_dedup_lens = [len(normalize_alnum(dedup_whisper_repetitions(t))) for t in out_texts]

    ln_raw = sum(raw_draft_lens)
    ln_dedup = sum(dedup_draft_lens)
    cn = sum(out_lens)
    cn_dedup = sum(out_dedup_lens)

    # 0. Reject severe repetition runaway inside Gemini's own output
    if cn >= 80 and (cn - cn_dedup) >= max(60, int(cn * 0.40)):
        return False, "output_repetition_loop", None

    # 1a. Whole-chunk LOWER bound uses dedup draft length (+ raw non-empty floor)
    if ln_dedup >= 20 and cn < ln_dedup * 0.55:
        return False, "chunk_severe_truncation", None
    if ln_raw >= 40 and cn < 10:
        return False, "chunk_severe_truncation", None

    # 1b. Whole-chunk UPPER bound uses raw draft length
    if cn > max(total_draft_chars * 2.2, total_draft_chars + 120):
        return False, "chunk_runaway_expansion", None

    # 2. Per-segment omission / tail-drop guard (dedup baseline + empty-wipeout safeguard)
    severe_drop_count = 0
    unabsorbed_large_drop = False
    for i in range(n):
        dl = dedup_draft_lens[i]
        rl = raw_draft_lens[i]
        ol = out_lens[i]
        neighbor_gain = 0
        if i > 0:
            neighbor_gain += max(0, out_lens[i - 1] - dedup_draft_lens[i - 1])
        if i + 1 < n:
            neighbor_gain += max(0, out_lens[i + 1] - dedup_draft_lens[i + 1])

        if dl >= 25 and ol < dl * 0.30:
            lost_chars = dl - ol
            if neighbor_gain < lost_chars * 0.50:
                severe_drop_count += 1
                if dl >= 40 and ol < dl * 0.20:
                    unabsorbed_large_drop = True
        elif rl >= 25 and ol == 0:
            if neighbor_gain < max(10, dl * 0.50):
                severe_drop_count += 1
                if rl >= 40:
                    unabsorbed_large_drop = True

    if severe_drop_count >= 2:
        return False, f"multi_seg_drop:{severe_drop_count}", None
    if unabsorbed_large_drop:
        return False, "large_seg_wipeout", None

    if missing:
        # False keeps a partially usable response out of the success cache.
        # Aligned texts distinguish it from structural failures, which return None.
        return False, "empty_speech", out_texts
    return True, "ok", out_texts
