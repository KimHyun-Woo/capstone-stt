"""Offline Long90 window, request and alignment rules from long90_engine.py at ad48368."""

import io
import math
import re
import wave
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from .long90_guards import SegmentSlot, validate_and_guard_segments_v3

SEGMENTS_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "required": ["segments"],
    "properties": {
        "segments": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "required": ["id", "text"],
                "properties": {
                    "id": {"type": "INTEGER"},
                    "text": {"type": "STRING"},
                },
            },
        }
    },
}

SYSTEM_PROMPT_V2 = (
    "You are a conservative, audio-grounded Korean speech-to-text verifier. "
    "Listen carefully to the ENTIRE attached audio clip from start to finish and verify each segment in `segments` "
    "against its time range (`rel_start_sec` to `rel_end_sec`) and `draft`. "
    "`context_before` and `context_after` are provided ONLY for domain vocabulary and continuity.\n"
    "CRITICAL RULES:\n"
    "1. MINIMAL EDITS ONLY: Fix ONLY clear misrecognitions (wrong nouns, verbs, domain terms, proper nouns, "
    "numbers, English words) and restore clearly audible omitted words/clauses. "
    "If a span is muffled, noisy, overlapping, or uncertain, KEEP `draft` as-is — NEVER guess, invent, "
    "paraphrase, or expand extra words that are not clearly spoken.\n"
    "2. PRESERVE NUMBERS & ENGLISH: Keep Arabic digits (e.g., 1, 2, 3, 10) already in `draft` as Arabic digits; "
    "NEVER convert digits in `draft` into Korean numeral words (일/이/삼/한/두/세 etc.). "
    "Do not add unnecessary commas inside numbers. Preserve accurate English terms.\n"
    "3. NO EXCESS FILLERS OR STUTTERS: Do NOT add immediate word repetitions/stutters or unnecessary extra "
    "hesitation fillers (어, 음, 아, 에, 그, 저, 네, 예, 뭐, 막, 이제, 좀, 약간, 그러니까) that are not clearly "
    "needed or not already in `draft`.\n"
    "4. EXACT SEGMENT ALIGNMENT & ZERO OMISSION: Return ALL segments with the EXACT same `id` list (`0` to `N-1`) "
    "in order. NEVER summarize, skip, shorten, drop the tail, or leave any spoken segment empty.\n"
    "5. NO BOUNDARY DUPLICATION: NEVER copy words from `context_before` or `context_after`, and ensure every "
    "spoken word appears in EXACTLY ONE segment (do not repeat boundary words across adjacent segments).\n"
    '6. Output ONLY valid JSON matching the schema: {"segments": [{"id": 0, "text": "..."}, ...]}.'
)

SYSTEM_PROMPT_V3_GAP = (
    SYSTEM_PROMPT_V2
    + '\n7. EMPTY-DRAFT GAP SLOTS: If a segment has `"draft": ""` and `"is_gap": true`, it marks a time span '
    "missed by the first-pass ASR. Listen carefully ONLY to its time range (`rel_start_sec` to `rel_end_sec`): "
    "transcribe ONLY clearly audible speech spoken strictly within that time range. "
    "If that span is silent, background/room noise, non-speech, or its words are already covered by an adjacent "
    'segment, return `""` (an empty string) — NEVER invent speech or duplicate adjacent segments.'
)


@dataclass(frozen=True)
class EngineOptions:
    target_chunk_sec: float = 90.0
    max_chunk_sec: float = 105.0
    min_gap_ms: int = 4000
    max_gap_slot_ms: int = 16000
    max_output_tokens: int = 2560
    half_max_output_tokens: int = 1536


def _frame_ms(frame: int) -> int | float:
    # A 16 kHz frame is exactly 1/16 ms. Keep whole milliseconds as ints in cache keys.
    return frame // 16 if frame % 16 == 0 else frame / 16


def _max_frames(seconds: float) -> int:
    if not math.isfinite(seconds) or seconds < 1 / 16000:
        raise ValueError("max_chunk_sec must allow at least one audio frame")
    return int(Decimal(str(seconds)) * 16000)


def wav_duration_ms(wav_path: Path) -> int | float:
    with wave.open(str(wav_path), "rb") as wf:
        if (wf.getframerate(), wf.getnchannels(), wf.getsampwidth()) != (16000, 1, 2):
            raise ValueError("Expected 16kHz mono 16-bit WAV")
        return _frame_ms(wf.getnframes())


def slice_wav_bytes(wav_path: Path, start_ms: float, end_ms: float) -> bytes:
    """Slice [start_ms, end_ms) from a 16kHz mono 16-bit WAV into in-memory WAV bytes."""
    with wave.open(str(wav_path), "rb") as src:
        sr = src.getframerate()
        nch = src.getnchannels()
        sw = src.getsampwidth()
        if (sr, nch, sw) != (16000, 1, 2):
            raise ValueError(f"Expected 16kHz mono 16-bit WAV, got ({sr}, {nch}, {sw})")
        total = src.getnframes()
        f0, f1 = int(start_ms * 16), int(end_ms * 16)
        if not 0 <= f0 < f1 <= total:
            raise ValueError("Planned clip lies outside the WAV")
        src.setpos(f0)
        frames = src.readframes(f1 - f0)
        if len(frames) != (f1 - f0) * sw:
            raise ValueError("Incomplete WAV frame data for planned clip")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as dst:
        dst.setnchannels(1)
        dst.setsampwidth(2)
        dst.setframerate(16000)
        dst.writeframes(frames)
    return buf.getvalue()


