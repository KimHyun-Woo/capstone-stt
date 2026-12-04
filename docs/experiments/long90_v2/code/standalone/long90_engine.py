"""Standalone `long90_v3` audio-grounded Gemini verification engine.

Designed so teammates or other PCs can run, inspect, and debug `long90` directly from the
repository WITHOUT external `experiments/lib` dependencies or Web UI integration:
  - Uses `long90_guards_standalone.py` (dedup lower bound, raw upper bound, explicit
    `promptFeedback.blockReason` classification, output loop check, pre-chunking gap slots).
  - Supports BOTH raw `speech2text-v2` JSON (`segments[].words` + `vad_regions`) and
    `web-service` `result.json` (`segments[].start_ms/end_ms/local_text`).
  - Atomically caches successful chunks only (never caches failed SAFETY/parse/HTTP responses).
  - Performs 1-depth parallel 45s half-split retry on guard rejection or `SAFETY` block, with
    optional 1x stochastic retry on a `SAFETY`-blocked half before safe draft fallback.
  - Zero credentials, project_id, or endpoint URLs are ever printed or saved to reports.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from decimal import Decimal
from functools import partial
import hashlib
import io
import json
import logging
import math
import re
import statistics
import threading
import time
from typing import Any, Callable
import wave
from pathlib import Path

from long90_cache import fingerprint, read_entry, write_entry
from long90_usage import TOKEN_FIELDS, calc_krw_2026, cost_summary, http_attempt
from long90_guards_standalone import (
    SegmentSlot,
    insert_gap_slots,
    normalize_alnum,
    validate_and_guard_segments_v3,
)

# Current official Vertex AI Standard Tier pricing as of 2026-12-03
# (Scheduled 2027-01-01 2x list rate is reported alongside as `krw_2027_ref`)
DEFAULT_USD_KRW = 1334.90
DEFAULT_VERTEX_IN_PER_1M_USD = 0.75   # Audio + Text unified
DEFAULT_VERTEX_OUT_PER_1M_USD = 3.75  # Output incl. thinking
DEFAULT_CLOVA_KRW_PER_15S = 5.0
CLOVA_UNIT_MS = 15_000
# Empirical Blind 20 (9.29h, 355 calls) token rates for rate-consistent --dry-run estimates
_DRY_RUN_PROMPT_TOK_PER_SEC = 25.07 + 14.41
_DRY_RUN_OUT_TOK_PER_SEC = 5.39

_TOKEN_TRIM_RE = re.compile(r"^[^0-9A-Za-z가-힣]+|[^0-9A-Za-z가-힣]+$")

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
class VertexConfig:
    project_id: str
    location: str = "global"
    model: str = "gemini-3.8-flash"

    @property
    def endpoint(self) -> str:
        loc = self.location.strip()
        host = (
            "aiplatform.googleapis.com"
            if loc == "global"
            else f"{loc}-aiplatform.googleapis.com"
        )
        return (
            f"https://{host}/v1/projects/{self.project_id}/locations/{loc}"
            f"/publishers/google/models/{self.model}:generateContent"
        )


@dataclass(frozen=True)
class EngineOptions:
    target_chunk_sec: float = 90.0
    max_chunk_sec: float = 105.0
    max_seg_sec: float = 15.0
    workers: int = 6
    timeout_sec: float = 45.0
    http_retries: int = 2
    timeout_half_split: bool = True
    hedge_after_sec: float = 25.0
    hedge_max_calls: int = 0
    hedge_straggler_remaining: int = 2
    safety_half_retries: int = 1
    enable_gap_slots: bool = False
    min_gap_ms: int = 4000
    max_gap_slot_ms: int = 16000
    max_output_tokens: int = 2560
    half_max_output_tokens: int = 1536
    temperature: float = 0.0
    thinking_budget: int = 0
    usd_krw: float = DEFAULT_USD_KRW
    in_usd_per_1m: float = DEFAULT_VERTEX_IN_PER_1M_USD
    out_usd_per_1m: float = DEFAULT_VERTEX_OUT_PER_1M_USD


class AdcHeaderFactory:
    """Thread-safe Google ADC header builder (no credentials or URLs logged)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._credentials = None

    def __call__(self, url: str, project_id: str) -> dict[str, str]:
        import google.auth
        from google.auth.transport.requests import Request
        import requests

        with requests.Session() as session:
            session.trust_env = False
            req = Request(session=session)
            with self._lock:
                if self._credentials is None:
                    self._credentials, _ = google.auth.default(
                        scopes=["https://www.googleapis.com/auth/cloud-platform"],
                        request=req,
                        quota_project_id=project_id,
                    )
                headers: dict[str, str] = {}
                self._credentials.before_request(req, "POST", url, headers)
        return headers


class VertexJobError(RuntimeError):
    """A shared Vertex credential or endpoint problem that stops this run."""

    report: dict | None = None


class _VertexRun:
    def __init__(
        self,
        *,
        total_chunks: int = 1,
        hedge_max_calls: int = 0,
        hedge_straggler_remaining: int = 2,
    ):
        self.stopped = threading.Event()
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._reason = ""
        self.attempts = []
        self.cache_hits = 0
        self.remaining_chunks = max(0, total_chunks)
        self.hedge_max_calls = max(0, hedge_max_calls)
        self.hedge_straggler_remaining = max(0, hedge_straggler_remaining)
        self.hedges_started = 0
        self.hedges_won = 0
        self.hedges_cancelled = 0

    def record(self, attempt):
        with self._lock:
            self.attempts.append(attempt)

    def cached(self):
        with self._lock:
            self.cache_hits += 1

    def chunk_done(self):
        with self._cond:
            if self.remaining_chunks > 0:
                self.remaining_chunks -= 1
            self._cond.notify_all()

    def notify_waiters(self):
        with self._cond:
            self._cond.notify_all()

    def can_ever_hedge(self) -> bool:
        with self._lock:
            return not self.stopped.is_set() and self.hedges_started < self.hedge_max_calls

    def wait_for_hedge_slot(self, done_event: threading.Event) -> bool:
        """Block until either this call finishes, hedging is no longer allowed, or a straggler hedge slot is reserved."""
        with self._cond:
            while True:
                if done_event.is_set() or self.stopped.is_set():
                    return False
                if self.hedges_started >= self.hedge_max_calls:
                    return False
                if self.hedge_straggler_remaining == 0 or self.remaining_chunks <= self.hedge_straggler_remaining:
                    self.hedges_started += 1
                    return True
                self._cond.wait(timeout=0.5)

    def release_unused_hedge(self) -> None:
        with self._cond:
            if self.hedges_started > 0:
                self.hedges_started -= 1
            self._cond.notify_all()

    def record_hedge_outcome(self, *, hedge_won: bool, cancelled_loser: bool) -> None:
        with self._lock:
            if hedge_won:
                self.hedges_won += 1
            if cancelled_loser:
                self.hedges_cancelled += 1

    def check(self):
        if self.stopped.is_set():
            raise VertexJobError(self._reason)

    def abort(self, reason):
        with self._cond:
            if not self.stopped.is_set():
                self._reason = reason
                self.stopped.set()
            self._cond.notify_all()
        raise VertexJobError(self._reason) from None

    def backoff(self, seconds):
        if self.stopped.wait(seconds):
            self.check()


