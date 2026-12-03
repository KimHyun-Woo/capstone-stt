"""Blind 20 Lock & Test: Frozen `long90_v2` (Segment-Array JSON + Parallel 45s Half-Split Retry).

Evaluates the EXACT frozen `long90_v2` configuration validated on OOD_EDU_5 (5/5 gates passed)
on the unbiased Blind 20 dataset (`seed 20261202`: 10 Current Affairs/Sisa + 10 Knowledge/Edu,
557.3 min, 353 chunks, 2,693 segments) against:
  - 0-KRW Local Baseline (`Whisper large-v3-turbo`, `blind20_28s_fb2`: Clean 9.60% / Content 8.13%)
  - CLOVA Full Baseline (`11,195 KRW`: Clean 7.02% / Content 6.37%)

Pricing Basis (Explicit Current Standard as of 2026-12-03):
  - Model: `gemini-3.8-flash` (`location=global`, Vertex AI Standard Tier)
  - Input (Audio + Text unified): $0.75 / 1M tokens (1,001.175 KRW / 1M @ 1,334.90 KRW/USD)
  - Output (incl. thinking):      $3.75 / 1M tokens (5,005.875 KRW / 1M @ 1,334.90 KRW/USD)
  - Reference 2027-01-01 scheduled 2x list rate ($1.50 / $7.50) is also stored as a secondary field.

Safety & Governance:
  - Leaves all Git repositories 100% untouched.
  - Silences httpx/httpcore logs (zero credentials/project_id/URLs printed).
  - Isolated atomic cache in `experiments/cache/gemini_longchunk_v2_blind20/` (0 KRW duplicate spend).
  - Saves ONLY numeric aggregates, per-file metrics, and chunk telemetry (ZERO AI-Hub transcript text).
"""

from __future__ import annotations

import argparse
import csv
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

from stt_service.adapters.engines.vertex import AdcHeaders
from stt_service.comparison_cer import exact_edit_distance
from stt_service.domain.clova import CLOVA_UNIT_MS
from stt_service.main import silence_http_client_logs

from lib.cache import ExperimentCache
from lib.dataset import discover_catalog
from lib.hybrid_live import _ensure_16k_mono_wav
from lib.hybrid_sim import build_baseline_result
from lib.metrics import (
    _ENG_RE,
    _NUM_RE,
    edit_ops,
    normalize,
    normalize_content,
    token_multiset_recall,
)
from run_28s_live_llm_clova import resplit_v2_words_to_15s
from run_gemini_audio_pilot import CLOVA_FULL_DIR, load_vertex_config_and_pricing
from run_gemini_longchunk_pilot import _filler_count, group_segments_into_long_chunks
import run_gemini_longchunk_v2 as v2

BLIND20_META_CSV = EXP_ROOT / "outputs" / "blind20_clova_full" / "blind20_and_all26_per_file.csv"
BLIND20_CACHE_DIR = EXP_ROOT / "cache" / "gemini_longchunk_v2_blind20"
OUT_DIR = EXP_ROOT / "outputs" / "blind20_long90_v2"
LOCAL_POLICY = "blind20_28s_fb2"


def _calc_current_krw(prompt_tok: int, out_tok: int, thk_tok: int, pricing: dict[str, float]) -> float:
    """Official 2026-12-03 Standard Tier unified input ($0.75/1M) & output ($3.75/1M) pricing."""
    in_rate = pricing["vertex_in_per_1m_krw"] / 1_000_000.0
    out_rate = pricing["vertex_out_per_1m_krw"] / 1_000_000.0
    return prompt_tok * in_rate + (out_tok + thk_tok) * out_rate


def _pct_quantile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, int(len(sorted_vals) * q))
    return round(sorted_vals[idx], 2)