def _near_vad_silence(
    t_sec: float, vad_regions: list[dict[str, Any]], tol_sec: float = 0.35
) -> tuple[bool, float]:
    if not vad_regions:
        return False, 0.0
    for i in range(len(vad_regions) - 1):
        g_start = float(vad_regions[i]["end_sec"])
        g_end = float(vad_regions[i + 1]["start_sec"])
        gap = g_end - g_start
        if gap > 0 and g_start - tol_sec <= t_sec <= g_end + tol_sec:
            return True, gap
    return False, 0.0


def _split_words_smart(
    words: list[dict[str, Any]],
    vad_regions: list[dict[str, Any]],
    max_sec: float = 15.0,
) -> list[list[dict[str, Any]]]:
    if not words:
        return []
    if float(words[-1]["end_sec"]) - float(words[0]["start_sec"]) <= max_sec:
        return [words]

    groups: list[list[dict[str, Any]]] = []
    start_idx = 0
    n = len(words)
    while start_idx < n:
        t0 = float(words[start_idx]["start_sec"])
        if float(words[-1]["end_sec"]) - t0 <= max_sec:
            groups.append(words[start_idx:])
            break
        limit = start_idx + 1
        while limit < n and float(words[limit]["end_sec"]) - t0 <= max_sec:
            limit += 1
        if limit <= start_idx + 1:
            groups.append([words[start_idx]])
            start_idx += 1
            continue

        tail_end = float(words[-1]["end_sec"])
        two_way = [
            k
            for k in range(start_idx + 1, limit + 1)
            if k < n and (tail_end - float(words[k]["start_sec"])) <= max_sec
        ]
        cands = (
            two_way
            if two_way
            else [
                k
                for k in range(start_idx + 1, limit + 1)
                if k < n and (float(words[k - 1]["end_sec"]) - t0) >= 3.5
            ]
        )
        if not cands:
            cands = [limit] if limit < n else [n]

        best_k = cands[-1]
        best_score = -1e9
        for k in cands:
            if k >= n:
                continue
            left_dur = float(words[k - 1]["end_sec"]) - t0
            t_cut = 0.5 * (float(words[k - 1]["end_sec"]) + float(words[k]["start_sec"]))
            w_gap = max(0.0, float(words[k]["start_sec"]) - float(words[k - 1]["end_sec"]))
            sent_end = str(words[k - 1].get("text", "")).rstrip().endswith((".", "?", "!"))
            near_sil, sil_dur = _near_vad_silence(t_cut, vad_regions, tol_sec=0.35)
            score = 0.0
            if sent_end and near_sil:
                score += 120.0 + min(sil_dur, 2.0) * 15.0
            elif near_sil:
                score += 65.0 + min(sil_dur, 2.0) * 15.0
            elif sent_end:
                score += 55.0
            score += min(w_gap, 2.0) * 10.0
            if two_way:
                right_dur = tail_end - float(words[k]["start_sec"])
                score -= abs(left_dur - right_dur) * 0.4
            else:
                score += left_dur * 0.5
            if score > best_score:
                best_score = score
                best_k = k

        groups.append(words[start_idx:best_k])
        start_idx = best_k
    return groups


def group_segments_into_chunks(
    segs: list[SegmentSlot],
    *,
    target_sec: float = 90.0,
    max_sec: float = 105.0,
    gap_ms: int = 4000,
    audio_end_ms: float | None = None,
) -> list[list[SegmentSlot]]:
    """Keep every draft intact and split at long uncovered gaps or the duration limit."""
    cap_ms = _frame_ms(_max_frames(max_sec))
    if not math.isfinite(target_sec) or target_sec <= 0:
        raise ValueError("target_chunk_sec must be positive and finite")
    if gap_ms < 500:
        raise ValueError("min_gap_ms must be >= 500 to avoid splitting on brief pauses")
    chunks: list[list[SegmentSlot]] = []
    cur: list[SegmentSlot] = []
    end_ms = 0
    last_start = 0
    for seg in segs:
        stop = seg.end_ms
        if audio_end_ms is not None:
            if stop > math.ceil(audio_end_ms):
                raise ValueError(f"Segment ending at {stop} ms lies outside the WAV")
            stop = min(stop, audio_end_ms)
        if not last_start <= seg.start_ms < stop:
            raise ValueError("Expected ordered, nonempty segment ranges within the WAV")
        if stop - seg.start_ms > cap_ms:
            raise ValueError(
                f"Segment at {seg.start_ms}–{seg.end_ms} ms exceeds max_chunk_sec={max_sec}"
            )
        if cur:
            span_ms = max(end_ms, stop) - cur[0].start_ms
            target_reached = end_ms - cur[0].start_ms >= target_sec * 1000
            if (
                seg.start_ms - end_ms >= max(1, gap_ms)
                or span_ms > cap_ms
                or (target_reached and span_ms > (target_sec + 5) * 1000)
            ):
                chunks.append(cur)
                cur = []
        end_ms = max(end_ms, stop) if cur else stop
        last_start = seg.start_ms
        cur.append(seg)
    if cur:
        if (
            chunks
            and end_ms - cur[0].start_ms < 25000
            and cur[0].start_ms - max(s.end_ms for s in chunks[-1]) < max(1, gap_ms)
            and end_ms - chunks[-1][0].start_ms <= cap_ms
        ):
            chunks[-1].extend(cur)
        else:
            chunks.append(cur)
    return chunks