def silence_http_logs() -> None:
    for name in ("httpx", "httpcore", "urllib3", "google.auth"):
        logging.getLogger(name).setLevel(logging.WARNING)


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


def _near_vad_silence(t_sec: float, vad_regions: list[dict[str, Any]], tol_sec: float = 0.35) -> tuple[bool, float]:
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
            k for k in range(start_idx + 1, limit + 1)
            if k < n and (tail_end - float(words[k]["start_sec"])) <= max_sec
        ]
        cands = two_way if two_way else [
            k for k in range(start_idx + 1, limit + 1)
            if k < n and (float(words[k - 1]["end_sec"]) - t0) >= 3.5
        ]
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


def load_segments_from_whisper_json(
    doc: dict[str, Any],
    *,
    max_seg_sec: float = 15.0,
) -> list[SegmentSlot]:
    """Load `SegmentSlot` list from EITHER raw `speech2text-v2` JSON OR `web-service` `result.json`."""
    raw_segs = doc.get("segments") or []
    vad_regions = doc.get("vad_regions") or []
    slots: list[SegmentSlot] = []

    for seg in raw_segs:
        if not isinstance(seg, dict):
            continue
        # Format 1: raw speech2text-v2 document with word timestamps
        words = seg.get("words")
        if isinstance(words, list) and words:
            for grp in _split_words_smart(words, vad_regions, max_sec=max_seg_sec):
                text = " ".join(str(w.get("text", "")).strip() for w in grp if str(w.get("text", "")).strip()).strip()
                if not text:
                    continue
                s_ms = int(round(float(grp[0]["start_sec"]) * 1000.0))
                e_ms = int(round(float(grp[-1]["end_sec"]) * 1000.0))
                if e_ms > s_ms:
                    slots.append(SegmentSlot(start_ms=s_ms, end_ms=e_ms, local_text=text, is_gap=False))
            continue

        # Format 2: web-service result.json (`start_ms`, `end_ms`, `local_text` or `text`)
        if "start_ms" in seg and "end_ms" in seg:
            text = str(seg.get("local_text") or seg.get("text") or "").strip()
            s_ms, e_ms = int(seg["start_ms"]), int(seg["end_ms"])
            if text and e_ms > s_ms:
                slots.append(SegmentSlot(start_ms=s_ms, end_ms=e_ms, local_text=text, is_gap=False))

    slots.sort(key=lambda s: (s.start_ms, s.end_ms))
    return slots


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
            raise ValueError(f"Segment at {seg.start_ms}–{seg.end_ms} ms exceeds max_chunk_sec={max_sec}")
        if cur:
            span_ms = max(end_ms, stop) - cur[0].start_ms
            target_reached = end_ms - cur[0].start_ms >= target_sec * 1000
            if (seg.start_ms - end_ms >= max(1, gap_ms) or span_ms > cap_ms
                    or (target_reached and span_ms > (target_sec + 5) * 1000)):
                chunks.append(cur)
                cur = []
        end_ms = max(end_ms, stop) if cur else stop
        last_start = seg.start_ms
        cur.append(seg)
    if cur:
        if (chunks and end_ms - cur[0].start_ms < 25000
                and cur[0].start_ms - max(s.end_ms for s in chunks[-1]) < max(1, gap_ms)
                and end_ms - chunks[-1][0].start_ms <= cap_ms):
            chunks[-1].extend(cur)
        else:
            chunks.append(cur)
    return chunks


def _clip_windows(groups: list[list[SegmentSlot]], start_ms: float, end_ms: float,
                  opts: EngineOptions) -> list[tuple[float, float]]:
    """Allocate context in frame units, preserving each group's entire speech span."""
    first, last = int(start_ms * 16), int(end_ms * 16)
    cap = _max_frames(opts.max_chunk_sec)
    context = max(0, opts.min_gap_ms * 8)  # At most half the uncovered-gap threshold per side.
    spans = [(group[0].start_ms * 16, min(last, max(s.end_ms for s in group) * 16))
             for group in groups]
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


def _clean_words(text: str) -> list[str]:
    return [c for t in text.split() if (c := _TOKEN_TRIM_RE.sub("", t).lower())]


def boundary_overlap_words(prev_text: str, next_text: str, max_words: int = 8) -> int:
    pw = _clean_words(prev_text)[-max_words:]
    nw = _clean_words(next_text)[:max_words]
    if not pw or not nw:
        return 0
    best = 0
    for k in range(1, min(len(pw), len(nw)) + 1):
        if pw[-k:] == nw[:k]:
            best = k
    return best




def _make_seg_payloads(segs: list[SegmentSlot], clip_start_ms: float, duration_ms: float) -> list[dict[str, Any]]:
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
    return validate_and_guard_segments_v3([s.local_text for s in slots], rec,
                                          gap_flags=[s.is_gap for s in slots])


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


def _invalid_shared_setting(body) -> bool:
    """Only explicit model/generation field violations make a 400 fatal for every clip."""
    error = body.get("error") if isinstance(body, dict) else None
    details = error.get("details") if isinstance(error, dict) else None
    if not isinstance(details, list):
        return False
    for detail in details:
        violations = detail.get("fieldViolations") if isinstance(detail, dict) else None
        if isinstance(violations, list):
            for violation in violations:
                field = violation.get("field") if isinstance(violation, dict) else None
                if isinstance(field, str) and field.split(".", 1)[0] in {"model", "generationConfig", "generation_config"}:
                    return True
    return False


