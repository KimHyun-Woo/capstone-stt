"""long90_v2 Prototype: Segment-Array JSON + Tail-Drop Half-Split Retry + Forensic Prompt Fixes.

Addresses all 5 technical defects diagnosed in `run_long90_forensics.py`:
  1. Segment-array JSON output (`{"segments": [{"id": int, "text": str}]}`) with relative
     segment timestamps (`rel_start_sec`, `rel_end_sec`) to preserve segment timestamps AND
     enable per-segment tail-drop detection.
  2. Automatic 1-depth half-split (45s) retry whenever a 90s chunk is rejected by the guard
     (parse error, non-STOP finish, ID mismatch, chunk severe truncation <0.55x, runaway >2.2x,
     or multi-segment / unabsorbed large-segment tail drop). Failed halves safely fall back
     to local Whisper draft.
  3. Arabic numeral preservation rule (directly targeting the 7 Arabic->Hangul drops).
  4. Anti-hallucination / minimal-edit rule for noisy or ambiguous spans (targeting F221576's
     46 Gemini-only multi-char content insertions) + anti-stutter / controlled-filler wording.
  5. Strict intra-chunk segment boundary duplication telemetry & timestamp alignment audit.

Safety & governance:
  - Leaves all Git repositories 100% untouched.
  - Silences httpx/httpcore logs (zero credentials/project_id/URLs printed).
  - Atomically caches every chunk and half-split response in `experiments/cache/gemini_longchunk_v2/`.
  - Saves and prints ONLY numeric aggregates & structural diagnostics (ZERO AI-Hub text).
"""

from __future__ import annotations

import argparse
import base64
import csv
import difflib
import json
import statistics
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

EXP_ROOT = Path(__file__).resolve().parent
WEB_ROOT = Path(__file__).resolve().parents[1] / "verify-web-v2-2023f7e" / "web-service"
WEB_SRC = WEB_ROOT / "src"
for p in (EXP_ROOT, WEB_SRC):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import httpx
from stt_service.adapters.engines.vertex import AdcHeaders
from stt_service.comparison_cer import exact_edit_distance
from stt_service.domain.clova import CLOVA_UNIT_MS
from stt_service.main import silence_http_client_logs

from lib.cache import ExperimentCache
from lib.dataset import discover_catalog
from lib.hybrid_live import _ensure_16k_mono_wav
from lib.hybrid_sim import build_baseline_result
from lib.metrics import (
    SPOKEN_FILLERS,
    _ENG_RE,
    _NUM_RE,
    _TOKEN_TRIM_RE,
    edit_ops,
    normalize,
    normalize_content,
    token_multiset_recall,
)
from run_28s_live_llm_clova import resplit_v2_words_to_15s
from run_gemini_audio_pilot import (
    CLOVA_FULL_DIR,
    OOD_EDU5_IDS,
    _calc_krw,
    _extract_modality_tokens,
    load_vertex_config_and_pricing,
    slice_wav_bytes,
)
from run_gemini_longchunk_pilot import (
    _filler_count,
    group_segments_into_long_chunks,
)

CACHE_DIR = EXP_ROOT / "cache" / "gemini_longchunk_v2"
OUT_DIR = EXP_ROOT / "outputs" / "gemini_longchunk_v2"
B2_PER_FILE_CSV = EXP_ROOT / "outputs" / "gemini_longchunk_pilot" / "ood5_long90_per_file.csv"

SEGMENTS_SCHEMA = {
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
    "6. Output ONLY valid JSON matching the schema: {\"segments\": [{\"id\": 0, \"text\": \"...\"}, ...]}."
)


def _clean_words(text: str) -> list[str]:
    return [c for t in text.split() if (c := _TOKEN_TRIM_RE.sub("", t).lower())]


def _boundary_overlap_words(prev_text: str, next_text: str, max_words: int = 8) -> int:
    pw = _clean_words(prev_text)[-max_words:]
    nw = _clean_words(next_text)[:max_words]
    if not pw or not nw:
        return 0
    best = 0
    for k in range(1, min(len(pw), len(nw)) + 1):
        if pw[-k:] == nw[:k]:
            best = k
    return best


def _count_immediate_uni_repeats(text: str) -> int:
    w = _clean_words(text)
    return sum(1 for i in range(1, len(w)) if w[i] == w[i - 1])