def _aggregate_group(
    group_name: str,
    rows: list[dict[str, Any]],
    chunk_rows: list[dict[str, Any]],
    pricing: dict[str, float],
) -> dict[str, Any]:
    fids = {r["file_id"] for r in rows}
    g_chunks = [c for c in chunk_rows if c["file_id"] in fids]

    ref_c = sum(r["ref_clean_chars"] for r in rows)
    ref_k = sum(r["ref_cont_chars"] for r in rows)
    ref_e = sum(r["ref_eval5_chars"] for r in rows)
    loc_c = sum(r["loc_clean_ed"] for r in rows)
    loc_k = sum(r["loc_cont_ed"] for r in rows)
    clv_c = sum(r["clv_clean_ed"] for r in rows)
    clv_k = sum(r["clv_cont_ed"] for r in rows)
    v2_c = sum(r["v2_clean_ed"] for r in rows)
    v2_k = sum(r["v2_cont_ed"] for r in rows)
    v2_e = sum(r["v2_eval5_ed"] for r in rows)

    ptok = sum(r["prompt_tokens"] for r in rows)
    atok = sum(r["audio_tokens"] for r in rows)
    ttok = sum(r["text_tokens"] for r in rows)
    otok = sum(r["output_tokens"] for r in rows)
    thk = sum(r["thoughts_tokens"] for r in rows)
    dur_min = round(sum(r["dur_min"] for r in rows), 2)
    clv_krw = round(sum(r["clv_krw"] for r in rows), 1)
    cur_krw = round(_calc_current_krw(ptok, otok, thk, pricing), 1)
    ref2027_krw = round(cur_krw * 2.0, 1)

    clean_rec = round((loc_c - v2_c) / max(1, loc_c - clv_c) * 100, 1)
    cont_rec = round((loc_k - v2_k) / max(1, loc_k - clv_k) * 100, 1)
    cost_ratio_cur = round(cur_krw / max(1.0, clv_krw) * 100, 1)
    cost_ratio_2027 = round(ref2027_krw / max(1.0, clv_krw) * 100, 1)

    lats = sorted(float(c["primary_lat_s"]) for c in g_chunks)
    walls = sorted(float(r["wall_s"]) for r in rows)
    ratios = [float(c["len_ratio"]) for c in g_chunks]

    num_t = sum(r["num_tot"] for r in rows)
    num_l = sum(r["num_loc"] for r in rows)
    num_v = sum(r["num_v2"] for r in rows)
    num_c = sum(r["num_clv"] for r in rows)
    eng_t = sum(r["eng_tot"] for r in rows)
    eng_l = sum(r["eng_loc"] for r in rows)
    eng_v = sum(r["eng_v2"] for r in rows)
    eng_c = sum(r["eng_clv"] for r in rows)

    return {
        "group": group_name,
        "files": len(rows),
        "dur_min": dur_min,
        "primary_chunks": sum(r["chunks"] for r in rows),
        "total_api_calls": sum(r["calls"] for r in rows),
        "primary_rejected": sum(r["primary_rej"] for r in rows),
        "half_split_retries": sum(r["retries"] for r in rows),
        "retry_recovered_halves": sum(r["retry_rec_halves"] for r in rows),
        "retry_failed_halves": sum(r["retry_fail_halves"] for r in rows),
        "http_errors": sum(r["http_errors"] for r in rows),
        "timestamp_segments_aligned": f"{sum(r['n_segs_aligned'] for r in rows)}/{sum(r['n_segs'] for r in rows)}",
        "empty_segments": sum(r["empty_segs"] for r in rows),
        "local_clean_cer": round(loc_c / ref_c * 100, 2),
        "v2_clean_cer": round(v2_c / ref_c * 100, 2),
        "clova_clean_cer": round(clv_c / ref_c * 100, 2),
        "clean_rec_pct": clean_rec,
        "clean_eff_current": round(clean_rec / cost_ratio_cur, 2) if cost_ratio_cur else 0.0,
        "clean_eff_2027_ref": round(clean_rec / cost_ratio_2027, 2) if cost_ratio_2027 else 0.0,
        "local_cont_cer": round(loc_k / ref_k * 100, 2),
        "v2_cont_cer": round(v2_k / ref_k * 100, 2),
        "clova_cont_cer": round(clv_k / ref_k * 100, 2),
        "cont_rec_pct": cont_rec,
        "cont_eff_current": round(cont_rec / cost_ratio_cur, 2) if cost_ratio_cur else 0.0,
        "cont_eff_2027_ref": round(cont_rec / cost_ratio_2027, 2) if cost_ratio_2027 else 0.0,
        "v2_eval5_cer": round(v2_e / ref_e * 100, 2),
        "v2_clean_sdi": [
            sum(r["v2_sub"] for r in rows),
            sum(r["v2_del"] for r in rows),
            sum(r["v2_ins"] for r in rows),
            sum(r["v2_ld"] for r in rows),
        ],
        "v2_cont_sdi": [
            sum(r["v2_csub"] for r in rows),
            sum(r["v2_cdel"] for r in rows),
            sum(r["v2_cins"] for r in rows),
        ],
        "beat_clova_clean_files": sum(1 for r in rows if r["v2_clean_ed"] < r["clv_clean_ed"]),
        "beat_clova_cont_files": sum(1 for r in rows if r["v2_cont_ed"] < r["clv_cont_ed"]),
        "reg_vs_local_clean_files": sum(1 for r in rows if r["v2_clean_ed"] > r["loc_clean_ed"]),
        "reg_vs_local_cont_files": sum(1 for r in rows if r["v2_cont_ed"] > r["loc_cont_ed"]),
        "fillers_loc_clv_v2": [
            sum(r["fillers_loc"] for r in rows),
            sum(r["fillers_clv"] for r in rows),
            sum(r["fillers_v2"] for r in rows),
        ],
        "uni_rep_loc_v2": [
            sum(r["uni_rep_loc"] for r in rows),
            sum(r["uni_rep_v2"] for r in rows),
        ],
        "intra_seg_dups_ge2w": sum(r["intra_seg_dups_ge2w"] for r in rows),
        "chunk_dups_ge2w": sum(r["chunk_dups_ge2w"] for r in rows),
        "num_recall_loc_v2_clv_pct": [
            round(num_l / max(1, num_t) * 100, 1),
            round(num_v / max(1, num_t) * 100, 1),
            round(num_c / max(1, num_t) * 100, 1),
        ],
        "num_matched_loc_v2_clv_tot": [num_l, num_v, num_c, num_t],
        "eng_recall_loc_v2_clv_pct": [
            round(eng_l / max(1, eng_t) * 100, 1),
            round(eng_v / max(1, eng_t) * 100, 1),
            round(eng_c / max(1, eng_t) * 100, 1),
        ],
        "eng_matched_loc_v2_clv_tot": [eng_l, eng_v, eng_c, eng_t],
        "tokens_prompt_audio_text_out_thk": [ptok, atok, ttok, otok, thk],
        "audio_tok_per_sec": round(atok / max(1.0, dur_min * 60.0), 2),
        "krw_current_2026": cur_krw,
        "krw_per_min_current_2026": round(cur_krw / max(0.01, dur_min), 2),
        "cost_ratio_current_2026_pct": cost_ratio_cur,
        "krw_2027_ref": ref2027_krw,
        "cost_ratio_2027_ref_pct": cost_ratio_2027,
        "clv_full_krw": clv_krw,
        "thk_leaks": sum(r["thk_leaks"] for r in rows),
        "len_ratio_min_max": [min(ratios) if ratios else 0.0, max(ratios) if ratios else 0.0],
        "lat_p50_p90_p95_max_s": [
            round(statistics.median(lats), 2) if lats else 0.0,
            _pct_quantile(lats, 0.90),
            _pct_quantile(lats, 0.95),
            round(max(lats), 2) if lats else 0.0,
        ],
        "chunks_lat_gt_20s": sum(1 for x in lats if x > 20.0),
        "chunks_lat_gt_40s": sum(1 for x in lats if x > 40.0),
        "file_wall_p50_max_s": [
            round(statistics.median(walls), 1) if walls else 0.0,
            round(max(walls), 1) if walls else 0.0,
        ],
        "total_wall_s": round(sum(walls), 1),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()

    silence_http_client_logs()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    BLIND20_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    # Isolate Blind 20 cache cleanly from OOD_EDU_5
    v2.CACHE_DIR = BLIND20_CACHE_DIR

    cfg, pricing = load_vertex_config_and_pricing()
    headers_factory = AdcHeaders()
    catalog = discover_catalog()
    cache = ExperimentCache()

    meta_rows = [
        r
        for r in csv.DictReader(BLIND20_META_CSV.open("r", encoding="utf-8-sig"))
        if r["dataset"] == "blind20"
    ]
    assert len(meta_rows) == 20, f"Expected 20 blind20 files, got {len(meta_rows)}"

    plans: list[dict[str, Any]] = []
    tot_chunks = 0
    tot_segs = 0
    for mr in meta_rows:
        fid = mr["file_id"]
        cat_label = mr["category"]
        sample = catalog[fid]
        dur_ms = sample.duration_ms()
        file_units = max(1, (dur_ms + CLOVA_UNIT_MS - 1) // CLOVA_UNIT_MS)
        utts = sample.load_utterances()
        ref_clean_text = " ".join(u.clean_form for u in utts)
        ref_eval5_norm = normalize(" ".join(u.raw_form for u in utts))
        clova_full_text = json.loads((CLOVA_FULL_DIR / f"{fid}.json").read_text(encoding="utf-8"))["text"]

        raw_v2 = cache.load_v2(LOCAL_POLICY, fid)
        assert raw_v2 is not None, f"Missing {LOCAL_POLICY} cache for {fid}"
        raw_15s = resplit_v2_words_to_15s(raw_v2, max_sec=15.0, mode="smart")
        baseline = build_baseline_result(fid, raw_15s, dur_ms)
        segs = baseline.segments
        long_chunks = group_segments_into_long_chunks(segs, target_sec=90.0, max_sec=105.0)
        tot_chunks += len(long_chunks)
        tot_segs += len(segs)

        plans.append(
            {
                "fid": fid,
                "category": cat_label,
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
        )

    print(
        f"[blind20_long90_v2] LOCK & TEST: 20 files, {tot_chunks} primary chunks, {tot_segs} segments "
        f"| workers={args.workers} | pricing=current_2026 ($0.75/$3.75 per 1M)",
        flush=True,
    )
    # Warm up ADC headers once
    _ = headers_factory(cfg.endpoint, cfg.project_id)

    per_file_rows: list[dict[str, Any]] = []
    chunk_rows: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="blind20-long90-v2-") as tmp_str:
        tmp_dir = Path(tmp_str)
        for idx, p in enumerate(plans, start=1):
            fid = p["fid"]
            chunks = p["long_chunks"]
            wav_16k = _ensure_16k_mono_wav(p["sample"].wav_path, tmp_dir)

            t0 = time.perf_counter()
            file_res: dict[int, dict[str, Any]] = {}
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                futs = {}
                for ci, ch in enumerate(chunks):
                    s_ms = 0 if ci == 0 else (chunks[ci - 1][-1].end_ms + ch[0].start_ms) // 2
                    e_ms = p["dur_ms"] if ci == len(chunks) - 1 else (ch[-1].end_ms + chunks[ci + 1][0].start_ms) // 2
                    cb = chunks[ci - 1][-1].local_text if ci > 0 else ""
                    ca = chunks[ci + 1][0].local_text if ci + 1 < len(chunks) else ""
                    fut = pool.submit(
                        v2._process_chunk_with_half_retry,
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
                    file_res[ci] = fut.result()
            wall_s = round(time.perf_counter() - t0, 1)

            # Remove temporary 16k wav for this file promptly to keep disk light
            try:
                if wav_16k.parent == tmp_dir and wav_16k.exists():
                    wav_16k.unlink()
            except Exception:
                pass

            all_final_segs: list[str] = []
            chunk_joined_texts: list[str] = []
            f_ptok = f_atok = f_ttok = f_otok = f_thk = 0
            f_calls = f_prej = f_ret = f_rrec = f_rfail = f_thkl = f_http_err = 0
            f_intra_dups = 0
            f_lats: list[float] = []

            for ci in range(len(chunks)):
                res = file_res[ci]
                all_final_segs.extend(res["final_texts"])
                ch_txt = " ".join(res["final_texts"])
                chunk_joined_texts.append(ch_txt)

                intra_dups = sum(
                    1
                    for si in range(1, len(res["final_texts"]))
                    if v2._boundary_overlap_words(res["final_texts"][si - 1], res["final_texts"][si]) >= 2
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
                    if r.get("finish_reason") == "HTTP_ERROR":
                        f_http_err += 1
                    f_lats.append(r["elapsed_ms"] / 1000.0)

                dn = normalize(" ".join(res["draft_texts"]))
                hn = normalize(ch_txt)
                chunk_rows.append(
                    {
                        "file_id": fid,
                        "category": p["category"],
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
                        "intra_seg_dups_ge2w": intra_dups,
                        "calls": len(recs),
                        "primary_audio_tokens": recs[0]["audio_tokens"],
                        "primary_text_tokens": recs[0]["text_tokens"],
                        "primary_out_tokens": recs[0]["output_tokens"],
                        "total_out_tokens": sum(r["output_tokens"] for r in recs),
                        "primary_lat_s": round(recs[0]["elapsed_ms"] / 1000.0, 2),
                        "thk_tokens": sum(r["thoughts_tokens"] for r in recs),
                    }
                )

            chunk_dups = sum(
                1
                for ci in range(1, len(chunk_joined_texts))
                if v2._boundary_overlap_words(chunk_joined_texts[ci - 1], chunk_joined_texts[ci]) >= 2
            )
            empty_segs = sum(1 for t in all_final_segs if not t.strip())
            hyp_text = " ".join(all_final_segs)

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
            num_v, _ = token_multiset_recall(p["ref_clean_text"], hyp_text, _NUM_RE)
            num_c, _ = token_multiset_recall(p["ref_clean_text"], p["clova_full_text"], _NUM_RE)
            eng_l, eng_t = token_multiset_recall(p["ref_clean_text"], p["loc_text"], _ENG_RE)
            eng_v, _ = token_multiset_recall(p["ref_clean_text"], hyp_text, _ENG_RE)
            eng_c, _ = token_multiset_recall(p["ref_clean_text"], p["clova_full_text"], _ENG_RE)

            cur_krw = round(_calc_current_krw(f_ptok, f_otok, f_thk, pricing), 1)
            row = {
                "file_id": fid,
                "category": p["category"],
                "dur_min": round(p["dur_ms"] / 60000.0, 2),
                "chunks": len(chunks),
                "n_segs": len(p["segs"]),
                "n_segs_aligned": len(all_final_segs),
                "empty_segs": empty_segs,
                "calls": f_calls,
                "primary_rej": f_prej,
                "retries": f_ret,
                "retry_rec_halves": f_rrec,
                "retry_fail_halves": f_rfail,
                "http_errors": f_http_err,
                "ref_clean_chars": len(rc),
                "ref_cont_chars": len(rk),
                "ref_eval5_chars": len(re_),
                "loc_clean_ed": loc_ced,
                "clv_clean_ed": clv_ced,
                "v2_clean_ed": hyp_ced,
                "loc_cont_ed": loc_ked,
                "clv_cont_ed": clv_ked,
                "v2_cont_ed": hyp_ked,
                "v2_eval5_ed": hyp_eed,
                "local_clean_cer": round(loc_ced / len(rc) * 100, 2),
                "v2_clean_cer": round(hyp_ced / len(rc) * 100, 2),
                "clova_clean_cer": round(clv_ced / len(rc) * 100, 2),
                "local_cont_cer": round(loc_ked / len(rk) * 100, 2),
                "v2_cont_cer": round(hyp_ked / len(rk) * 100, 2),
                "clova_cont_cer": round(clv_ked / len(rk) * 100, 2),
                "v2_sub": hs,
                "v2_del": hd,
                "v2_ins": hi,
                "v2_ld": hld,
                "v2_csub": hcs,
                "v2_cdel": hcd,
                "v2_cins": hci,
                "fillers_loc": _filler_count(p["loc_text"]),
                "fillers_v2": _filler_count(hyp_text),
                "fillers_clv": _filler_count(p["clova_full_text"]),
                "uni_rep_loc": v2._count_immediate_uni_repeats(p["loc_text"]),
                "uni_rep_v2": v2._count_immediate_uni_repeats(hyp_text),
                "intra_seg_dups_ge2w": f_intra_dups,
                "chunk_dups_ge2w": chunk_dups,
                "num_loc": num_l,
                "num_v2": num_v,
                "num_clv": num_c,
                "num_tot": num_t,
                "eng_loc": eng_l,
                "eng_v2": eng_v,
                "eng_clv": eng_c,
                "eng_tot": eng_t,
                "prompt_tokens": f_ptok,
                "audio_tokens": f_atok,
                "text_tokens": f_ttok,
                "output_tokens": f_otok,
                "thoughts_tokens": f_thk,
                "krw_current_2026": cur_krw,
                "krw_2027_ref": round(cur_krw * 2.0, 1),
                "clv_krw": round(p["clv_full_krw"], 1),
                "thk_leaks": f_thkl,
                "wall_s": wall_s,
                "max_lat_s": round(max(f_lats), 2) if f_lats else 0.0,
            }
            per_file_rows.append(row)
            print(
                f"  [{idx:02d}/20] {fid} ({p['category']}) | {len(chunks):2d}ch {wall_s:5.1f}s (max {row['max_lat_s']:5.1f}s) "
                f"| Clean {row['local_clean_cer']:5.2f}%->{row['v2_clean_cer']:5.2f}% (CLV {row['clova_clean_cer']:5.2f}%) "
                f"| Cont {row['local_cont_cer']:5.2f}%->{row['v2_cont_cer']:5.2f}% (CLV {row['clova_cont_cer']:5.2f}%) "
                f"| rej={f_prej} ret={f_ret}({f_rrec}/{f_rfail}) dup={f_intra_dups} "
                f"| eng={eng_v}/{eng_t}(loc {eng_l},clv {eng_c}) | krw={cur_krw:5.1f}/{row['clv_krw']:5.1f}",
                flush=True,
            )

    sisa_rows = [r for r in per_file_rows if r["category"] == "시사"]
    edu_rows = [r for r in per_file_rows if r["category"] == "지식교육"]

    groups = {
        "BLIND_20_ALL": _aggregate_group("BLIND_20_ALL", per_file_rows, chunk_rows, pricing),
        "BLIND_10_시사": _aggregate_group("BLIND_10_시사", sisa_rows, chunk_rows, pricing),
        "BLIND_10_지식교육": _aggregate_group("BLIND_10_지식교육", edu_rows, chunk_rows, pricing),
    }

    report = {
        "experiment": "blind20_long90_v2_lock_and_test",
        "date": "2026-12-03",
        "local_policy": LOCAL_POLICY,
        "pricing_basis": {
            "model": "gemini-3.8-flash",
            "location": "global",
            "tier": "standard",
            "effective_as_of": "2026-12-03",
            "input_usd_per_1m_unified_audio_text": 0.75,
            "output_usd_per_1m_incl_thinking": 3.75,
            "usd_krw_rate": 1334.90,
            "clova_unit_krw_per_15s": pricing["clova_unit_krw"],
            "note": "Primary cost uses official current 2026-12-03 Standard Tier rate ($0.75/$3.75 per 1M, valid through 2026-12-31). Scheduled 2027-01-01 2x list rate ($1.50/$7.50) logged as reference only.",
        },
        "groups": groups,
        "per_file": per_file_rows,
    }

    out_json = OUT_DIR / "blind20_long90_v2_report.json"
    out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    out_pf = OUT_DIR / "blind20_long90_v2_per_file.csv"
    with out_pf.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(per_file_rows[0].keys()))
        w.writeheader()
        w.writerows(per_file_rows)

    out_ch = OUT_DIR / "blind20_long90_v2_chunks.csv"
    with out_ch.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(chunk_rows[0].keys()))
        w.writeheader()
        w.writerows(chunk_rows)

    print("\n=== GROUP SUMMARIES (CURRENT 2026 PRICING) ===", flush=True)
    for gname, g in groups.items():
        print(json.dumps(g, ensure_ascii=False, indent=2), flush=True)
    print(f"\nSaved: {out_json}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