def _decode_vertex_response(env, rec: dict) -> None:
    # Start with a recoverable rejection. Only validated envelope fields can replace it.
    rec["finish_reason"] = "RESPONSE_ERROR"
    rec["parse_error"] = "response_json:invalid_shape"
    if not isinstance(env, dict):
        return
    feedback = env.get("promptFeedback")
    if feedback is not None and not isinstance(feedback, dict):
        return
    if feedback and isinstance(feedback.get("blockReason"), str) and feedback["blockReason"]:
        rec.update(block_reason=feedback["blockReason"], finish_reason=None, parse_error=None)
        return
    candidates = env.get("candidates")
    if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], dict):
        return
    candidate = candidates[0]
    finish = candidate.get("finishReason")
    if not isinstance(finish, str) or not finish:
        return
    if finish != "STOP":
        rec.update(finish_reason=finish, parse_error=None, block_reason="SAFETY" if finish == "SAFETY" else None)
        return
    content = candidate.get("content")
    parts = content.get("parts") if isinstance(content, dict) else None
    if not isinstance(parts, list) or not all(isinstance(p, dict) for p in parts):
        return
    texts = [p["text"] for p in parts if "text" in p and not p.get("thought")]
    if not texts or not all(isinstance(t, str) for t in texts):
        return
    rec["finish_reason"] = finish
    try:
        obj = json.loads("".join(texts))
    except (ValueError, RecursionError):
        rec["parse_error"] = "model_json:invalid_json"
        return
    segments = obj.get("segments") if isinstance(obj, dict) else None
    if not isinstance(segments, list):
        rec["parse_error"] = "model_json:missing_segments_array"
        return
    rec.update(segments=segments, parse_error=None,
               out_alnum_len=sum(len(normalize_alnum(s["text"])) for s in segments
                                 if isinstance(s, dict) and isinstance(s.get("text"), str)))


def _single_http_post(
    cfg: VertexConfig,
    headers_factory: Callable[[str, str], dict[str, str]],
    body: dict[str, Any],
    req_timeout: Any,
    run: _VertexRun,
    *,
    register_client: Callable[[Any], None] | None = None,
) -> dict[str, Any]:
    """Execute one Vertex HTTP POST inside its own httpx.Client context."""
    import httpx

    with httpx.Client(trust_env=False, follow_redirects=False) as client:
        if register_client is not None:
            register_client(client)
        run.check()
        try:
            headers = headers_factory(cfg.endpoint, cfg.project_id)
        except Exception:
            run.abort("Vertex credentials unavailable. Check application-default credentials.")
        run.check()
        started = time.perf_counter()
        try:
            resp = client.post(cfg.endpoint, headers=headers, json=body, timeout=req_timeout)
            elapsed = round((time.perf_counter() - started) * 1000, 2)
            try:
                env = resp.json()
                invalid_json = False
            except (ValueError, RecursionError):
                env = None
                invalid_json = True
            issue = "invalid_response_json" if invalid_json else None
            entry = http_attempt(resp.status_code, env, elapsed, issue)
            if resp.status_code in {401, 403}:
                run.record(entry)
                run.abort(f"Vertex HTTP {resp.status_code}. Check credentials and project permissions.")
            if resp.status_code in {404, 405} or (resp.status_code == 400 and _invalid_shared_setting(env)):
                run.record(entry)
                run.abort(f"Vertex HTTP {resp.status_code}. Check model, location and request configuration.")
            if resp.status_code in {429, 500, 502, 503, 504}:
                return {
                    "kind": "retryable",
                    "resp": None,
                    "env": None,
                    "invalid_json": False,
                    "entry": entry,
                    "last_err": f"http_status:{resp.status_code}",
                    "is_read_timeout": False,
                }
            if not 200 <= resp.status_code < 300:
                return {
                    "kind": "non_retryable",
                    "resp": None,
                    "env": None,
                    "invalid_json": False,
                    "entry": entry,
                    "last_err": f"http_status:{resp.status_code}",
                    "is_read_timeout": False,
                }
            return {
                "kind": "ok",
                "resp": resp,
                "env": env,
                "invalid_json": invalid_json,
                "entry": entry,
                "last_err": None,
                "is_read_timeout": False,
            }
        except (httpx.InvalidURL, httpx.UnsupportedProtocol):
            run.abort("Invalid Vertex endpoint. Check project, model and location.")
        except (httpx.TransportError, httpx.DecodingError) as exc:
            elapsed = round((time.perf_counter() - started) * 1000, 2)
            entry = http_attempt(None, None, elapsed, type(exc).__name__)
            return {
                "kind": "retryable",
                "resp": None,
                "env": None,
                "invalid_json": False,
                "entry": entry,
                "last_err": f"http_exc:{type(exc).__name__}",
                "is_read_timeout": isinstance(exc, httpx.ReadTimeout),
            }