def validate_and_guard_segments(
    draft_texts: list[str],
    rec: dict[str, Any],
) -> tuple[bool, str, list[str] | None]:
    """Validate segment-JSON output & detect chunk or per-segment tail-drop / runaway."""
    if rec.get("parse_error"):
        return False, f"parse_error:{rec['parse_error']}", None
    if rec.get("finish_reason") != "STOP":
        return False, f"finish:{rec.get('finish_reason')}", None

    raw_segs = rec.get("segments")
    n = len(draft_texts)
    if not isinstance(raw_segs, list) or len(raw_segs) != n:
        return False, f"seg_count_mismatch:{len(raw_segs) if isinstance(raw_segs, list) else -1}_vs_{n}", None

    by_id: dict[int, str] = {}
    for item in raw_segs:
        if not isinstance(item, dict) or "id" not in item or not isinstance(item.get("text"), str):
            return False, "invalid_seg_item", None
        try:
            sid = int(item["id"])
        except Exception:
            return False, "non_int_id", None
        if sid in by_id or sid < 0 or sid >= n:
            return False, "id_out_of_range_or_dup", None
        by_id[sid] = item["text"].strip()

    if len(by_id) != n:
        return False, "missing_ids", None

    out_texts = [by_id[i] for i in range(n)]

    # 1. Whole-chunk length guard (same core thresholds as long90_b2)
    draft_lens = [len(normalize(t)) for t in draft_texts]
    out_lens = [len(normalize(t)) for t in out_texts]
    ln = sum(draft_lens)
    cn = sum(out_lens)
    if ln >= 20 and cn < ln * 0.55:
        return False, "chunk_severe_truncation", None
    if cn > max(ln * 2.2, ln + 120):
        return False, "chunk_runaway_expansion", None

    # 2. Per-segment omission / tail-drop guard
    # Distinguish true dropped segment from harmless boundary word shift into neighbor
    severe_drop_count = 0
    unabsorbed_large_drop = False
    for i in range(n):
        dl = draft_lens[i]
        ol = out_lens[i]
        if dl >= 25 and ol < dl * 0.30:
            # Check if adjacent segments absorbed at least 50% of the missing chars
            missing = dl - ol
            neighbor_gain = 0
            if i > 0:
                neighbor_gain += max(0, out_lens[i - 1] - draft_lens[i - 1])
            if i + 1 < n:
                neighbor_gain += max(0, out_lens[i + 1] - draft_lens[i + 1])
            if neighbor_gain < missing * 0.50:
                severe_drop_count += 1
                if dl >= 40 and ol < dl * 0.20:
                    unabsorbed_large_drop = True

    if severe_drop_count >= 2:
        return False, f"multi_seg_drop:{severe_drop_count}", None
    if unabsorbed_large_drop:
        return False, "large_seg_wipeout", None

    return True, "ok", out_texts


