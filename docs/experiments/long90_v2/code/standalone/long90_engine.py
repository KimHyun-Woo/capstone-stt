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
import io
import json
import logging
import re
import statistics
import threading
import time
from typing import Any, Callable
import wave
from pathlib import Path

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


def silence_http_logs() -> None:
    for name in ("httpx", "httpcore", "urllib3", "google.auth"):
        logging.getLogger(name).setLevel(logging.WARNING)


def wav_duration_ms(wav_path: Path) -> int:
    with wave.open(str(wav_path), "rb") as wf:
        return int(round(wf.getnframes() * 1000.0 / wf.getframerate()))


def slice_wav_bytes(wav_path: Path, start_ms: int, end_ms: int) -> bytes:
    """Slice [start_ms, end_ms) from a 16kHz mono 16-bit WAV into in-memory WAV bytes."""
    with wave.open(str(wav_path), "rb") as src:
        sr = src.getframerate()
        nch = src.getnchannels()
        sw = src.getsampwidth()
        if (sr, nch, sw) != (16000, 1, 2):
            raise ValueError(f"Expected 16kHz mono 16-bit WAV, got ({sr}, {nch}, {sw})")
        total = src.getnframes()
        f0 = max(0, min(total, int(start_ms * sr // 1000)))
        f1 = max(f0 + 1, min(total, int(end_ms * sr // 1000)))
        src.setpos(f0)
        frames = src.readframes(f1 - f0)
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
) -> list[list[SegmentSlot]]:
    """Group consecutive segments into ~75-105s blocks along natural segment boundaries."""
    chunks: list[list[SegmentSlot]] = []
    cur: list[SegmentSlot] = []
    for seg in segs:
        if not cur:
            cur = [seg]
            continue
        span_sec = (seg.end_ms - cur[0].start_ms) / 1000.0
        cur_sec = (cur[-1].end_ms - cur[0].start_ms) / 1000.0
        if span_sec > max_sec or (cur_sec >= target_sec and span_sec > target_sec + 5.0):
            chunks.append(cur)
            cur = [seg]
        else:
            cur.append(seg)
    if cur:
        if (
            chunks
            and ((cur[-1].end_ms - cur[0].start_ms) / 1000.0 < 25.0)
            and ((cur[-1].end_ms - chunks[-1][0].start_ms) / 1000.0 <= 120.0)
        ):
            chunks[-1].extend(cur)
        else:
            chunks.append(cur)
    return chunks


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


def _extract_modality_tokens(usage: dict[str, Any]) -> tuple[int, int]:
    audio_tok = 0
    text_tok = 0
    for d in usage.get("promptTokensDetails") or []:
        if not isinstance(d, dict):
            continue
        mod = str(d.get("modality") or "").upper()
        cnt = int(d.get("tokenCount") or 0)
        if mod == "AUDIO":
            audio_tok += cnt
        elif mod == "TEXT":
            text_tok += cnt
    return audio_tok, text_tok


def calc_krw_2026(prompt_tok: int, out_tok: int, thk_tok: int, opts: EngineOptions) -> float:
    in_krw_1m = opts.in_usd_per_1m * opts.usd_krw
    out_krw_1m = opts.out_usd_per_1m * opts.usd_krw
    return (prompt_tok * in_krw_1m + (out_tok + thk_tok) * out_krw_1m) / 1_000_000.0


def _make_seg_payloads(segs: list[SegmentSlot], clip_start_ms: int) -> list[dict[str, Any]]:
    out = []
    for idx, s in enumerate(segs):
        item: dict[str, Any] = {
            "id": idx,
            "rel_start_sec": round(max(0.0, (s.start_ms - clip_start_ms) / 1000.0), 2),
            "rel_end_sec": round(max(0.0, (s.end_ms - clip_start_ms) / 1000.0), 2),
            "draft": s.local_text,
        }
        if s.is_gap:
            item["is_gap"] = True
        out.append(item)
    return out


def call_gemini_chunk(
    cfg: VertexConfig,
    headers_factory: Callable[[str, str], dict[str, str]],
    *,
    cache_dir: Path | None,
    cache_key: str,
    wav_bytes: bytes,
    ch_segs: list[SegmentSlot],
    clip_start_ms: int,
    duration_ms: int,
    ctx_before: str,
    ctx_after: str,
    opts: EngineOptions,
    max_output_tokens: int,
    bypass_cache: bool = False,
) -> dict[str, Any]:
    """Call Vertex Gemini once for a chunk; only cache clean `finish_reason == 'STOP'` responses."""
    import httpx

    cpath = (cache_dir / f"{cache_key}.json") if cache_dir else None
    if cpath and not bypass_cache and cpath.exists():
        cached = json.loads(cpath.read_text(encoding="utf-8"))
        if (
            not cached.get("block_reason")
            and not cached.get("parse_error")
            and cached.get("finish_reason") == "STOP"
        ):
            return cached

    system_prompt = SYSTEM_PROMPT_V3_GAP if any(s.is_gap for s in ch_segs) else SYSTEM_PROMPT_V2
    payload = {
        "clip_duration_sec": round(duration_ms / 1000.0, 2),
        "context_before": ctx_before,
        "segments": _make_seg_payloads(ch_segs, clip_start_ms),
        "context_after": ctx_after,
    }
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
        "generationConfig": {
            "temperature": opts.temperature,
            "candidateCount": 1,
            "maxOutputTokens": max_output_tokens,
            "responseMimeType": "application/json",
            "responseSchema": SEGMENTS_SCHEMA,
            "thinkingConfig": {"thinkingBudget": opts.thinking_budget},
        },
    }

    req_timeout = httpx.Timeout(opts.timeout_sec, connect=15.0)
    t0 = time.perf_counter()
    resp = None
    last_err: str | None = None
    with httpx.Client(trust_env=False, follow_redirects=False) as client:
        for attempt in range(1, max(1, opts.http_retries) + 1):
            headers = headers_factory(cfg.endpoint, cfg.project_id)
            try:
                resp = client.post(cfg.endpoint, headers=headers, json=body, timeout=req_timeout)
                if resp.status_code in {401, 403}:
                    resp.raise_for_status()
                if resp.status_code in {429, 500, 502, 503, 504}:
                    last_err = f"http_status:{resp.status_code}"
                    if attempt < opts.http_retries:
                        time.sleep(2.0 * attempt)
                        resp = None
                        continue
                    resp = None
                    break
                if resp.status_code >= 400:
                    last_err = f"http_status:{resp.status_code}"
                    resp = None
                    break
                break
            except httpx.HTTPStatusError:
                raise
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_err = f"http_exc:{type(exc).__name__}"
                resp = None
                if attempt < opts.http_retries:
                    time.sleep(2.0 * attempt)
                    continue
                break

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    draft_alnum = sum(len(normalize_alnum(s.local_text)) for s in ch_segs)

    if resp is None:
        return {
            "cache_key": cache_key,
            "duration_ms": duration_ms,
            "elapsed_ms": elapsed_ms,
            "block_reason": None,
            "finish_reason": "HTTP_ERROR",
            "parse_error": last_err or "http_unknown_error",
            "prompt_tokens": 0,
            "audio_tokens": 0,
            "text_tokens": 0,
            "output_tokens": 0,
            "thoughts_tokens": 0,
            "n_segs": len(ch_segs),
            "draft_alnum_len": draft_alnum,
            "out_alnum_len": 0,
            "segments": None,
        }

    env = resp.json()
    usage = env.get("usageMetadata") or {}
    audio_tok, text_tok = _extract_modality_tokens(usage)
    p_tok = int(usage.get("promptTokenCount") or 0)
    o_tok = int(usage.get("candidatesTokenCount") or 0)
    thk_tok = int(usage.get("thoughtsTokenCount") or 0)

    pf = env.get("promptFeedback") or {}
    block_reason = pf.get("blockReason")

    cands = env.get("candidates") or []
    cand0 = cands[0] if cands else {}
    finish_reason = cand0.get("finishReason")
    raw_text = "".join(
        str(p["text"])
        for p in ((cand0.get("content") or {}).get("parts") or [])
        if isinstance(p, dict) and "text" in p
    )

    parsed_segs = None
    parse_error = None
    if not block_reason:
        try:
            obj = json.loads(raw_text)
            if isinstance(obj, dict) and isinstance(obj.get("segments"), list):
                parsed_segs = obj["segments"]
            else:
                parse_error = "missing_segments_array"
        except Exception as exc:
            parse_error = f"json_error:{type(exc).__name__}"

    out_alnum = (
        sum(len(normalize_alnum(str(s.get("text", "")))) for s in parsed_segs if isinstance(s, dict))
        if parsed_segs
        else 0
    )

    rec = {
        "cache_key": cache_key,
        "duration_ms": duration_ms,
        "elapsed_ms": elapsed_ms,
        "block_reason": block_reason,
        "finish_reason": finish_reason,
        "parse_error": parse_error,
        "prompt_tokens": p_tok,
        "audio_tokens": audio_tok,
        "text_tokens": text_tok,
        "output_tokens": o_tok,
        "thoughts_tokens": thk_tok,
        "n_segs": len(ch_segs),
        "draft_alnum_len": draft_alnum,
        "out_alnum_len": out_alnum,
        "segments": parsed_segs,
    }
    if cpath and not block_reason and not parse_error and finish_reason == "STOP":
        cpath.parent.mkdir(parents=True, exist_ok=True)
        tmp = cpath.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(cpath)
    return rec


def process_chunk_with_recovery(
    cfg: VertexConfig,
    headers_factory: Callable[[str, str], dict[str, str]],
    *,
    run_id: str,
    ci: int,
    ch_segs: list[SegmentSlot],
    wav_path: Path,
    s_ms: int,
    e_ms: int,
    ctx_before: str,
    ctx_after: str,
    cache_dir: Path | None,
    opts: EngineOptions,
    call_fn: Callable[..., dict[str, Any]] = call_gemini_chunk,
) -> dict[str, Any]:
    """Run primary 90s call; on rejection, run parallel 45s half-split (+ optional 1x retry
    if a half hits stochastic `prompt_blocked:SAFETY`), then fall back failed halves to draft.
    """
    draft_texts = [s.local_text for s in ch_segs]
    wb = slice_wav_bytes(wav_path, s_ms, e_ms)
    primary_rec = call_fn(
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
    ok, reason, out_texts = validate_and_guard_segments_v3(draft_texts, primary_rec)

    all_recs = [primary_rec]
    retry_used = False
    retry_recovered_halves = 0
    retry_failed_halves = 0
    retry_reasons: list[str] = []

    if ok and out_texts is not None:
        final_texts = out_texts
        final_status = "primary_ok"
    elif len(ch_segs) >= 2:
        retry_used = True
        mid = len(ch_segs) // 2
        left_segs = ch_segs[:mid]
        right_segs = ch_segs[mid:]
        split_ms = (left_segs[-1].end_ms + right_segs[0].start_ms) // 2
        split_ms = max(s_ms + 500, min(e_ms - 500, split_ms))

        halves = [
            (0, left_segs, s_ms, split_ms, ctx_before, right_segs[0].local_text),
            (1, right_segs, split_ms, e_ms, left_segs[-1].local_text, ctx_after),
        ]

        def _run_half(h_tuple):
            hi, h_segs, hs_ms, he_ms, h_cb, h_ca = h_tuple
            h_wb = slice_wav_bytes(wav_path, hs_ms, he_ms)
            h_drafts = [s.local_text for s in h_segs]
            h_recs = []
            h_ok = False
            h_reason = ""
            h_out = None
            attempts = 1 + max(0, opts.safety_half_retries)
            for try_idx in range(attempts):
                h_rec = call_fn(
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
                h_ok, h_reason, h_out = validate_and_guard_segments_v3(h_drafts, h_rec)
                if h_ok or not h_reason.startswith("prompt_blocked:"):
                    break
            return hi, h_segs, h_recs, h_ok, h_reason, h_out

        with ThreadPoolExecutor(max_workers=2) as hpool:
            half_results = list(hpool.map(_run_half, halves))

        final_texts = []
        for hi, h_segs, h_recs, h_ok, h_reason, h_out in half_results:
            all_recs.extend(h_recs)
            if h_ok and h_out is not None:
                final_texts.extend(h_out)
                retry_recovered_halves += 1
            else:
                final_texts.extend([s.local_text for s in h_segs])
                retry_failed_halves += 1
                retry_reasons.append(f"h{hi}:{h_reason}")

        final_status = (
            "retry_full_ok"
            if retry_failed_halves == 0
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
        "primary_ok": ok,
        "primary_reason": reason,
        "retry_used": retry_used,
        "retry_recovered_halves": retry_recovered_halves,
        "retry_failed_halves": retry_failed_halves,
        "retry_reasons": retry_reasons,
        "final_status": final_status,
        "draft_texts": draft_texts,
        "final_texts": final_texts,
        "recs": all_recs,
    }


def _pct(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    return round(sorted_vals[min(len(sorted_vals) - 1, int(len(sorted_vals) * q))], 2)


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
    dur_ms = wav_duration_ms(wav_path)
    dur_min = round(dur_ms / 60000.0, 2)
    segs = (
        insert_gap_slots(base_segs, dur_ms, min_gap_ms=opts.min_gap_ms, max_slot_ms=opts.max_gap_slot_ms)
        if opts.enable_gap_slots
        else list(base_segs)
    )
    chunks = group_segments_into_chunks(segs, target_sec=opts.target_chunk_sec, max_sec=opts.max_chunk_sec)
    n_gaps = sum(1 for s in segs if s.is_gap)

    clova_units = max(1, (dur_ms + CLOVA_UNIT_MS - 1) // CLOVA_UNIT_MS)
    clova_ref_krw = round(clova_units * DEFAULT_CLOVA_KRW_PER_15S, 1)
    est_krw_2026 = round(dur_min * 4.0, 1)

    plan_chunks = []
    for ci, ch in enumerate(chunks):
        s_ms = 0 if ci == 0 else (chunks[ci - 1][-1].end_ms + ch[0].start_ms) // 2
        e_ms = dur_ms if ci == len(chunks) - 1 else (ch[-1].end_ms + chunks[ci + 1][0].start_ms) // 2
        plan_chunks.append(
            {
                "chunk": ci,
                "clip_start_s": round(s_ms / 1000.0, 2),
                "clip_end_s": round(e_ms / 1000.0, 2),
                "dur_s": round((e_ms - s_ms) / 1000.0, 2),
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
            "est_krw_2027_ref": round(est_krw_2026 * 2.0, 1),
            "clova_full_ref_krw": clova_ref_krw,
            "chunks": plan_chunks,
        }

    if cfg is None:
        raise ValueError("VertexConfig is required when dry_run=False.")

    silence_http_logs()
    hf = headers_factory or AdcHeaderFactory()
    if headers_factory is None:
        # Warm up ADC once on main thread before fan-out
        _ = hf(cfg.endpoint, cfg.project_id)

    log(
        f"[long90] start: dur={dur_min}min | segs={len(segs)} (gaps={n_gaps}) | "
        f"chunks={len(chunks)} | workers={opts.workers} | model={cfg.model}"
    )

    t0 = time.perf_counter()
    results_by_ci: dict[int, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=max(1, opts.workers)) as pool:
        futs = {}
        for ci, ch in enumerate(chunks):
            s_ms = 0 if ci == 0 else (chunks[ci - 1][-1].end_ms + ch[0].start_ms) // 2
            e_ms = dur_ms if ci == len(chunks) - 1 else (ch[-1].end_ms + chunks[ci + 1][0].start_ms) // 2
            cb = chunks[ci - 1][-1].local_text if ci > 0 else ""
            ca = chunks[ci + 1][0].local_text if ci + 1 < len(chunks) else ""
            fut = pool.submit(
                process_chunk_with_recovery,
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
            )
            futs[fut] = ci
        for fut in as_completed(futs):
            ci = futs[fut]
            res = fut.result()
            results_by_ci[ci] = res
            p_lat = round(res["recs"][0]["elapsed_ms"] / 1000.0, 2)
            log(
                f"  c{ci:02d}/{len(chunks)-1:02d} ({res['dur_ms']/1000:5.1f}s, {res['n_segs']}s) "
                f"status={res['final_status']} reason={res['primary_reason']} lat={p_lat}s"
            )
    wall_s = round(time.perf_counter() - t0, 1)

    aligned_segments: list[dict[str, Any]] = []
    chunk_summaries: list[dict[str, Any]] = []
    all_recs: list[dict[str, Any]] = []
    intra_dups = 0
    chunk_dups = 0
    prev_last = ""

    seg_id = 0
    for ci, ch in enumerate(chunks):
        r = results_by_ci[ci]
        all_recs.extend(r["recs"])
        ft = r["final_texts"]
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
                "clip_start_s": round(r["clip_start_ms"] / 1000.0, 2),
                "clip_end_s": round(r["clip_end_ms"] / 1000.0, 2),
                "dur_s": round(r["dur_ms"] / 1000.0, 2),
                "n_segs": r["n_segs"],
                "primary_ok": r["primary_ok"],
                "primary_reason": r["primary_reason"],
                "final_status": r["final_status"],
                "retry_used": r["retry_used"],
                "retry_reasons": r["retry_reasons"],
                "calls": len(r["recs"]),
                "draft_chars": d_alnum,
                "out_chars": o_alnum,
                "len_ratio": round(o_alnum / max(1, d_alnum), 3),
                "primary_lat_s": round(r["recs"][0]["elapsed_ms"] / 1000.0, 2),
                "thk_tokens": sum(int(x.get("thoughts_tokens") or 0) for x in r["recs"]),
            }
        )
        for seg_obj, out_txt in zip(ch, ft):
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
                    "delta_chars": len(normalize_alnum(out_txt)) - len(normalize_alnum(seg_obj.local_text)),
                }
            )

    ptok = sum(int(x.get("prompt_tokens") or 0) for x in all_recs)
    atok = sum(int(x.get("audio_tokens") or 0) for x in all_recs)
    ttok = sum(int(x.get("text_tokens") or 0) for x in all_recs)
    otok = sum(int(x.get("output_tokens") or 0) for x in all_recs)
    thk = sum(int(x.get("thoughts_tokens") or 0) for x in all_recs)
    krw_2026 = round(calc_krw_2026(ptok, otok, thk, opts), 1)
    lats = sorted(c["primary_lat_s"] for c in chunk_summaries)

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
        "primary_chunks": len(chunks),
        "total_api_calls": len(all_recs),
        "primary_rejected": sum(1 for c in chunk_summaries if not c["primary_ok"]),
        "safety_blocks": sum(1 for x in all_recs if x.get("block_reason") == "SAFETY"),
        "half_split_retries": sum(1 for c in chunk_summaries if c["retry_used"]),
        "retry_recovered_halves": sum(results_by_ci[i]["retry_recovered_halves"] for i in range(len(chunks))),
        "retry_failed_halves": sum(results_by_ci[i]["retry_failed_halves"] for i in range(len(chunks))),
        "http_errors": sum(1 for x in all_recs if x.get("finish_reason") == "HTTP_ERROR"),
        "thk_leaks": sum(1 for x in all_recs if int(x.get("thoughts_tokens") or 0) > 0),
        "intra_seg_dups_ge2w": intra_dups,
        "chunk_dups_ge2w": chunk_dups,
        "local_chars_norm": sum(len(normalize_alnum(s["local_text"])) for s in aligned_segments),
        "long90_chars_norm": sum(len(normalize_alnum(s["long90_text"])) for s in aligned_segments),
        "tokens_prompt_audio_text_out_thk": [ptok, atok, ttok, otok, thk],
        "krw_2026": krw_2026,
        "krw_per_min_2026": round(krw_2026 / max(0.01, dur_min), 2),
        "krw_2027_ref": round(krw_2026 * 2.0, 1),
        "clova_full_ref_krw": clova_ref_krw,
        "cost_ratio_vs_clova_2026_pct": round(krw_2026 / max(1.0, clova_ref_krw) * 100.0, 1),
        "lat_p50_p90_p95_max_s": [
            round(statistics.median(lats), 2) if lats else 0.0,
            _pct(lats, 0.90),
            _pct(lats, 0.95),
            round(max(lats), 2) if lats else 0.0,
        ],
        "chunks_lat_gt_20s": sum(1 for x in lats if x > 20.0),
        "wall_s": wall_s,
    }
    return {
        "summary": summary,
        "chunks": chunk_summaries,
        "segments": aligned_segments,
    }