def _execute_hedged_attempt(
    cfg: VertexConfig,
    headers_factory: Callable[[str, str], dict[str, str]],
    body: dict[str, Any],
    req_timeout: Any,
    opts: EngineOptions,
    run: _VertexRun,
    attempts: list[dict[str, Any]],
) -> dict[str, Any]:
    """Run attempt 1 with optional straggler hedging after `opts.hedge_after_sec`."""
    state_lock = threading.Lock()
    finalized = False
    hedge_launched = False
    results: dict[str, dict[str, Any]] = {}
    clients: dict[str, Any] = {}
    starts: dict[str, float] = {}
    winner_key: str | None = None
    fatal_exc: list[tuple[str, BaseException]] = []
    done_event = threading.Event()

    def _pick_winner() -> str:
        for k in ("primary", "hedge"):
            if k in results and results[k]["kind"] == "ok":
                return k
        for k in ("primary", "hedge"):
            if k in results and results[k]["kind"] == "non_retryable":
                return k
        return "hedge" if "hedge" in results else "primary"

    def _run_branch(branch: str, branch_timeout: Any) -> None:
        nonlocal winner_key
        starts[branch] = time.perf_counter()

        def _reg(client: Any) -> None:
            with state_lock:
                clients[branch] = client
                should_close = finalized
            if should_close:
                try:
                    client.close()
                except Exception:
                    pass

        try:
            outcome = _single_http_post(cfg, headers_factory, body, branch_timeout, run, register_client=_reg)
        except BaseException as exc:
            # Close-induced error after the sibling branch already won is expected and ignored.
            with state_lock:
                if finalized:
                    return
                fatal_exc.append((branch, exc))
                done_event.set()
            run.notify_waiters()
            return

        with state_lock:
            if finalized:
                return
            results[branch] = outcome
            other = "hedge" if branch == "primary" else "primary"
            if outcome["kind"] in ("ok", "non_retryable") or not hedge_launched or other in results:
                winner_key = branch if outcome["kind"] == "ok" else _pick_winner()
                done_event.set()
        run.notify_waiters()

    import httpx

    attempt_start = time.perf_counter()
    primary_deadline = attempt_start + opts.timeout_sec
    min_hedge_window = min(10.0, max(0.0, opts.timeout_sec - opts.hedge_after_sec) * 0.5)

    primary_thread = threading.Thread(target=_run_branch, args=("primary", req_timeout), daemon=True)
    primary_thread.start()

    # Wait up to hedge_after_sec for primary to finish normally.
    deadline = attempt_start + opts.hedge_after_sec
    while not done_event.is_set() and not run.stopped.is_set():
        rem = deadline - time.perf_counter()
        if rem <= 0:
            break
        done_event.wait(min(rem, 0.25))

    hedge_thread: threading.Thread | None = None
    if not done_event.is_set() and not run.stopped.is_set():
        if run.wait_for_hedge_slot(done_event):
            rem_primary = primary_deadline - time.perf_counter()
            if rem_primary >= min_hedge_window and rem_primary > 0:
                with state_lock:
                    if not done_event.is_set() and not run.stopped.is_set():
                        hedge_launched = True
            if hedge_launched:
                hedge_timeout = httpx.Timeout(rem_primary, connect=min(15.0, rem_primary))
                hedge_thread = threading.Thread(target=_run_branch, args=("hedge", hedge_timeout), daemon=True)
                hedge_thread.start()
            else:
                run.release_unused_hedge()

    while not done_event.is_set() and not run.stopped.is_set():
        done_event.wait(0.25)

    with state_lock:
        finalized = True
        results_copy = dict(results)
        chosen = winner_key
        fatal_pair = fatal_exc[0] if fatal_exc else None
        clients_copy = dict(clients)
        launched = hedge_launched
        starts_copy = dict(starts)

    # Abort any in-flight loser client immediately so sockets are released promptly.
    for branch, client in clients_copy.items():
        if branch not in results_copy:
            try:
                client.close()
            except Exception:
                pass

    if fatal_pair is not None:
        fatal_branch, fatal = fatal_pair
        if launched:
            now = time.perf_counter()
            for branch in ("primary", "hedge"):
                if branch != fatal_branch and branch not in results_copy and branch in starts_copy:
                    elapsed = round((now - starts_copy[branch]) * 1000, 2)
                    run.record(http_attempt(None, None, elapsed, "HedgedCancelled"))
                    run.record_hedge_outcome(hedge_won=False, cancelled_loser=True)
        primary_thread.join(timeout=1.0)
        if hedge_thread is not None:
            hedge_thread.join(timeout=1.0)
        raise fatal
    if run.stopped.is_set() and (chosen is None or chosen not in results_copy):
        primary_thread.join(timeout=1.0)
        if hedge_thread is not None:
            hedge_thread.join(timeout=1.0)
        run.check()

    if not launched:
        primary_thread.join(timeout=1.0)
        outcome = results_copy["primary"]
        attempts.append(outcome["entry"])
        run.record(outcome["entry"])
        return outcome

    # Hedged execution: record every completed branch and explicitly account for any cancelled in-flight loser.
    cancelled_loser = False
    now = time.perf_counter()
    for branch in ("primary", "hedge"):
        if branch in results_copy:
            entry = results_copy[branch]["entry"]
            attempts.append(entry)
            run.record(entry)
        else:
            cancelled_loser = True
            elapsed = round((now - starts_copy.get(branch, now)) * 1000, 2)
            cancelled_entry = http_attempt(None, None, elapsed, "HedgedCancelled")
            attempts.append(cancelled_entry)
            run.record(cancelled_entry)

    assert chosen is not None and chosen in results_copy
    hedge_won = chosen == "hedge" and results_copy[chosen]["kind"] == "ok"
    run.record_hedge_outcome(hedge_won=hedge_won, cancelled_loser=cancelled_loser)
    return results_copy[chosen]