def call_gemini_v2(
    cfg,
    headers_factory: AdcHeaders,
    *,
    cache_key: str,
    wav_bytes: bytes,
    seg_payloads: list[dict[str, Any]],
    ctx_before: str,
    ctx_after: str,
    duration_ms: int,
    max_output_tokens: int = 2560,
) -> dict[str, Any]:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cpath = CACHE_DIR / f"{cache_key}.json"
    if cpath.exists():
        return json.loads(cpath.read_text(encoding="utf-8"))

    payload = {
        "clip_duration_sec": round(duration_ms / 1000.0, 2),
        "context_before": ctx_before,
        "segments": seg_payloads,
        "context_after": ctx_after,
    }
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT_V2}]},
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
            "temperature": 0,
            "candidateCount": 1,
            "maxOutputTokens": max_output_tokens,
            "responseMimeType": "application/json",
            "responseSchema": SEGMENTS_SCHEMA,
            "thinkingConfig": {"thinkingBudget": 0},
        },
    }

    req_timeout = httpx.Timeout(60.0, connect=15.0)
    t0 = time.perf_counter()
    resp = None
    last_err: str | None = None
    with httpx.Client(trust_env=False, follow_redirects=False) as client:
        for attempt in range(1, 4):
            headers = headers_factory(cfg.endpoint, cfg.project_id)
            try:
                resp = client.post(cfg.endpoint, headers=headers, json=body, timeout=req_timeout)
                if resp.status_code in {401, 403}:
                    resp.raise_for_status()
                if resp.status_code in {429, 500, 502, 503, 504}:
                    last_err = f"http_status:{resp.status_code}"
                    if attempt < 3:
                        time.sleep(2.5 * attempt)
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
                if attempt < 3:
                    time.sleep(2.5 * attempt)
                    continue
                break

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    draft_joined = " ".join(s["draft"] for s in seg_payloads)
    if resp is None:
        # Uncached synthetic error record so caller can half-retry or safely fall back to local draft
        return {
            "cache_key": cache_key,
            "duration_ms": duration_ms,
            "elapsed_ms": elapsed_ms,
            "finish_reason": "HTTP_ERROR",
            "prompt_tokens": 0,
            "audio_tokens": 0,
            "text_tokens": 0,
            "output_tokens": 0,
            "thoughts_tokens": 0,
            "n_segs": len(seg_payloads),
            "draft_alnum_len": len(normalize(draft_joined)),
            "out_alnum_len": 0,
            "segments": None,
            "parse_error": last_err or "http_unknown_error",
        }

    env = resp.json()
    usage = env.get("usageMetadata") or {}
    audio_tok, text_tok = _extract_modality_tokens(usage)
    p_tok = int(usage.get("promptTokenCount") or 0)
    o_tok = int(usage.get("candidatesTokenCount") or 0)
    thk_tok = int(usage.get("thoughtsTokenCount") or 0)

    cand = (env.get("candidates") or [{}])[0]
    finish_reason = cand.get("finishReason")
    raw_text = "".join(
        str(p["text"])
        for p in ((cand.get("content") or {}).get("parts") or [])
        if isinstance(p, dict) and "text" in p
    )

    parsed_segs = None
    parse_error = None
    try:
        obj = json.loads(raw_text)
        if isinstance(obj, dict) and isinstance(obj.get("segments"), list):
            parsed_segs = obj["segments"]
        else:
            parse_error = "missing_segments_array"
    except Exception as exc:
        parse_error = f"json_error:{type(exc).__name__}"

    out_joined = (
        " ".join(str(s.get("text", "")).strip() for s in parsed_segs if isinstance(s, dict))
        if parsed_segs
        else ""
    )

    rec = {
        "cache_key": cache_key,
        "duration_ms": duration_ms,
        "elapsed_ms": elapsed_ms,
        "finish_reason": finish_reason,
        "prompt_tokens": p_tok,
        "audio_tokens": audio_tok,
        "text_tokens": text_tok,
        "output_tokens": o_tok,
        "thoughts_tokens": thk_tok,
        "n_segs": len(seg_payloads),
        "draft_alnum_len": len(normalize(draft_joined)),
        "out_alnum_len": len(normalize(out_joined)),
        "segments": parsed_segs,
        "parse_error": parse_error,
    }
    tmp = cpath.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(cpath)
    return rec


def _make_seg_payloads(segs: list[Any], clip_start_ms: int) -> list[dict[str, Any]]:
    out = []
    for idx, s in enumerate(segs):
        out.append(
            {
                "id": idx,
                "rel_start_sec": round(max(0.0, (s.start_ms - clip_start_ms) / 1000.0), 2),
                "rel_end_sec": round(max(0.0, (s.end_ms - clip_start_ms) / 1000.0), 2),
                "draft": s.local_text,
            }
        )
    return out


def _process_chunk_with_half_retry(
    cfg,
    headers_factory: AdcHeaders,
    *,
    fid: str,
    ci: int,
    ch_segs: list[Any],
    wav_16k: Path,
    s_ms: int,
    e_ms: int,
    ctx_before: str,
    ctx_after: str,
) -> dict[str, Any]:
    """Run primary 90s call; if rejected and len(ch_segs) >= 2, run 1-depth 45s half-split retry."""
    draft_texts = [s.local_text for s in ch_segs]
    wb = slice_wav_bytes(wav_16k, s_ms, e_ms)
    primary_rec = call_gemini_v2(
        cfg,
        headers_factory,
        cache_key=f"{fid}_long90_v2_c{ci:02d}",
        wav_bytes=wb,
        seg_payloads=_make_seg_payloads(ch_segs, s_ms),
        ctx_before=ctx_before,
        ctx_after=ctx_after,
        duration_ms=e_ms - s_ms,
        max_output_tokens=2560,
    )
    ok, reason, out_texts = validate_and_guard_segments(draft_texts, primary_rec)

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
            h_wb = slice_wav_bytes(wav_16k, hs_ms, he_ms)
            h_rec = call_gemini_v2(
                cfg,
                headers_factory,
                cache_key=f"{fid}_long90_v2_c{ci:02d}_h{hi}",
                wav_bytes=h_wb,
                seg_payloads=_make_seg_payloads(h_segs, hs_ms),
                ctx_before=h_cb,
                ctx_after=h_ca,
                duration_ms=he_ms - hs_ms,
                max_output_tokens=1536,
            )
            return hi, h_segs, h_rec

        with ThreadPoolExecutor(max_workers=2) as hpool:
            half_results = list(hpool.map(_run_half, halves))

        final_texts = []
        for hi, h_segs, h_rec in half_results:
            all_recs.append(h_rec)
            h_drafts = [s.local_text for s in h_segs]
            h_ok, h_reason, h_out = validate_and_guard_segments(h_drafts, h_rec)
            if h_ok and h_out is not None:
                final_texts.extend(h_out)
                retry_recovered_halves += 1
            else:
                final_texts.extend(h_drafts)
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
        "fid": fid,
        "ci": ci,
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