def _clip_windows(
    groups: list[list[SegmentSlot]], start_ms: float, end_ms: float, opts: EngineOptions
) -> list[tuple[float, float]]:
    """Allocate context in frame units, preserving each group's entire speech span."""
    first, last = int(start_ms * 16), int(end_ms * 16)
    cap = _max_frames(opts.max_chunk_sec)
    context = max(0, opts.min_gap_ms * 8)  # At most half the uncovered-gap threshold per side.
    spans = [
        (group[0].start_ms * 16, min(last, max(s.end_ms for s in group) * 16)) for group in groups
    ]
    windows = []
    for i, (start, stop) in enumerate(spans):
        room = cap - (stop - start)
        if room < 0 or not first <= start < stop <= last:
            raise ValueError("Segment span exceeds the planned clip bounds")
        left = start - first if i == 0 else (start - spans[i - 1][1]) // 2
        right = last - stop if i + 1 == len(spans) else (spans[i + 1][0] - stop + 1) // 2
        left, right = max(0, min(left, context)), max(0, min(right, context))
        left = min(left, max(room // 2, room - right))
        right = min(right, room - left)
        windows.append((_frame_ms(start - left), _frame_ms(stop + right)))
    return windows


def _make_seg_payloads(
    segs: list[SegmentSlot], clip_start_ms: float, duration_ms: float
) -> list[dict[str, Any]]:
    out = []
    for idx, s in enumerate(segs):
        item: dict[str, Any] = {
            "id": idx,
            "rel_start_sec": max(0, s.start_ms - clip_start_ms) / 1000,
            "rel_end_sec": min(duration_ms, s.end_ms - clip_start_ms) / 1000,
            "draft": s.local_text,
        }
        if s.is_gap:
            item["is_gap"] = True
        out.append(item)
    return out


def _check_response(slots: list[SegmentSlot], rec: dict):
    return validate_and_guard_segments_v3(
        [s.local_text for s in slots], rec, gap_flags=[s.is_gap for s in slots]
    )


def _resolve_response(slots: list[SegmentSlot], rec: dict):
    ok, reason, texts = _check_response(slots, rec)
    if texts is None:
        return reason, None, [reason] * len(slots)
    reasons = [None] * len(slots)
    if not ok:
        for i, slot in enumerate(slots):
            if not slot.is_gap and slot.local_text.strip() and not texts[i]:
                texts[i] = slot.local_text
                reasons[i] = reason
    return reason, texts, reasons


def _realign_empty_neighbors(segs, texts, reasons, max_gap_ms):
    """Remove a moved phrase only if the adjacent draft independently confirms the remainder."""
    notes = [None] * len(segs)

    def words(text):
        return [word.strip("\"'()[].,!?。！？").casefold() for word in text.split()]

    def _merge_note(current_note: str | None, new_note: str) -> str:
        if current_note is None or current_note == new_note:
            return new_note
        return "boundary_realigned_and_review"

    for i, reason in enumerate(reasons):
        if reason != "empty_speech":
            continue
        moved = words(segs[i].local_text)
        if not any(moved):
            continue
        for j in (i - 1, i + 1):
            if not 0 <= j < len(segs) or reasons[j] is not None:
                continue
            if segs[max(i, j)].start_ms - segs[min(i, j)].end_ms > max_gap_ms:
                continue
            original = words(segs[j].local_text)
            current = words(texts[j])
            n = len(moved)
            edge = slice(-n, None) if j < i else slice(0, n)
            if current[edge] != moved or original[edge] == moved:
                continue
            rest = slice(None, -n) if j < i else slice(n, None)
            if original and current[rest] == original:
                # Keep the provider's spelling, punctuation and internal whitespace.
                tokens = list(re.finditer(r"\S+", texts[j]))
                texts[j] = (
                    texts[j][: tokens[-n].start()].rstrip()
                    if j < i
                    else texts[j][tokens[n - 1].end() :].lstrip()
                )
                notes[j] = _merge_note(notes[j], "boundary_realigned")
            else:
                notes[j] = _merge_note(notes[j], "boundary_review")
    return notes