def call_gemini_chunk(
    cfg: VertexConfig,
    headers_factory: Callable[[str, str], dict[str, str]],
    *,
    cache_dir: Path | None,
    cache_key: str,
    wav_bytes: bytes,
    ch_segs: list[SegmentSlot],
    clip_start_ms: float,
    duration_ms: float,
    ctx_before: str,
    ctx_after: str,
    opts: EngineOptions,
    max_output_tokens: int,
    bypass_cache: bool = False,
    run: _VertexRun | None = None,
    retry_on_read_timeout: bool = True,
) -> dict[str, Any]:
    """Reuse a guarded response only for the same audio and verification request."""
    run = run or _VertexRun(
        total_chunks=1,
        hedge_max_calls=opts.hedge_max_calls,
        hedge_straggler_remaining=opts.hedge_straggler_remaining,
    )
    run.check()
    system_prompt = SYSTEM_PROMPT_V3_GAP if any(s.is_gap for s in ch_segs) else SYSTEM_PROMPT_V2
    payload = {
        "clip_duration_sec": duration_ms / 1000,
        "context_before": ctx_before,
        "segments": _make_seg_payloads(ch_segs, clip_start_ms, duration_ms),
        "context_after": ctx_after,
    }
    generation = {
        "temperature": opts.temperature,
        "candidateCount": 1,
        "maxOutputTokens": max_output_tokens,
        "responseMimeType": "application/json",
        "responseSchema": SEGMENTS_SCHEMA,
        "thinkingConfig": {"thinkingBudget": opts.thinking_budget},
    }
    cpath = None
    if cache_dir is not None:
        key = fingerprint({
            "version": "vertex-wav-v1", "endpoint": cfg.endpoint,
            "audio": hashlib.sha256(wav_bytes).hexdigest(), "clip_ms": [clip_start_ms, duration_ms],
            "segment_ms": [(s.start_ms, s.end_ms) for s in ch_segs],
            "system": system_prompt, "payload": payload, "generation": generation,
        })
        cpath = cache_dir / f"{key}.json"
        if not bypass_cache:
            cached = read_entry(cpath)
            if cached is not None and _check_response(ch_segs, cached)[0]:
                run.cached()
                return dict(cached, cache_key=cache_key, cache_hit=True, elapsed_ms=0,
                            duration_ms=duration_ms, n_segs=len(ch_segs), block_reason=None, parse_error=None,
                            prompt_tokens=0, audio_tokens=0, text_tokens=0, output_tokens=0, thoughts_tokens=0)

    import httpx

    body = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"inlineData": {"mimeType": "audio/wav", "data": base64.b64encode(wav_bytes).decode("ascii")}},
                    {"text": json.dumps(payload, ensure_ascii=False)},
                ],
            }
        ],
        "generationConfig": generation,
    }

    req_timeout = httpx.Timeout(opts.timeout_sec, connect=15.0)
    t0 = time.perf_counter()
    resp = None
    last_err: str | None = None
    attempts: list[dict[str, Any]] = []
    env = None
    invalid_json = False

    for attempt in range(1, max(1, opts.http_retries) + 1):
        run.check()
        use_hedge = (
            attempt == 1
            and opts.hedge_after_sec > 0
            and opts.hedge_max_calls > 0
            and opts.hedge_after_sec < opts.timeout_sec
            and run.can_ever_hedge()
        )
        if use_hedge:
            outcome = _execute_hedged_attempt(cfg, headers_factory, body, req_timeout, opts, run, attempts)
        else:
            outcome = _single_http_post(cfg, headers_factory, body, req_timeout, run)
            attempts.append(outcome["entry"])
            run.record(outcome["entry"])

        if outcome["kind"] == "ok":
            resp = outcome["resp"]
            env = outcome["env"]
            invalid_json = outcome["invalid_json"]
            break
        last_err = outcome["last_err"]
        resp = None
        if outcome["kind"] == "retryable":
            if outcome["is_read_timeout"] and not retry_on_read_timeout:
                break
            if attempt < opts.http_retries:
                run.backoff(2.0 * attempt)
                continue
        break

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    draft_alnum = sum(len(normalize_alnum(s.local_text)) for s in ch_segs)

    rec = {
        "cache_key": cache_key, "duration_ms": duration_ms, "elapsed_ms": elapsed_ms,
        "finish_reason": "HTTP_ERROR", "parse_error": last_err, "block_reason": None,
        "prompt_tokens": 0, "audio_tokens": 0, "text_tokens": 0, "output_tokens": 0, "thoughts_tokens": 0,
        "n_segs": len(ch_segs), "draft_alnum_len": draft_alnum, "out_alnum_len": 0, "segments": None,
        "http_attempts": attempts,
    }
    for field in TOKEN_FIELDS:
        counts = [a[field] for a in attempts if a[field] is not None]
        rec[field] = sum(counts) if counts else None
    if resp is not None:
        _decode_vertex_response(env, rec)
        if invalid_json:
            rec["parse_error"] = "response_json:invalid_json"
    if cpath and _check_response(ch_segs, rec)[0]:
        fields = ("segments", "finish_reason", "draft_alnum_len", "out_alnum_len")
        cached = {field: rec[field] for field in fields}
        cached["original_request"] = {"elapsed_ms": elapsed_ms, "http_attempts": attempts}
        write_entry(cpath, cached)
    return rec