def _load_b2_baseline() -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    if not B2_PER_FILE_CSV.exists():
        return out
    with B2_PER_FILE_CSV.open("r", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if r["mode"] == "long90_b2_all5":
                out[r["file_id"]] = {
                    "clean_cer": float(r["hyp_clean_cer"]),
                    "cont_cer": float(r["hyp_cont_cer"]),
                    "ins": int(r["hyp_ins"]),
                    "fillers": int(r["fillers_hyp"]),
                    "krw_text": float(r["krw_text"]),
                    "krw_cons": float(r["krw_cons"]),
                    "wall_s": float(r["wall_s"]),
                }
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--files",
        nargs="+",
        default=["F221584", "F221576"],
        help="File IDs to run (or 'all' for full OOD_EDU_5).",
    )
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--tag", default=None, help="Output report filename prefix.")
    args = parser.parse_args()

    target_fids = list(OOD_EDU5_IDS) if args.files == ["all"] else list(args.files)
    tag = args.tag or ("ood5_v2" if len(target_fids) == 5 else f"smoke_{'_'.join(target_fids)}_v2")

    silence_http_client_logs()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    cfg, pricing = load_vertex_config_and_pricing()
    headers_factory = AdcHeaders()
    catalog = discover_catalog()
    cache = ExperimentCache()
    b2_map = _load_b2_baseline()

    # Prepare file plans
    plans: dict[str, dict[str, Any]] = {}
    tot_chunks = 0
    for fid in target_fids:
        sample = catalog[fid]
        dur_ms = sample.duration_ms()
        file_units = max(1, (dur_ms + CLOVA_UNIT_MS - 1) // CLOVA_UNIT_MS)
        utts = sample.load_utterances()
        ref_clean_text = " ".join(u.clean_form for u in utts)
        ref_eval5_norm = normalize(" ".join(u.raw_form for u in utts))
        clova_full_text = json.loads((CLOVA_FULL_DIR / f"{fid}.json").read_text(encoding="utf-8"))["text"]

        raw_v2 = cache.load_v2("preserve_all_28s_fb", fid)
        raw_15s = resplit_v2_words_to_15s(raw_v2, max_sec=15.0, mode="smart")
        baseline = build_baseline_result(fid, raw_15s, dur_ms)
        segs = baseline.segments
        long_chunks = group_segments_into_long_chunks(segs, target_sec=90.0, max_sec=105.0)
        tot_chunks += len(long_chunks)

        plans[fid] = {
            "sample": sample,
            "dur_ms": dur_ms,
            "clv_full_krw": file_units * pricing["clova_unit_krw"],
            "ref_clean_text": ref_clean_text,
            "ref_clean_norm": normalize(ref_clean_text),
            "ref_cont_norm": normalize_content(ref_clean_text),
            "ref_eval5_norm": ref_eval5_norm,
            "clova_full_text": clova_full_text,
            "segs": segs,
            "loc_text": " ".join(s.local_text for s in segs),
            "long_chunks": long_chunks,
        }

    print(
        f"[long90_v2] Running {len(target_fids)} files ({target_fids}), primary_chunks={tot_chunks}",
        flush=True,
    )
    # Warm up ADC headers once
    _ = headers_factory(cfg.endpoint, cfg.project_id)

    chunk_results: dict[tuple[str, int], dict[str, Any]] = {}
    file_walls: dict[str, float] = {}

    with tempfile.TemporaryDirectory(prefix="gemini-long90-v2-") as tmp_str:
        tmp_dir = Path(tmp_str)
        for fid in target_fids:
            p = plans[fid]
            wav_16k = _ensure_16k_mono_wav(p["sample"].wav_path, tmp_dir)
            chunks = p["long_chunks"]
            t0 = time.perf_counter()
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                futs = {}
                for ci, ch in enumerate(chunks):
                    s_ms = 0 if ci == 0 else (chunks[ci - 1][-1].end_ms + ch[0].start_ms) // 2
                    e_ms = p["dur_ms"] if ci == len(chunks) - 1 else (ch[-1].end_ms + chunks[ci + 1][0].start_ms) // 2
                    cb = chunks[ci - 1][-1].local_text if ci > 0 else ""
                    ca = chunks[ci + 1][0].local_text if ci + 1 < len(chunks) else ""
                    fut = pool.submit(
                        _process_chunk_with_half_retry,
                        cfg,
                        headers_factory,
                        fid=fid,
                        ci=ci,
                        ch_segs=ch,
                        wav_16k=wav_16k,
                        s_ms=s_ms,
                        e_ms=e_ms,
                        ctx_before=cb,
                        ctx_after=ca,
                    )
                    futs[fut] = ci
                for fut in as_completed(futs):
                    ci = futs[fut]
                    chunk_results[(fid, ci)] = fut.result()
            file_walls[fid] = round(time.perf_counter() - t0, 1)
            print(f"  [long90_v2] {fid}: {len(chunks)} chunks done in {file_walls[fid]:.1f}s", flush=True)

    # Evaluate per-file & aggregate
    per_file_rows: list[dict[str, Any]] = []
    chunk_rows: list[dict[str, Any]] = []

    tot_ref_c = tot_ref_k = tot_ref_e = 0
    tot_loc_c = tot_loc_k = 0
    tot_clv_c = tot_clv_k = 0
    tot_hyp_c = tot_hyp_k = tot_hyp_e = 0
    tot_s = tot_d = tot_i = tot_ld = 0
    tot_cs = tot_cd = tot_ci = 0
    tot_num_loc = tot_num_hyp = tot_num_clv = tot_num_tot = 0
    tot_eng_loc = tot_eng_hyp = tot_eng_clv = tot_eng_tot = 0
    tot_fill_loc = tot_fill_hyp = tot_fill_clv = 0
    tot_uni_rep_loc = tot_uni_rep_hyp = 0
    tot_ptok = tot_atok = tot_ttok = tot_otok = tot_thk = 0
    tot_clv_krw = 0.0
    tot_calls = tot_primary_rej = tot_retries = tot_retry_rec_halves = tot_retry_fail_halves = 0
    tot_thk_leaks = tot_intra_seg_dups_ge2w = tot_chunk_dups_ge2w = 0
    tot_segs_all = tot_segs_aligned = 0
    all_lats: list[float] = []

    for fid in target_fids:
        p = plans[fid]
        n_ch = len(p["long_chunks"])
        all_final_segs: list[str] = []
        chunk_joined_texts: list[str] = []

        f_ptok = f_atok = f_ttok = f_otok = f_thk = 0
        f_calls = f_prej = f_ret = f_rrec = f_rfail = f_thkl = 0
        f_intra_dups = 0
        f_lats: list[float] = []

        for ci in range(n_ch):
            res = chunk_results[(fid, ci)]
            all_final_segs.extend(res["final_texts"])
            ch_txt = " ".join(res["final_texts"])
            chunk_joined_texts.append(ch_txt)

            # Intra-chunk adjacent segment duplication check (>=2 consecutive words)
            intra_dups = sum(
                1
                for si in range(1, len(res["final_texts"]))
                if _boundary_overlap_words(res["final_texts"][si - 1], res["final_texts"][si]) >= 2
            )
            f_intra_dups += intra_dups

            recs = res["recs"]
            f_calls += len(recs)
            if not res["primary_ok"]:
                f_prej += 1
            if res["retry_used"]:
                f_ret += 1
                f_rrec += res["retry_recovered_halves"]
                f_rfail += res["retry_failed_halves"]

            for r in recs:
                f_ptok += r["prompt_tokens"]
                f_atok += r["audio_tokens"]
                f_ttok += r["text_tokens"]
                f_otok += r["output_tokens"]
                f_thk += r["thoughts_tokens"]
                if r["thoughts_tokens"] > 0:
                    f_thkl += 1
                f_lats.append(r["elapsed_ms"] / 1000.0)
                all_lats.append(r["elapsed_ms"] / 1000.0)

            d_joined = " ".join(res["draft_texts"])
            dn = normalize(d_joined)
            hn = normalize(ch_txt)
            # Chunk-level LOCO gain on Content
            rc, rk = p["ref_clean_norm"], p["ref_cont_norm"]
            base_loc_k = exact_edit_distance(normalize_content(p["loc_text"]), rk)
            fwd_chunks = [" ".join(s.local_text for s in ch) for ch in p["long_chunks"]]
            fwd_chunks[ci] = ch_txt
            fwd_k = exact_edit_distance(normalize_content(" ".join(fwd_chunks)), rk)

            chunk_rows.append(
                {
                    "file_id": fid,
                    "chunk": ci,
                    "dur_s": round(res["dur_ms"] / 1000.0, 1),
                    "n_segs": res["n_segs"],
                    "primary_ok": res["primary_ok"],
                    "primary_reason": res["primary_reason"],
                    "retry_used": res["retry_used"],
                    "final_status": res["final_status"],
                    "retry_reasons": ";".join(res["retry_reasons"]),
                    "draft_chars": len(dn),
                    "out_chars": len(hn),
                    "len_ratio": round(len(hn) / max(1, len(dn)), 3),
                    "edit_rate": round(exact_edit_distance(hn, dn) / max(1, len(dn)), 3),
                    "fwd_cont_gain_ed": base_loc_k - fwd_k,
                    "intra_seg_dups_ge2w": intra_dups,
                    "calls": len(recs),
                    "primary_out_tokens": recs[0]["output_tokens"],
                    "total_out_tokens": sum(r["output_tokens"] for r in recs),
                    "primary_lat_s": round(recs[0]["elapsed_ms"] / 1000.0, 2),
                    "thk_tokens": sum(r["thoughts_tokens"] for r in recs),
                }
            )

        # Inter-chunk boundary duplication check
        chunk_dups = sum(
            1
            for ci in range(1, len(chunk_joined_texts))
            if _boundary_overlap_words(chunk_joined_texts[ci - 1], chunk_joined_texts[ci]) >= 2
        )

        hyp_text = " ".join(all_final_segs)
        tot_segs_all += len(p["segs"])
        tot_segs_aligned += len(all_final_segs)
        assert len(all_final_segs) == len(p["segs"]), f"Timestamp segment count mismatch on {fid}"

        rc, rk, re_ = p["ref_clean_norm"], p["ref_cont_norm"], p["ref_eval5_norm"]
        lc, lk = normalize(p["loc_text"]), normalize_content(p["loc_text"])
        cc, ck = normalize(p["clova_full_text"]), normalize_content(p["clova_full_text"])
        hc, hk = normalize(hyp_text), normalize_content(hyp_text)

        loc_ced = exact_edit_distance(lc, rc)
        loc_ked = exact_edit_distance(lk, rk)
        clv_ced = exact_edit_distance(cc, rc)
        clv_ked = exact_edit_distance(ck, rk)
        hyp_ced = exact_edit_distance(hc, rc)
        hyp_ked = exact_edit_distance(hk, rk)
        hyp_eed = exact_edit_distance(hc, re_)

        hs, hd, hi, hld, _ = edit_ops(hc, rc)
        hcs, hcd, hci, _, _ = edit_ops(hk, rk)

        num_l, num_t = token_multiset_recall(p["ref_clean_text"], p["loc_text"], _NUM_RE)
        num_h, _ = token_multiset_recall(p["ref_clean_text"], hyp_text, _NUM_RE)
        num_c, _ = token_multiset_recall(p["ref_clean_text"], p["clova_full_text"], _NUM_RE)
        eng_l, eng_t = token_multiset_recall(p["ref_clean_text"], p["loc_text"], _ENG_RE)
        eng_h, _ = token_multiset_recall(p["ref_clean_text"], hyp_text, _ENG_RE)
        eng_c, _ = token_multiset_recall(p["ref_clean_text"], p["clova_full_text"], _ENG_RE)

        t_krw, c_krw = _calc_krw(f_ptok, f_atok, f_ttok, f_otok, f_thk, pricing)
        b2 = b2_map.get(fid, {})

        per_file_rows.append(
            {
                "file_id": fid,
                "dur_min": round(p["dur_ms"] / 60000.0, 2),
                "chunks": n_ch,
                "n_segs": len(p["segs"]),
                "calls": f_calls,
                "primary_rej": f_prej,
                "retries": f_ret,
                "retry_rec_halves": f_rrec,
                "retry_fail_halves": f_rfail,
                "local_clean_cer": round(loc_ced / len(rc) * 100, 2),
                "b2_clean_cer": b2.get("clean_cer"),
                "v2_clean_cer": round(hyp_ced / len(rc) * 100, 2),
                "clova_clean_cer": round(clv_ced / len(rc) * 100, 2),
                "local_cont_cer": round(loc_ked / len(rk) * 100, 2),
                "b2_cont_cer": b2.get("cont_cer"),
                "v2_cont_cer": round(hyp_ked / len(rk) * 100, 2),
                "clova_cont_cer": round(clv_ked / len(rk) * 100, 2),
                "v2_clean_sdi": f"{hs}/{hd}/{hi} (LD={hld})",
                "v2_cont_sdi": f"{hcs}/{hcd}/{hci}",
                "b2_ins": b2.get("ins"),
                "v2_ins": hi,
                "fillers_loc": _filler_count(p["loc_text"]),
                "fillers_b2": b2.get("fillers"),
                "fillers_v2": _filler_count(hyp_text),
                "fillers_clv": _filler_count(p["clova_full_text"]),
                "uni_rep_loc": _count_immediate_uni_repeats(p["loc_text"]),
                "uni_rep_v2": _count_immediate_uni_repeats(hyp_text),
                "intra_seg_dups_ge2w": f_intra_dups,
                "chunk_dups_ge2w": chunk_dups,
                "num_loc": num_l,
                "num_v2": num_h,
                "num_clv": num_c,
                "num_tot": num_t,
                "krw_text": round(t_krw, 1),
                "krw_cons": round(c_krw, 1),
                "b2_krw_cons": b2.get("krw_cons"),
                "clv_krw": round(p["clv_full_krw"], 1),
                "output_tokens": f_otok,
                "thk_leaks": f_thkl,
                "wall_s": file_walls[fid],
                "max_lat_s": round(max(f_lats), 2) if f_lats else 0.0,
            }
        )

        tot_ref_c += len(rc); tot_ref_k += len(rk); tot_ref_e += len(re_)
        tot_loc_c += loc_ced; tot_loc_k += loc_ked
        tot_clv_c += clv_ced; tot_clv_k += clv_ked
        tot_hyp_c += hyp_ced; tot_hyp_k += hyp_ked; tot_hyp_e += hyp_eed
        tot_s += hs; tot_d += hd; tot_i += hi; tot_ld += hld
        tot_cs += hcs; tot_cd += hcd; tot_ci += hci
        tot_num_loc += num_l; tot_num_hyp += num_h; tot_num_clv += num_c; tot_num_tot += num_t
        tot_eng_loc += eng_l; tot_eng_hyp += eng_h; tot_eng_clv += eng_c; tot_eng_tot += eng_t
        tot_fill_loc += _filler_count(p["loc_text"])
        tot_fill_hyp += _filler_count(hyp_text)
        tot_fill_clv += _filler_count(p["clova_full_text"])
        tot_uni_rep_loc += _count_immediate_uni_repeats(p["loc_text"])
        tot_uni_rep_hyp += _count_immediate_uni_repeats(hyp_text)
        tot_ptok += f_ptok; tot_atok += f_atok; tot_ttok += f_ttok; tot_otok += f_otok; tot_thk += f_thk
        tot_clv_krw += p["clv_full_krw"]
        tot_calls += f_calls; tot_primary_rej += f_prej; tot_retries += f_ret
        tot_retry_rec_halves += f_rrec; tot_retry_fail_halves += f_rfail
        tot_thk_leaks += f_thkl
        tot_intra_seg_dups_ge2w += f_intra_dups
        tot_chunk_dups_ge2w += chunk_dups

    tot_t_krw, tot_c_krw = _calc_krw(tot_ptok, tot_atok, tot_ttok, tot_otok, tot_thk, pricing)
    clean_rec = round((tot_loc_c - tot_hyp_c) / max(1, tot_loc_c - tot_clv_c) * 100, 1)
    cont_rec = round((tot_loc_k - tot_hyp_k) / max(1, tot_loc_k - tot_clv_k) * 100, 1)
    cost_ratio_text = round(tot_t_krw / tot_clv_krw * 100, 1)
    cost_ratio_cons = round(tot_c_krw / tot_clv_krw * 100, 1)

    summary = {
        "tag": tag,
        "files": target_fids,
        "n_files": len(target_fids),
        "primary_chunks": tot_chunks,
        "total_api_calls": tot_calls,
        "primary_rejected": tot_primary_rej,
        "half_split_retries": tot_retries,
        "retry_recovered_halves": tot_retry_rec_halves,
        "retry_failed_halves": tot_retry_fail_halves,
        "timestamp_segments_aligned": f"{tot_segs_aligned}/{tot_segs_all}",
        "local_clean_cer": round(tot_loc_c / tot_ref_c * 100, 2),
        "v2_clean_cer": round(tot_hyp_c / tot_ref_c * 100, 2),
        "clova_clean_cer": round(tot_clv_c / tot_ref_c * 100, 2),
        "clean_rec_pct": clean_rec,
        "clean_eff_cons": round(clean_rec / cost_ratio_cons, 2) if cost_ratio_cons else 0.0,
        "local_cont_cer": round(tot_loc_k / tot_ref_k * 100, 2),
        "v2_cont_cer": round(tot_hyp_k / tot_ref_k * 100, 2),
        "clova_cont_cer": round(tot_clv_k / tot_ref_k * 100, 2),
        "cont_rec_pct": cont_rec,
        "cont_eff_cons": round(cont_rec / cost_ratio_cons, 2) if cost_ratio_cons else 0.0,
        "v2_eval5_cer": round(tot_hyp_e / tot_ref_e * 100, 2),
        "v2_clean_sdi": f"{tot_s}/{tot_d}/{tot_i} (LD={tot_ld})",
        "v2_cont_sdi": f"{tot_cs}/{tot_cd}/{tot_ci}",
        "fillers_loc_clv_v2": f"{tot_fill_loc}/{tot_fill_clv}/{tot_fill_hyp}",
        "uni_rep_loc_v2": f"{tot_uni_rep_loc}/{tot_uni_rep_hyp}",
        "intra_seg_dups_ge2w": tot_intra_seg_dups_ge2w,
        "chunk_dups_ge2w": tot_chunk_dups_ge2w,
        "num_recall_loc_v2_clv_pct": [
            round(tot_num_loc / max(1, tot_num_tot) * 100, 1),
            round(tot_num_hyp / max(1, tot_num_tot) * 100, 1),
            round(tot_num_clv / max(1, tot_num_tot) * 100, 1),
        ],
        "num_matched_loc_v2_clv_tot": [tot_num_loc, tot_num_hyp, tot_num_clv, tot_num_tot],
        "eng_matched_loc_v2_clv_tot": [tot_eng_loc, tot_eng_hyp, tot_eng_clv, tot_eng_tot],
        "tokens_prompt_audio_text_out_thk": [tot_ptok, tot_atok, tot_ttok, tot_otok, tot_thk],
        "krw_text": round(tot_t_krw, 1),
        "krw_cons": round(tot_c_krw, 1),
        "clv_full_krw": round(tot_clv_krw, 1),
        "cost_ratio_text_pct": cost_ratio_text,
        "cost_ratio_cons_pct": cost_ratio_cons,
        "thk_leaks": tot_thk_leaks,
        "med_lat_s": round(statistics.median(all_lats), 2) if all_lats else 0.0,
        "max_lat_s": round(max(all_lats), 2) if all_lats else 0.0,
        "total_wall_s": round(sum(file_walls.values()), 1),
    }

    report = {
        "summary": summary,
        "per_file": per_file_rows,
        "chunks": chunk_rows,
    }
    out_json = OUT_DIR / f"{tag}_report.json"
    out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    out_pf = OUT_DIR / f"{tag}_per_file.csv"
    with out_pf.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(per_file_rows[0].keys()))
        w.writeheader()
        w.writerows(per_file_rows)

    out_ch = OUT_DIR / f"{tag}_chunks.csv"
    with out_ch.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(chunk_rows[0].keys()))
        w.writeheader()
        w.writerows(chunk_rows)

    print("\n=== SUMMARY ===")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print("\n=== PER FILE ===")
    for r in per_file_rows:
        print(
            f"  {r['file_id']} | Clean: loc={r['local_clean_cer']:.2f}% b2={r['b2_clean_cer']} v2={r['v2_clean_cer']:.2f}% clv={r['clova_clean_cer']:.2f}% "
            f"| Cont: loc={r['local_cont_cer']:.2f}% b2={r['b2_cont_cer']} v2={r['v2_cont_cer']:.2f}% clv={r['clova_cont_cer']:.2f}% "
            f"| INS: b2={r['b2_ins']} v2={r['v2_ins']} fill={r['fillers_v2']} "
            f"| rej={r['primary_rej']} ret={r['retries']}(ok={r['retry_rec_halves']}/fail={r['retry_fail_halves']}) "
            f"| dup_in={r['intra_seg_dups_ge2w']} | num={r['num_v2']}/{r['num_tot']} (loc={r['num_loc']},clv={r['num_clv']}) "
            f"| krw_cons={r['krw_cons']} (b2={r['b2_krw_cons']}) wall={r['wall_s']}s"
        )
    print(f"\nSaved: {out_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