def process_chunk_with_recovery(
    cfg: VertexConfig,
    headers_factory: Callable[[str, str], dict[str, str]],
    *,
    run_id: str,
    ci: int,
    ch_segs: list[SegmentSlot],
    wav_path: Path,
    s_ms: float,
    e_ms: float,
    ctx_before: str,
    ctx_after: str,
    cache_dir: Path | None,
    opts: EngineOptions,
    call_fn: Callable[..., dict[str, Any]] = call_gemini_chunk,
    run: _VertexRun | None = None,
) -> dict[str, Any]:
    """Run primary 90s call; on rejection, run parallel 45s half-split (+ optional 1x retry
    if a half hits stochastic `prompt_blocked:SAFETY`), then fall back failed halves to draft.
    """
    run = run or _VertexRun(
        total_chunks=1,
        hedge_max_calls=opts.hedge_max_calls,
        hedge_straggler_remaining=opts.hedge_straggler_remaining,
    )
    run.check()
    if call_fn is call_gemini_chunk:
        primary_call_fn = partial(
            call_fn,
            run=run,
            retry_on_read_timeout=not (opts.timeout_half_split and len(ch_segs) >= 2),
        )
        half_call_fn = partial(call_fn, run=run, retry_on_read_timeout=True)
    else:
        primary_call_fn = half_call_fn = call_fn
    draft_texts = [s.local_text for s in ch_segs]
    if (e_ms - s_ms) * 16 > _max_frames(opts.max_chunk_sec):
        raise ValueError("Planned WAV exceeds max_chunk_sec")
    wb = slice_wav_bytes(wav_path, s_ms, e_ms)
    primary_rec = primary_call_fn(
        cfg,
        headers_factory,
        cache_dir=cache_dir,
        cache_key=f"{run_id}_c{ci:02d}",
        wav_bytes=wb,
        ch_segs=ch_segs,
        clip_start_ms=s_ms,
        duration_ms=e_ms - s_ms,
        ctx_before=ctx_before,
        ctx_after=ctx_after,
        opts=opts,
        max_output_tokens=opts.max_output_tokens,
    )
    reason, out_texts, fallback_reasons = _resolve_response(ch_segs, primary_rec)

    all_recs = [primary_rec]
    retry_used = False
    retry_recovered_halves = 0
    retry_failed_halves = 0
    retry_reasons: list[str] = []

    if out_texts is not None:
        final_texts = out_texts
        final_status = "primary_ok"
        if reason == "empty_speech":
            final_status = "fallback_draft" if all(fallback_reasons) else "primary_partial_ok"
    elif len(ch_segs) >= 2:
        retry_used = True
        # Score legal draft boundaries by audio time, including overlapping word timestamps.
        latest_end = ch_segs[0].end_ms
        distances = []
        for idx in range(1, len(ch_segs)):
            latest_end = max(latest_end, ch_segs[idx - 1].end_ms)
            distances.append(abs(latest_end + ch_segs[idx].start_ms - (s_ms + e_ms)))
        mid = 1 + distances.index(min(distances))
        left_segs = ch_segs[:mid]
        right_segs = ch_segs[mid:]
        left, right = _clip_windows([left_segs, right_segs], s_ms, e_ms, opts)

        halves = [
            (0, left_segs, *left, ctx_before, right_segs[0].local_text),
            (1, right_segs, *right, left_segs[-1].local_text, ctx_after),
        ]

        def _run_half(h_tuple):
            run.check()
            hi, h_segs, hs_ms, he_ms, h_cb, h_ca = h_tuple
            h_wb = slice_wav_bytes(wav_path, hs_ms, he_ms)
            h_recs = []
            attempts = 1 + max(0, opts.safety_half_retries)
            for try_idx in range(attempts):
                h_rec = half_call_fn(
                    cfg,
                    headers_factory,
                    cache_dir=cache_dir,
                    cache_key=f"{run_id}_c{ci:02d}_h{hi}",
                    wav_bytes=h_wb,
                    ch_segs=h_segs,
                    clip_start_ms=hs_ms,
                    duration_ms=he_ms - hs_ms,
                    ctx_before=h_cb,
                    ctx_after=h_ca,
                    opts=opts,
                    max_output_tokens=opts.half_max_output_tokens,
                    bypass_cache=(try_idx > 0),
                )
                h_recs.append(h_rec)
                h_reason, h_out, h_fallbacks = _resolve_response(h_segs, h_rec)
                if not h_reason.startswith("prompt_blocked:"):
                    break
            return hi, h_segs, h_recs, h_reason, h_out, h_fallbacks

        with ThreadPoolExecutor(max_workers=2) as hpool:
            half_results = list(hpool.map(_run_half, halves))

        final_texts = []
        fallback_reasons = []
        for hi, h_segs, h_recs, h_reason, h_out, h_fallbacks in half_results:
            all_recs.extend(h_recs)
            final_texts.extend(h_out if h_out is not None else [s.local_text for s in h_segs])
            fallback_reasons.extend(h_fallbacks)
            if all(h_fallbacks):
                retry_failed_halves += 1
            else:
                retry_recovered_halves += 1
            if any(h_fallbacks):
                retry_reasons.append(f"h{hi}:{h_reason}")

        final_status = (
            "retry_full_ok"
            if not any(fallback_reasons)
            else ("retry_partial_ok" if retry_recovered_halves > 0 else "retry_fallback_draft")
        )
    else:
        final_texts = draft_texts
        final_status = "fallback_draft"

    return {
        "chunk": ci,
        "clip_start_ms": s_ms,
        "clip_end_ms": e_ms,
        "dur_ms": e_ms - s_ms,
        "n_segs": len(ch_segs),
        "primary_ok": reason == "ok",
        "primary_reason": reason,
        "retry_used": retry_used,
        "retry_recovered_halves": retry_recovered_halves,
        "retry_failed_halves": retry_failed_halves,
        "retry_reasons": retry_reasons,
        "final_status": final_status,
        "draft_texts": draft_texts,
        "final_texts": final_texts,
        "fallback_reasons": fallback_reasons,
        "recs": all_recs,
    }


def _pct(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    return round(sorted_vals[min(len(sorted_vals) - 1, int(len(sorted_vals) * q))], 2)


def _validate_options(opts: EngineOptions) -> None:
    _max_frames(opts.max_chunk_sec)
    if not math.isfinite(opts.target_chunk_sec) or opts.target_chunk_sec <= 0:
        raise ValueError("target_chunk_sec must be positive and finite")
    if opts.min_gap_ms < 500:
        raise ValueError("min_gap_ms must be >= 500")
    if opts.max_gap_slot_ms < 1000:
        raise ValueError("max_gap_slot_ms must be >= 1000")
    if not math.isfinite(opts.timeout_sec) or opts.timeout_sec <= 0:
        raise ValueError("timeout_sec must be positive and finite")
    if opts.workers < 1:
        raise ValueError("workers must be >= 1")
    if opts.http_retries < 1:
        raise ValueError("http_retries must be >= 1")
    if not math.isfinite(opts.hedge_after_sec) or opts.hedge_after_sec < 0:
        raise ValueError("hedge_after_sec must be non-negative and finite")
    if opts.hedge_max_calls < 0:
        raise ValueError("hedge_max_calls must be >= 0")
    if opts.hedge_straggler_remaining < 0:
        raise ValueError("hedge_straggler_remaining must be >= 0")
    if opts.safety_half_retries < 0:
        raise ValueError("safety_half_retries must be >= 0")
    if not math.isfinite(opts.usd_krw) or opts.usd_krw <= 0:
        raise ValueError("usd_krw must be positive and finite")
    if not math.isfinite(opts.in_usd_per_1m) or opts.in_usd_per_1m < 0:
        raise ValueError("in_usd_per_1m must be non-negative and finite")
    if not math.isfinite(opts.out_usd_per_1m) or opts.out_usd_per_1m < 0:
        raise ValueError("out_usd_per_1m must be non-negative and finite")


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
                texts[j] = (texts[j][:tokens[-n].start()].rstrip() if j < i
                            else texts[j][tokens[n - 1].end():].lstrip())
                notes[j] = _merge_note(notes[j], "boundary_realigned")
            else:
                notes[j] = _merge_note(notes[j], "boundary_review")
    return notes


def _chunk_work_order(
    chunks: list[list[SegmentSlot]],
    windows: list[tuple[int | float, int | float]],
) -> list[int]:
    """Longest-Processing-Time-First order (heaviest chunks first) to reduce tail stragglers.

    Uses actual speech span + draft char count (excluding edge clip-padding bias) with
    deterministic chunk-index tie-breaking.
    """
    scored = []
    for ci, ch in enumerate(chunks):
        draft_chars = sum(len(normalize_alnum(s.local_text)) for s in ch)
        speech_ms = max(0, ch[-1].end_ms - ch[0].start_ms) if ch else 0
        scored.append((-(draft_chars + speech_ms / 100.0), -speech_ms, -draft_chars, ci))
    scored.sort()
    return [item[3] for item in scored]


def run_long90_pipeline(
    *,
    run_id: str,
    wav_path: Path,
    base_segs: list[SegmentSlot],
    cfg: VertexConfig | None,
    opts: EngineOptions,
    cache_dir: Path | None = None,
    dry_run: bool = False,
    log: Callable[[str], None] = print,
    headers_factory: Callable[[str, str], dict[str, str]] | None = None,
    call_fn: Callable[..., dict[str, Any]] = call_gemini_chunk,
) -> dict[str, Any]:
    """Run full `long90` verification pipeline (or `--dry-run` plan with 0 API calls)."""
    _validate_options(opts)
    dur_ms = wav_duration_ms(wav_path)
    dur_min = round(dur_ms / 60000.0, 2)
    segs = (
        insert_gap_slots(base_segs, round(dur_ms), min_gap_ms=opts.min_gap_ms,
                         max_slot_ms=max(1, min(opts.max_gap_slot_ms, _max_frames(opts.max_chunk_sec) // 16)))
        if opts.enable_gap_slots
        else list(base_segs)
    )
    chunks = group_segments_into_chunks(segs, target_sec=opts.target_chunk_sec, max_sec=opts.max_chunk_sec,
                                       gap_ms=opts.min_gap_ms, audio_end_ms=dur_ms)
    windows = _clip_windows(chunks, 0, dur_ms, opts)
    n_gaps = sum(1 for s in segs if s.is_gap)

    clova_units = max(1, math.ceil(dur_ms / CLOVA_UNIT_MS))
    clova_ref_krw = round(clova_units * DEFAULT_CLOVA_KRW_PER_15S, 1)
    planned_clip_ms = sum(end - start for start, end in windows)
    planned_sec = planned_clip_ms / 1000.0
    est_krw_2026 = round(
        calc_krw_2026(planned_sec * _DRY_RUN_PROMPT_TOK_PER_SEC, planned_sec * _DRY_RUN_OUT_TOK_PER_SEC, 0, opts),
        1,
    )

    plan_chunks = []
    for ci, (ch, (s_ms, e_ms)) in enumerate(zip(chunks, windows, strict=True)):
        plan_chunks.append(
            {
                "chunk": ci,
                "clip_start_s": s_ms / 1000,
                "clip_end_s": e_ms / 1000,
                "dur_s": (e_ms - s_ms) / 1000,
                "n_segs": len(ch),
                "n_gaps": sum(1 for s in ch if s.is_gap),
                "draft_chars": sum(len(normalize_alnum(s.local_text)) for s in ch),
            }
        )

    if dry_run:
        return {
            "dry_run": True,
            "run_id": run_id,
            "dur_min": dur_min,
            "dur_s": round(dur_ms / 1000.0, 2),
            "n_base_segs": len(base_segs),
            "n_gap_slots": n_gaps,
            "n_total_segs": len(segs),
            "primary_chunks": len(chunks),
            "est_krw_2026": est_krw_2026,
            "planned_primary_audio_s": planned_clip_ms / 1000,
            "est_krw_2027_ref": round(est_krw_2026 * 2.0, 1),
            "clova_full_ref_krw": clova_ref_krw,
            "chunks": plan_chunks,
        }

    if cfg is None:
        raise ValueError("VertexConfig is required when dry_run=False.")

    silence_http_logs()
    hf = headers_factory or AdcHeaderFactory()

    log(
        f"[long90] start: dur={dur_min}min | segs={len(segs)} (gaps={n_gaps}) | "
        f"chunks={len(chunks)} | workers={opts.workers} | model={cfg.model}"
    )

    t0 = time.perf_counter()
    results_by_ci: dict[int, dict[str, Any]] = {}
    run = _VertexRun(
        total_chunks=len(chunks),
        hedge_max_calls=opts.hedge_max_calls,
        hedge_straggler_remaining=opts.hedge_straggler_remaining,
    )
    submit_order = _chunk_work_order(chunks, windows) if opts.workers > 1 else list(range(len(chunks)))

    def _run_chunk(ci: int, ch: list[SegmentSlot], s_ms: float, e_ms: float, cb: str, ca: str) -> dict[str, Any]:
        try:
            return process_chunk_with_recovery(
                cfg,
                hf,
                run_id=run_id,
                ci=ci,
                ch_segs=ch,
                wav_path=wav_path,
                s_ms=s_ms,
                e_ms=e_ms,
                ctx_before=cb,
                ctx_after=ca,
                cache_dir=cache_dir,
                opts=opts,
                call_fn=call_fn,
                run=run,
            )
        finally:
            run.chunk_done()

    with ThreadPoolExecutor(max_workers=max(1, opts.workers)) as pool:
        futs = {}
        for ci in submit_order:
            if run.stopped.is_set():
                break
            ch = chunks[ci]
            s_ms, e_ms = windows[ci]
            cb = chunks[ci - 1][-1].local_text if ci > 0 else ""
            ca = chunks[ci + 1][0].local_text if ci + 1 < len(chunks) else ""
            fut = pool.submit(_run_chunk, ci, ch, s_ms, e_ms, cb, ca)
            futs[fut] = ci
        for fut in as_completed(futs):
            ci = futs[fut]
            try:
                res = fut.result()
            except VertexJobError as exc:
                pool.shutdown(wait=True, cancel_futures=True)
                exc.report = {"summary": {
                    **cost_summary(run.attempts, opts, clova_ref_krw, dur_ms),
                    "verification_status": "aborted", "cache_hits": run.cache_hits,
                    "wall_s": round(time.perf_counter() - t0, 2),
                }, "http_attempts": run.attempts}
                raise
            results_by_ci[ci] = res
            primary = res["recs"][0]
            timing = "cache hit" if primary.get("cache_hit") else f"lat={primary['elapsed_ms'] / 1000:.2f}s"
            log(
                f"  c{ci:02d}/{len(chunks)-1:02d} ({res['dur_ms']/1000:5.1f}s, {res['n_segs']}s) "
                f"status={res['final_status']} reason={res['primary_reason']} {timing}"
            )
    wall_s = round(time.perf_counter() - t0, 1)

    aligned_segments: list[dict[str, Any]] = []
    chunk_summaries: list[dict[str, Any]] = []
    all_recs: list[dict[str, Any]] = []
    all_attempts = []
    intra_dups = 0
    chunk_dups = 0
    prev_last = ""

    seg_id = 0
    texts = [t for i in range(len(chunks)) for t in results_by_ci[i]["final_texts"]]
    reasons = [v for i in range(len(chunks)) for v in results_by_ci[i]["fallback_reasons"]]
    boundary_notes = _realign_empty_neighbors(segs, texts, reasons, opts.min_gap_ms)
    for ci, ch in enumerate(chunks):
        r = results_by_ci[ci]
        fresh_recs = [rec for rec in r["recs"] if not rec.get("cache_hit")]
        all_recs.extend(fresh_recs)
        attempts = []
        for rec in fresh_recs:
            if "http_attempts" in rec:
                attempts.extend(rec["http_attempts"])
            else:
                # An injected single-call adapter reports one attempt using the original record contract.
                entry = {field: rec.get(field) for field in TOKEN_FIELDS}
                complete = all(entry[k] is not None for k in ("prompt_tokens", "output_tokens", "thoughts_tokens"))
                attempts.append(dict(entry, elapsed_ms=rec.get("elapsed_ms"), http_status=None,
                                     usage_issue=None if complete else "missing_usage_metadata"))
        all_attempts.extend(attempts)
        ft = texts[seg_id:seg_id + len(ch)]
        if ci > 0 and prev_last and ft and boundary_overlap_words(prev_last, ft[0]) >= 2:
            chunk_dups += 1
        for i in range(len(ft) - 1):
            if boundary_overlap_words(ft[i], ft[i + 1]) >= 2:
                intra_dups += 1
        if ft:
            prev_last = ft[-1]

        d_alnum = sum(len(normalize_alnum(t)) for t in r["draft_texts"])
        o_alnum = sum(len(normalize_alnum(t)) for t in ft)
        chunk_summaries.append(
            {
                "chunk": ci,
                "clip_start_s": r["clip_start_ms"] / 1000,
                "clip_end_s": r["clip_end_ms"] / 1000,
                "dur_s": r["dur_ms"] / 1000,
                "n_segs": r["n_segs"],
                "primary_ok": r["primary_ok"],
                "primary_reason": r["primary_reason"],
                "final_status": r["final_status"],
                "retry_used": r["retry_used"],
                "retry_reasons": r["retry_reasons"],
                "calls": len(attempts),
                "http_attempts": attempts,
                "cached_original_requests": [rec.get("original_request") for rec in r["recs"] if rec.get("cache_hit")],
                "cache_hits": len(r["recs"]) - len(fresh_recs),
                "empty_speech_restored": r["fallback_reasons"].count("empty_speech"),
                "draft_chars": d_alnum,
                "out_chars": o_alnum,
                "len_ratio": round(o_alnum / max(1, d_alnum), 3),
                "primary_lat_s": (None if r["recs"][0].get("cache_hit")
                                  else round(r["recs"][0]["elapsed_ms"] / 1000.0, 2)),
                "thk_tokens": sum(int(x.get("thoughts_tokens") or 0) for x in fresh_recs),
            }
        )
        for seg_obj, out_txt in zip(ch, ft, strict=True):
            fallback = reasons[seg_id]
            boundary_note = boundary_notes[seg_id]
            seg_id += 1
            aligned_segments.append(
                {
                    "segment_id": seg_id,
                    "chunk": ci,
                    "start_ms": seg_obj.start_ms,
                    "end_ms": seg_obj.end_ms,
                    "is_gap": seg_obj.is_gap,
                    "local_text": seg_obj.local_text,
                    "long90_text": out_txt,
                    "source": "whisper" if fallback else "gemini",
                    "fallback_reason": fallback,
                    "boundary_note": boundary_note,
                    "delta_chars": len(normalize_alnum(out_txt)) - len(normalize_alnum(seg_obj.local_text)),
                }
            )

    lats = sorted(c["primary_lat_s"] for c in chunk_summaries if c["primary_lat_s"] is not None)

    summary = {
        "dry_run": False,
        "run_id": run_id,
        "model": cfg.model,
        "location": cfg.location,
        "dur_min": dur_min,
        "dur_s": round(dur_ms / 1000.0, 2),
        "n_base_segs": len(base_segs),
        "n_gap_slots": n_gaps,
        "n_total_segs": len(aligned_segments),
        "verification_status": ("success" if not any(reasons) else "failed" if all(reasons) else "partial_success"),
        "primary_chunks": len(chunks),
        **cost_summary(all_attempts, opts, clova_ref_krw, dur_ms),
        "cache_hits": sum(c["cache_hits"] for c in chunk_summaries),
        "empty_speech_restored": reasons.count("empty_speech"),
        "primary_rejected": sum(1 for c in chunk_summaries if not c["primary_ok"]),
        "safety_blocks": sum(1 for x in all_recs if x.get("block_reason") == "SAFETY"),
        "half_split_retries": sum(1 for c in chunk_summaries if c["retry_used"]),
        "retry_recovered_halves": sum(results_by_ci[i]["retry_recovered_halves"] for i in range(len(chunks))),
        "retry_failed_halves": sum(results_by_ci[i]["retry_failed_halves"] for i in range(len(chunks))),
        "http_errors": sum(1 for a in all_attempts if
                           (a["http_status"] is not None and not 200 <= a["http_status"] < 300)
                           or (a["http_status"] is None and a["usage_issue"] not in (None, "missing_usage_metadata", "HedgedCancelled"))),
        "hedges_started": run.hedges_started,
        "hedges_won": run.hedges_won,
        "unconfirmed_hedge_calls": run.hedges_cancelled,
        "thk_leaks": sum(1 for x in all_recs if int(x.get("thoughts_tokens") or 0) > 0),
        "intra_seg_dups_ge2w": intra_dups,
        "chunk_dups_ge2w": chunk_dups,
        "local_chars_norm": sum(len(normalize_alnum(s["local_text"])) for s in aligned_segments),
        "long90_chars_norm": sum(len(normalize_alnum(s["long90_text"])) for s in aligned_segments),
        "lat_p50_p90_p95_max_s": [
            round(statistics.median(lats), 2),
            _pct(lats, 0.90),
            _pct(lats, 0.95),
            round(max(lats), 2),
        ] if lats else None,
        "chunks_lat_gt_20s": sum(1 for x in lats if x > 20.0),
        "wall_s": wall_s,
    }
    return {
        "summary": summary,
        "chunks": chunk_summaries,
        "segments": aligned_segments,
    }
