"""Zero-KRW Offline Forensic Audit of Cached `long90_b2` Outputs on OOD_EDU_5.

Analyzes ONLY already-cached responses in `experiments/cache/gemini_longchunk/` (0 API calls, 0 KRW).
Answers 5 concrete diagnostic questions before designing `long90_v2`:
  1. INS 606 -> 1,198 & Content INS 960 breakdown:
     - 3-way provenance (inherited from Whisper vs confirmed by CLOVA vs Gemini-only)
     - Structural cause (SPOKEN_FILLERS vs prompt-listed non-eval fillers vs extended fillers
       vs boundary/context duplication vs intra-chunk stutter/repeat vs raw_form match vs pure non-filler)
  2. F221576 Content regression (14.74% -> 15.05%, INS 394) & per-chunk LOCO counterfactuals
     across all 59 chunks (is hurt concentrated or diffuse? do high-ratio chunks help or hurt?)
  3. Numeric recall drop (61.2% -> 59.3%, N=214) & English recall audit:
     - Comma/separator split vs Arabic<->Hangul conversion vs genuine omission/substitution
  4. Truncation geometry on F221584 chunk #2 (0.474x) AND hidden partial-segment omission scan
     across all 58 accepted chunks (quartile & sub-segment recall)
  5. Zero-cost post-processing / guard ablations & segment-JSON token overhead estimate

STRICT GOVERNANCE:
  - Leaves all Git repositories untouched.
  - Zero external API calls; does not load vertex.json or credentials.
  - Saves and prints ONLY numeric aggregates and abstract category counts (ZERO AI-Hub text).
"""

from __future__ import annotations

import csv
import difflib
import json
import re
import statistics
import sys
from collections import Counter
from pathlib import Path
from typing import Any

EXP_ROOT = Path(__file__).resolve().parent
WEB_ROOT = Path(__file__).resolve().parents[1] / "verify-web-v2-2023f7e" / "web-service"
WEB_SRC = WEB_ROOT / "src"
for p in (EXP_ROOT, WEB_SRC):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from stt_service.comparison_cer import exact_edit_distance

from lib.cache import ExperimentCache
from lib.dataset import discover_catalog
from lib.hybrid_sim import build_baseline_result
from lib.metrics import (
    SPOKEN_FILLERS,
    _ENG_RE,
    _NUM_RE,
    _TOKEN_TRIM_RE,
    edit_ops,
    evaluate_transcript,
    normalize,
    normalize_content,
    strip_fillers,
    token_multiset_recall,
)
from run_28s_live_llm_clova import resplit_v2_words_to_15s
from run_gemini_audio_pilot import CLOVA_FULL_DIR, OOD_EDU5_IDS
from run_gemini_longchunk_pilot import (
    CACHE_DIR,
    _filler_count,
    _guard_chunk,
    group_segments_into_long_chunks,
)

OUT_DIR = EXP_ROOT / "outputs" / "gemini_longchunk_forensics"

# Predefined closed linguistic lists (NOT derived from AI-Hub transcripts)
PROMPT_EXTRA_FILLERS: frozenset[str] = frozenset({"그", "저", "그러니까"})
EXTENDED_DISCOURSE_FILLERS: frozenset[str] = frozenset(
    {
        "그",
        "저",
        "그러니까",
        "그니까",
        "인제",
        "그냥",
        "근데",
        "그런데",
        "그래서",
        "아니",
        "일단",
        "사실",
        "진짜",
        "되게",
        "아주",
        "그죠",
        "그렇죠",
        "맞아요",
        "있잖아요",
        "뭐랄까",
        "어쨌든",
        "아무튼",
        "그래요",
        "글쎄",
        "글쎄요",
        "뭔가",
        "그래가지고",
        "뭐냐면",
        "그거",
        "이거",
        "어휴",
        "아이고",
        "에이",
        "우와",
        "와",
        "어머",
        "참",
        "글세",
        "음음음",
        "어어어",
        "아아아",
    }
)

# Korean numeral stems/words for detecting Arabic <-> Hangul numeral conversion
HANGUL_NUMERAL_RE = re.compile(
    r"(영|공|일|이|삼|사|오|육|륙|칠|팔|구|십|백|천|만|억|조|"
    r"하나|둘|셋|넷|다섯|여섯|일곱|여덟|아홉|열|스물|스무|서른|마흔|쉰|예순|일흔|여든|아흔|"
    r"한|두|세|네|첫|둘째|셋째|넷째)"
)
COMMA_NUM_RE = re.compile(r"\d+(?:,\d{3})+")


def _clean_word_tokens(text: str) -> list[str]:
    out: list[str] = []
    for raw in text.split():
        core = _TOKEN_TRIM_RE.sub("", raw).lower()
        if core:
            out.append(core)
    return out


def _word_edit_insertions(ref_tokens: list[str], hyp_tokens: list[str]) -> list[tuple[int, int, str]]:
    """Return list of (hyp_idx, span_len, token) for tokens inserted in hyp vs ref."""
    sm = difflib.SequenceMatcher(None, ref_tokens, hyp_tokens, autojunk=False)
    ins_items: list[tuple[int, int, str]] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "insert":
            span = j2 - j1
            for j in range(j1, j2):
                ins_items.append((j, span, hyp_tokens[j]))
        elif tag == "replace":
            rlen = i2 - i1
            hlen = j2 - j1
            if hlen > rlen:
                extra = hlen - rlen
                # Attribute the excess length at the tail of the replace span
                for j in range(j1 + rlen, j2):
                    ins_items.append((j, extra, hyp_tokens[j]))
    return ins_items


def _boundary_overlap_chars(prev_text: str, next_text: str, max_window_chars: int = 80) -> int:
    """Measure longest exact normalized overlap between suffix of prev_text and prefix of next_text."""
    p = normalize(prev_text)[-max_window_chars:]
    n = normalize(next_text)[:max_window_chars]
    if not p or not n:
        return 0
    best = 0
    limit = min(len(p), len(n))
    for k in range(3, limit + 1):
        if p[-k:] == n[:k]:
            best = k
    return best


def _boundary_overlap_words(prev_text: str, next_text: str, max_words: int = 12) -> int:
    pw = _clean_word_tokens(prev_text)[-max_words:]
    nw = _clean_word_tokens(next_text)[:max_words]
    if not pw or not nw:
        return 0
    best = 0
    for k in range(1, min(len(pw), len(nw)) + 1):
        if pw[-k:] == nw[:k]:
            best = k
    return best


def _count_immediate_repeats(tokens: list[str]) -> tuple[int, int]:
    """Return (unigram_repeats, bigram_repeats) of immediately consecutive duplicates."""
    uni = 0
    bi = 0
    for i in range(1, len(tokens)):
        if tokens[i] == tokens[i - 1]:
            uni += 1
    for i in range(2, len(tokens) - 1):
        if tokens[i] == tokens[i - 2] and tokens[i + 1] == tokens[i - 1]:
            bi += 1
    return uni, bi


def _subspan_coverage(sub_norm: str, container_norm: str) -> float:
    """Fraction of characters of sub_norm matched in order inside container_norm."""
    if not sub_norm:
        return 1.0
    if not container_norm:
        return 0.0
    sm = difflib.SequenceMatcher(None, sub_norm, container_norm, autojunk=False)
    matched = sum(b.size for b in sm.get_matching_blocks())
    return matched / len(sub_norm)


def _quartile_coverage(draft_text: str, hyp_text: str) -> list[float]:
    dn = normalize(draft_text)
    hn = normalize(hyp_text)
    if len(dn) < 4:
        return [1.0, 1.0, 1.0, 1.0]
    q = len(dn) // 4
    parts = [dn[0:q], dn[q : 2 * q], dn[2 * q : 3 * q], dn[3 * q :]]
    # Monotonic alignment using global SequenceMatcher blocks on full strings
    sm = difflib.SequenceMatcher(None, dn, hn, autojunk=False)
    matched_flags = [0] * len(dn)
    for blk in sm.get_matching_blocks():
        for idx in range(blk.a, blk.a + blk.size):
            matched_flags[idx] = 1
    bounds = [(0, q), (q, 2 * q), (2 * q, 3 * q), (3 * q, len(dn))]
    out = []
    for a, b in bounds:
        out.append(round(sum(matched_flags[a:b]) / max(1, b - a), 3))
    return out


def _strip_newly_added_fillers(draft_text: str, hyp_text: str, filler_set: frozenset[str]) -> str:
    """Deterministic post-process: remove fillers in hyp exceeding the multiset count in draft.

    Uses SequenceMatcher on word tokens so ONLY newly inserted filler tokens (not matching draft)
    are dropped, preserving any fillers already present in Whisper draft.
    """
    d_toks = draft_text.split()
    h_toks = hyp_text.split()
    d_cores = [_TOKEN_TRIM_RE.sub("", t).lower() for t in d_toks]
    h_cores = [_TOKEN_TRIM_RE.sub("", t).lower() for t in h_toks]
    sm = difflib.SequenceMatcher(None, d_cores, h_cores, autojunk=False)
    out: list[str] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            out.extend(h_toks[j1:j2])
        elif tag == "insert":
            for j in range(j1, j2):
                if h_cores[j] in filler_set:
                    continue
                out.append(h_toks[j])
        elif tag == "replace":
            d_fill_counts = Counter(c for c in d_cores[i1:i2] if c in filler_set)
            used = Counter()
            for j in range(j1, j2):
                c = h_cores[j]
                if c in filler_set:
                    if used[c] < d_fill_counts[c]:
                        used[c] += 1
                        out.append(h_toks[j])
                    # else drop newly introduced filler
                else:
                    out.append(h_toks[j])
    return " ".join(out)


def _strip_boundary_duplication(chunks_text: list[str]) -> list[str]:
    """Remove exact word-level duplicate prefix in chunk i that repeats suffix of chunk i-1."""
    if not chunks_text:
        return []
    out = [chunks_text[0]]
    for i in range(1, len(chunks_text)):
        k = _boundary_overlap_words(out[-1], chunks_text[i], max_words=10)
        if k >= 2:
            toks = chunks_text[i].split()
            out.append(" ".join(toks[k:]))
        else:
            out.append(chunks_text[i])
    return out


def _audit_numbers(ref_text: str, loc_text: str, hyp_text: str, clv_text: str) -> dict[str, Any]:
    """Compare numeric recall across ref/local/hyp/clova without recording any actual text/digits."""
    ref_nums = _NUM_RE.findall(ref_text)
    loc_nums = _NUM_RE.findall(loc_text)
    hyp_nums = _NUM_RE.findall(hyp_text)
    clv_nums = _NUM_RE.findall(clv_text)

    # Also test comma-normalized numbers (removing commas inside digits like 1,000 -> 1000)
    def _no_comma(t: str) -> str:
        return re.sub(r"(?<=\d),(?=\d{3}\b)", "", t)

    ref_nc = _no_comma(ref_text)
    loc_nc = _no_comma(loc_text)
    hyp_nc = _no_comma(hyp_text)
    clv_nc = _no_comma(clv_text)

    loc_m, tot = token_multiset_recall(ref_text, loc_text, _NUM_RE)
    hyp_m, _ = token_multiset_recall(ref_text, hyp_text, _NUM_RE)
    clv_m, _ = token_multiset_recall(ref_text, clv_text, _NUM_RE)

    loc_m_nc, tot_nc = token_multiset_recall(ref_nc, loc_nc, _NUM_RE)
    hyp_m_nc, _ = token_multiset_recall(ref_nc, hyp_nc, _NUM_RE)
    clv_m_nc, _ = token_multiset_recall(ref_nc, clv_nc, _NUM_RE)

    # Compare multiset differences between local and hyp relative to ref
    ref_c = Counter(ref_nums)
    loc_c = Counter(loc_nums)
    hyp_c = Counter(hyp_nums)

    lost_vs_local = 0
    gained_vs_local = 0
    lost_in_comma_form = 0
    lost_single_digit = 0
    lost_multi_digit = 0
    gained_single_digit = 0
    gained_multi_digit = 0

    hyp_comma_flat = Counter(_NUM_RE.findall(hyp_nc))
    for num_str, rcnt in ref_c.items():
        lm = min(rcnt, loc_c[num_str])
        hm = min(rcnt, hyp_c[num_str])
        if hm < lm:
            diff = lm - hm
            lost_vs_local += diff
            if len(num_str) == 1:
                lost_single_digit += diff
            else:
                lost_multi_digit += diff
            # Did comma insertion/removal split or merge it?
            if min(rcnt, hyp_comma_flat[num_str]) > hm:
                lost_in_comma_form += min(diff, min(rcnt, hyp_comma_flat[num_str]) - hm)
        elif hm > lm:
            diff = hm - lm
            gained_vs_local += diff
            if len(num_str) == 1:
                gained_single_digit += diff
            else:
                gained_multi_digit += diff

    # Align local vs hyp word sequences to find Arabic numbers in local replaced by Hangul numerals in hyp
    loc_toks = _clean_word_tokens(loc_text)
    hyp_toks = _clean_word_tokens(hyp_text)
    sm = difflib.SequenceMatcher(None, loc_toks, hyp_toks, autojunk=False)
    loc_num_to_hangul = 0
    loc_num_to_other_digit = 0
    loc_num_deleted = 0
    loc_num_to_nonnum_word = 0
    hangul_to_hyp_num = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        l_span = loc_toks[i1:i2]
        h_span = hyp_toks[j1:j2]
        l_has_num = [t for t in l_span if _NUM_RE.search(t)]
        h_has_num = [t for t in h_span if _NUM_RE.search(t)]
        if l_has_num:
            h_joined = " ".join(h_span)
            if not h_span:
                loc_num_deleted += len(l_has_num)
            elif h_has_num:
                # Digit changed to another digit (or formatting)
                loc_num_to_other_digit += len(l_has_num)
            elif HANGUL_NUMERAL_RE.search(h_joined):
                loc_num_to_hangul += len(l_has_num)
            else:
                loc_num_to_nonnum_word += len(l_has_num)
        elif h_has_num and HANGUL_NUMERAL_RE.search(" ".join(l_span)):
            hangul_to_hyp_num += len(h_has_num)

    return {
        "ref_num_total": tot,
        "loc_num_matched": loc_m,
        "hyp_num_matched": hyp_m,
        "clv_num_matched": clv_m,
        "loc_num_recall_pct": round(loc_m / tot * 100, 1) if tot else 0.0,
        "hyp_num_recall_pct": round(hyp_m / tot * 100, 1) if tot else 0.0,
        "clv_num_recall_pct": round(clv_m / tot * 100, 1) if tot else 0.0,
        "no_comma_ref_total": tot_nc,
        "no_comma_loc_recall_pct": round(loc_m_nc / tot_nc * 100, 1) if tot_nc else 0.0,
        "no_comma_hyp_recall_pct": round(hyp_m_nc / tot_nc * 100, 1) if tot_nc else 0.0,
        "no_comma_clv_recall_pct": round(clv_m_nc / tot_nc * 100, 1) if tot_nc else 0.0,
        "comma_formatted_counts_ref_loc_hyp_clv": [
            len(COMMA_NUM_RE.findall(ref_text)),
            len(COMMA_NUM_RE.findall(loc_text)),
            len(COMMA_NUM_RE.findall(hyp_text)),
            len(COMMA_NUM_RE.findall(clv_text)),
        ],
        "ref_vs_local_lost_by_hyp": lost_vs_local,
        "ref_vs_local_gained_by_hyp": gained_vs_local,
        "lost_due_to_comma_split": lost_in_comma_form,
        "lost_single_digit": lost_single_digit,
        "lost_multi_digit": lost_multi_digit,
        "gained_single_digit": gained_single_digit,
        "gained_multi_digit": gained_multi_digit,
        "loc_digit_spans_to_hangul_numeral": loc_num_to_hangul,
        "loc_digit_spans_to_other_digit": loc_num_to_other_digit,
        "loc_digit_spans_deleted": loc_num_deleted,
        "loc_digit_spans_to_nonnum_word": loc_num_to_nonnum_word,
        "loc_hangul_spans_to_hyp_digit": hangul_to_hyp_num,
    }


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    catalog = discover_catalog()
    cache = ExperimentCache()

    file_data: dict[str, dict[str, Any]] = {}
    missing_cache = []

    for fid in OOD_EDU5_IDS:
        sample = catalog[fid]
        dur_ms = sample.duration_ms()
        utts = sample.load_utterances()
        ref_clean_text = " ".join(u.clean_form for u in utts)
        ref_raw_text = " ".join(u.raw_form for u in utts)
        clova_full_text = json.loads((CLOVA_FULL_DIR / f"{fid}.json").read_text(encoding="utf-8"))["text"]

        raw_v2 = cache.load_v2("preserve_all_28s_fb", fid)
        raw_15s = resplit_v2_words_to_15s(raw_v2, max_sec=15.0, mode="smart")
        baseline = build_baseline_result(fid, raw_15s, dur_ms)
        segs = baseline.segments
        long_chunks = group_segments_into_long_chunks(segs, target_sec=90.0, max_sec=105.0)
        chunk_drafts = [" ".join(s.local_text for s in ch) for ch in long_chunks]

        recs: list[dict[str, Any]] = []
        guarded_texts: list[str] = []
        raw_hyp_texts: list[str] = []
        guard_flags: list[tuple[bool, str]] = []

        for ci in range(len(long_chunks)):
            cpath = CACHE_DIR / f"{fid}_long90_b2_c{ci:02d}.json"
            if not cpath.exists():
                missing_cache.append(str(cpath))
                continue
            r = json.loads(cpath.read_text(encoding="utf-8"))
            recs.append(r)
            ok, reason = _guard_chunk(chunk_drafts[ci], r["transcript"])
            guard_flags.append((ok, reason))
            raw_hyp_texts.append(r["transcript"] or "")
            guarded_texts.append(r["transcript"] if ok else chunk_drafts[ci])

        file_data[fid] = {
            "dur_ms": dur_ms,
            "ref_clean": ref_clean_text,
            "ref_raw": ref_raw_text,
            "clova_full": clova_full_text,
            "segs": segs,
            "long_chunks": long_chunks,
            "chunk_drafts": chunk_drafts,
            "loc_text": " ".join(chunk_drafts),
            "recs": recs,
            "guard_flags": guard_flags,
            "raw_hyp_chunks": raw_hyp_texts,
            "guarded_chunks": guarded_texts,
            "hyp_text": " ".join(guarded_texts),
        }

    if missing_cache:
        raise RuntimeError(f"Missing cached chunks: {missing_cache}")

    # =========================================================================
    # 0. Sanity reproduction check against ood5_long90_report.json
    # =========================================================================
    tot_ref_c = tot_ref_k = 0
    tot_loc_ced = tot_hyp_ced = tot_clv_ced = 0
    tot_loc_ked = tot_hyp_ked = tot_clv_ked = 0
    tot_loc_sdi = [0, 0, 0]
    tot_hyp_sdi = [0, 0, 0]
    tot_clv_sdi = [0, 0, 0]
    tot_loc_csdi = [0, 0, 0]
    tot_hyp_csdi = [0, 0, 0]
    tot_clv_csdi = [0, 0, 0]

    per_file_sdi: list[dict[str, Any]] = []
    for fid in OOD_EDU5_IDS:
        d = file_data[fid]
        rc, rk = normalize(d["ref_clean"]), normalize_content(d["ref_clean"])
        lc, lk = normalize(d["loc_text"]), normalize_content(d["loc_text"])
        hc, hk = normalize(d["hyp_text"]), normalize_content(d["hyp_text"])
        cc, ck = normalize(d["clova_full"]), normalize_content(d["clova_full"])

        tot_ref_c += len(rc)
        tot_ref_k += len(rk)
        tot_loc_ced += exact_edit_distance(lc, rc)
        tot_hyp_ced += exact_edit_distance(hc, rc)
        tot_clv_ced += exact_edit_distance(cc, rc)
        tot_loc_ked += exact_edit_distance(lk, rk)
        tot_hyp_ked += exact_edit_distance(hk, rk)
        tot_clv_ked += exact_edit_distance(ck, rk)

        ls, ld, li, lld, _ = edit_ops(lc, rc)
        hs, hd, hi, hld, _ = edit_ops(hc, rc)
        cs, cd, ci_, cld, _ = edit_ops(cc, rc)
        lcs, lcd, lci, lcld, _ = edit_ops(lk, rk)
        hcs, hcd, hci, hcld, _ = edit_ops(hk, rk)
        ccs, ccd, cci, ccld, _ = edit_ops(ck, rk)

        for acc, vals in (
            (tot_loc_sdi, (ls, ld, li)),
            (tot_hyp_sdi, (hs, hd, hi)),
            (tot_clv_sdi, (cs, cd, ci_)),
            (tot_loc_csdi, (lcs, lcd, lci)),
            (tot_hyp_csdi, (hcs, hcd, hci)),
            (tot_clv_csdi, (ccs, ccd, cci)),
        ):
            acc[0] += vals[0]
            acc[1] += vals[1]
            acc[2] += vals[2]

        # English & filler counts
        l_eng_m, eng_t = token_multiset_recall(d["ref_clean"], d["loc_text"], _ENG_RE)
        h_eng_m, _ = token_multiset_recall(d["ref_clean"], d["hyp_text"], _ENG_RE)
        c_eng_m, _ = token_multiset_recall(d["ref_clean"], d["clova_full"], _ENG_RE)

        per_file_sdi.append(
            {
                "file_id": fid,
                "ref_clean_chars": len(rc),
                "ref_cont_chars": len(rk),
                "loc_clean_cer": round(exact_edit_distance(lc, rc) / len(rc) * 100, 2),
                "hyp_clean_cer": round(exact_edit_distance(hc, rc) / len(rc) * 100, 2),
                "clv_clean_cer": round(exact_edit_distance(cc, rc) / len(rc) * 100, 2),
                "loc_cont_cer": round(exact_edit_distance(lk, rk) / len(rk) * 100, 2),
                "hyp_cont_cer": round(exact_edit_distance(hk, rk) / len(rk) * 100, 2),
                "clv_cont_cer": round(exact_edit_distance(ck, rk) / len(rk) * 100, 2),
                "loc_clean_sdi": [ls, ld, li],
                "hyp_clean_sdi": [hs, hd, hi],
                "clv_clean_sdi": [cs, cd, ci_],
                "loc_cont_sdi": [lcs, lcd, lci],
                "hyp_cont_sdi": [hcs, hcd, hci],
                "clv_cont_sdi": [ccs, ccd, cci],
                "fillers_ref_clean": _filler_count(d["ref_clean"]),
                "fillers_ref_raw": _filler_count(d["ref_raw"]),
                "fillers_loc": _filler_count(d["loc_text"]),
                "fillers_hyp": _filler_count(d["hyp_text"]),
                "fillers_clv": _filler_count(d["clova_full"]),
                "eng_total": eng_t,
                "eng_loc_m": l_eng_m,
                "eng_hyp_m": h_eng_m,
                "eng_clv_m": c_eng_m,
            }
        )

    sanity = {
        "local_clean_cer": round(tot_loc_ced / tot_ref_c * 100, 2),
        "hyp_clean_cer": round(tot_hyp_ced / tot_ref_c * 100, 2),
        "clova_clean_cer": round(tot_clv_ced / tot_ref_c * 100, 2),
        "local_cont_cer": round(tot_loc_ked / tot_ref_k * 100, 2),
        "hyp_cont_cer": round(tot_hyp_ked / tot_ref_k * 100, 2),
        "clova_cont_cer": round(tot_clv_ked / tot_ref_k * 100, 2),
        "loc_clean_sdi": tot_loc_sdi,
        "hyp_clean_sdi": tot_hyp_sdi,
        "clv_clean_sdi": tot_clv_sdi,
        "loc_cont_sdi": tot_loc_csdi,
        "hyp_cont_sdi": tot_hyp_csdi,
        "clv_cont_sdi": tot_clv_csdi,
        "cont_delta_sdi_hyp_minus_loc": [
            tot_hyp_csdi[0] - tot_loc_csdi[0],
            tot_hyp_csdi[1] - tot_loc_csdi[1],
            tot_hyp_csdi[2] - tot_loc_csdi[2],
        ],
    }

    # =========================================================================
    # 1. Word-level Insertion Forensics (3-way provenance & structural taxonomy)
    # =========================================================================
    ins_per_file: list[dict[str, Any]] = []
    agg_ins = Counter()

    for fid in OOD_EDU5_IDS:
        d = file_data[fid]
        ref_w = _clean_word_tokens(d["ref_clean"])
        raw_w = _clean_word_tokens(d["ref_raw"])
        loc_w = _clean_word_tokens(d["loc_text"])
        hyp_w = _clean_word_tokens(d["hyp_text"])
        clv_w = _clean_word_tokens(d["clova_full"])

        # Track chunk boundary token indices in hyp_w
        boundary_word_idxs: set[int] = set()
        cursor = 0
        boundary_char_overlaps = 0
        boundary_word_overlaps = 0
        boundary_pairs_ge2w = 0
        ctx_before_leaks = 0
        ctx_after_leaks = 0

        for ci, ch_txt in enumerate(d["guarded_chunks"]):
            cw = _clean_word_tokens(ch_txt)
            if ci > 0:
                prev_txt = d["guarded_chunks"][ci - 1]
                ov_w = _boundary_overlap_words(prev_txt, ch_txt, max_words=10)
                ov_c = _boundary_overlap_chars(prev_txt, ch_txt)
                boundary_word_overlaps += ov_w
                boundary_char_overlaps += ov_c
                if ov_w >= 2:
                    boundary_pairs_ge2w += 1
                    for k in range(ov_w):
                        boundary_word_idxs.add(cursor + k)
                # Check against ctx_before (last segment of prev chunk)
                cb = d["long_chunks"][ci - 1][-1].local_text
                if _boundary_overlap_words(cb, ch_txt, max_words=10) >= 2:
                    ctx_before_leaks += 1
            if ci + 1 < len(d["guarded_chunks"]):
                ca = d["long_chunks"][ci + 1][0].local_text
                if _boundary_overlap_words(ch_txt, ca, max_words=10) >= 2:
                    ctx_after_leaks += 1
            cursor += len(cw)

        # Build aligned token membership maps:
        # Which hyp_w indices are also present in local, clova, or ref_raw?
        def _matched_hyp_indices(other_tokens: list[str]) -> set[int]:
            sm = difflib.SequenceMatcher(None, other_tokens, hyp_w, autojunk=False)
            idxs: set[int] = set()
            for blk in sm.get_matching_blocks():
                for j in range(blk.b, blk.b + blk.size):
                    idxs.add(j)
            return idxs

        in_loc = _matched_hyp_indices(loc_w)
        in_clv = _matched_hyp_indices(clv_w)
        in_raw = _matched_hyp_indices(raw_w)

        ins_items = _word_edit_insertions(ref_w, hyp_w)
        c = Counter()
        c["total_ins_words"] = len(ins_items)
        c["total_ins_chars"] = sum(len(normalize(tok)) for _, _, tok in ins_items)
        c["boundary_word_overlaps"] = boundary_word_overlaps
        c["boundary_char_overlaps"] = boundary_char_overlaps
        c["boundary_pairs_ge2w"] = boundary_pairs_ge2w
        c["ctx_before_leaks_ge2w"] = ctx_before_leaks
        c["ctx_after_leaks_ge2w"] = ctx_after_leaks

        loc_uni_rep, loc_bi_rep = _count_immediate_repeats(loc_w)
        hyp_uni_rep, hyp_bi_rep = _count_immediate_repeats(hyp_w)
        clv_uni_rep, clv_bi_rep = _count_immediate_repeats(clv_w)
        ref_uni_rep, ref_bi_rep = _count_immediate_repeats(ref_w)
        c["immediate_uni_rep_ref"] = ref_uni_rep
        c["immediate_uni_rep_loc"] = loc_uni_rep
        c["immediate_uni_rep_hyp"] = hyp_uni_rep
        c["immediate_uni_rep_clv"] = clv_uni_rep
        c["immediate_bi_rep_loc"] = loc_bi_rep
        c["immediate_bi_rep_hyp"] = hyp_bi_rep

        for j, span_len, tok in ins_items:
            ch_len = len(normalize(tok))
            from_loc = j in in_loc
            from_clv = j in in_clv
            from_raw = j in in_raw

            # Provenance
            if from_loc:
                prov = "inherited_from_local"
            elif from_clv:
                prov = "new_confirmed_by_clova"
            else:
                prov = "new_gemini_only"
            c[f"prov_words_{prov}"] += 1
            c[f"prov_chars_{prov}"] += ch_len
            if from_raw:
                c["in_ref_raw_words"] += 1
                c["in_ref_raw_chars"] += ch_len

            # Structural category (mutually exclusive priority)
            is_repeat = (j > 0 and hyp_w[j] == hyp_w[j - 1]) or (
                j + 1 < len(hyp_w) and hyp_w[j] == hyp_w[j + 1]
            )
            if tok in SPOKEN_FILLERS:
                cat = "spoken_filler_eval"
            elif tok in PROMPT_EXTRA_FILLERS:
                cat = "prompt_filler_not_in_eval"
            elif tok in EXTENDED_DISCOURSE_FILLERS:
                cat = "extended_discourse_marker"
            elif j in boundary_word_idxs:
                cat = "chunk_boundary_dup"
            elif is_repeat:
                cat = "immediate_stutter_repeat"
            elif len(normalize(tok)) == 1:
                cat = "other_1char_token"
            else:
                cat = "other_multichar_content"

            c[f"cat_words_{cat}"] += 1
            c[f"cat_chars_{cat}"] += ch_len
            if not from_loc:
                c[f"new_cat_words_{cat}"] += 1
                c[f"new_cat_chars_{cat}"] += ch_len
                if not from_clv:
                    c[f"gemonly_cat_words_{cat}"] += 1
                    c[f"gemonly_cat_chars_{cat}"] += ch_len

        row = {"file_id": fid, **dict(c)}
        ins_per_file.append(row)
        agg_ins.update(c)

    # =========================================================================
    # 2. Per-Chunk LOCO Counterfactuals + Hidden Partial-Omission Scan (59 chunks)
    # =========================================================================
    chunk_rows: list[dict[str, Any]] = []
    f221584_c2_diag: dict[str, Any] = {}

    for fid in OOD_EDU5_IDS:
        d = file_data[fid]
        rc, rk = normalize(d["ref_clean"]), normalize_content(d["ref_clean"])
        base_loc_ced = exact_edit_distance(normalize(d["loc_text"]), rc)
        base_loc_ked = exact_edit_distance(normalize_content(d["loc_text"]), rk)
        base_hyp_ced = exact_edit_distance(normalize(d["hyp_text"]), rc)
        base_hyp_ked = exact_edit_distance(normalize_content(d["hyp_text"]), rk)

        n_ch = len(d["long_chunks"])
        for ci in range(n_ch):
            draft = d["chunk_drafts"][ci]
            raw_hyp = d["raw_hyp_chunks"][ci]
            used_hyp = d["guarded_chunks"][ci]
            rec = d["recs"][ci]
            ok, reason = d["guard_flags"][ci]
            segs_in_ch = d["long_chunks"][ci]

            # Forward LOCO: local + only this chunk replaced with raw_hyp
            fwd_chunks = list(d["chunk_drafts"])
            fwd_chunks[ci] = raw_hyp
            fwd_text = " ".join(fwd_chunks)
            fwd_ced = exact_edit_distance(normalize(fwd_text), rc)
            fwd_ked = exact_edit_distance(normalize_content(fwd_text), rk)

            # Reverse LOCO: full guarded hyp with only this chunk reverted to local draft
            rev_chunks = list(d["guarded_chunks"])
            rev_chunks[ci] = draft
            rev_text = " ".join(rev_chunks)
            rev_ced = exact_edit_distance(normalize(rev_text), rc)
            rev_ked = exact_edit_distance(normalize_content(rev_text), rk)

            # Edit distance between draft and raw_hyp (edit rate)
            dn = normalize(draft)
            hn = normalize(raw_hyp)
            dh_ed = exact_edit_distance(hn, dn)
            edit_rate = round(dh_ed / max(1, len(dn)), 3)

            # Quartile coverage & sub-segment coverage (hidden partial omission scan)
            q_cov = _quartile_coverage(draft, raw_hyp)
            seg_covs = [
                round(_subspan_coverage(normalize(s.local_text), hn), 3)
                for s in segs_in_ch
                if len(normalize(s.local_text)) >= 15
            ]
            min_seg_cov = min(seg_covs) if seg_covs else 1.0
            low_cov_segs = sum(1 for v in seg_covs if v < 0.40)

            d_fill = _filler_count(draft)
            h_fill = _filler_count(raw_hyp)
            d_uni_r, _ = _count_immediate_repeats(_clean_word_tokens(draft))
            h_uni_r, _ = _count_immediate_repeats(_clean_word_tokens(raw_hyp))

            ov_prev_w = _boundary_overlap_words(d["guarded_chunks"][ci - 1], raw_hyp) if ci > 0 else 0
            ov_prev_c = _boundary_overlap_chars(d["guarded_chunks"][ci - 1], raw_hyp) if ci > 0 else 0

            # Segment-level JSON overhead estimate for this chunk
            # Flat: {"transcript":"..."} (~20 chars)
            # Seg JSON: {"segments":[{"id":0,"text":"..."},...]} (~24 chars per segment + 16 chars wrapper)
            n_segs = len(segs_in_ch)
            est_json_extra_chars = 16 + n_segs * 24
            est_json_extra_tokens = round(est_json_extra_chars / 3.2, 1)

            row = {
                "file_id": fid,
                "chunk": ci,
                "dur_s": round(rec["duration_ms"] / 1000.0, 1),
                "n_segs": n_segs,
                "accepted": ok,
                "reason": reason,
                "draft_chars": len(dn),
                "out_chars": len(hn),
                "len_ratio": round(len(hn) / max(1, len(dn)), 3),
                "edit_rate_vs_draft": edit_rate,
                # Positive gain means chunk IMPROVED (reduced edits); negative means HURT (increased edits)
                "fwd_clean_gain_ed": base_loc_ced - fwd_ced,
                "fwd_cont_gain_ed": base_loc_ked - fwd_ked,
                "rev_clean_gain_ed": rev_ced - base_hyp_ced,
                "rev_cont_gain_ed": rev_ked - base_hyp_ked,
                "filler_draft": d_fill,
                "filler_hyp": h_fill,
                "filler_delta": h_fill - d_fill,
                "uni_rep_delta": h_uni_r - d_uni_r,
                "ov_prev_words": ov_prev_w,
                "ov_prev_chars": ov_prev_c,
                "q1_cov": q_cov[0],
                "q2_cov": q_cov[1],
                "q3_cov": q_cov[2],
                "q4_cov": q_cov[3],
                "min_seg_cov": min_seg_cov,
                "low_cov_segs_lt40": low_cov_segs,
                "audio_tokens": rec["audio_tokens"],
                "text_tokens": rec["text_tokens"],
                "output_tokens": rec["output_tokens"],
                "est_seg_json_extra_out_tokens": est_json_extra_tokens,
            }
            chunk_rows.append(row)

            if fid == "F221584" and ci == 2:
                f221584_c2_diag = {
                    "draft_chars": len(dn),
                    "out_chars": len(hn),
                    "len_ratio": row["len_ratio"],
                    "finish_reason": rec["finish_reason"],
                    "output_tokens": rec["output_tokens"],
                    "quartile_coverage": q_cov,
                    "per_segment_coverage": seg_covs,
                    "n_segs": n_segs,
                    "fwd_clean_gain_ed_if_accepted": row["fwd_clean_gain_ed"],
                    "fwd_cont_gain_ed_if_accepted": row["fwd_cont_gain_ed"],
                }

    # Summarize chunk-level LOCO & hidden omission scan
    accepted_chunks = [r for r in chunk_rows if r["accepted"]]
    hurt_cont_chunks = [r for r in accepted_chunks if r["fwd_cont_gain_ed"] < 0]
    help_cont_chunks = [r for r in accepted_chunks if r["fwd_cont_gain_ed"] > 0]
    hidden_omission_chunks = [
        {
            "file_id": r["file_id"],
            "chunk": r["chunk"],
            "len_ratio": r["len_ratio"],
            "q_cov": [r["q1_cov"], r["q2_cov"], r["q3_cov"], r["q4_cov"]],
            "min_seg_cov": r["min_seg_cov"],
            "low_cov_segs_lt40": r["low_cov_segs_lt40"],
            "fwd_cont_gain_ed": r["fwd_cont_gain_ed"],
        }
        for r in accepted_chunks
        if r["min_seg_cov"] < 0.55 or min(r["q1_cov"], r["q2_cov"], r["q3_cov"], r["q4_cov"]) < 0.55
    ]

    # High len_ratio (>1.10) vs normal chunks comparison
    high_ratio_chunks = [r for r in accepted_chunks if r["len_ratio"] >= 1.10]
    high_ratio_summary = [
        {
            "file_id": r["file_id"],
            "chunk": r["chunk"],
            "len_ratio": r["len_ratio"],
            "fwd_clean_gain_ed": r["fwd_clean_gain_ed"],
            "fwd_cont_gain_ed": r["fwd_cont_gain_ed"],
            "filler_delta": r["filler_delta"],
        }
        for r in high_ratio_chunks
    ]

    # Per-file LOCO breakdown (especially F221576)
    loco_by_file: dict[str, Any] = {}
    for fid in OOD_EDU5_IDS:
        f_rows = [r for r in chunk_rows if r["file_id"] == fid]
        loco_by_file[fid] = {
            "n_chunks": len(f_rows),
            "n_help_cont": sum(1 for r in f_rows if r["accepted"] and r["fwd_cont_gain_ed"] > 0),
            "n_tie_cont": sum(1 for r in f_rows if r["accepted"] and r["fwd_cont_gain_ed"] == 0),
            "n_hurt_cont": sum(1 for r in f_rows if r["accepted"] and r["fwd_cont_gain_ed"] < 0),
            "sum_fwd_clean_gain_ed": sum(r["fwd_clean_gain_ed"] for r in f_rows if r["accepted"]),
            "sum_fwd_cont_gain_ed": sum(r["fwd_cont_gain_ed"] for r in f_rows if r["accepted"]),
            "worst_chunks_cont": sorted(
                [
                    {
                        "chunk": r["chunk"],
                        "len_ratio": r["len_ratio"],
                        "edit_rate": r["edit_rate_vs_draft"],
                        "fwd_clean_gain_ed": r["fwd_clean_gain_ed"],
                        "fwd_cont_gain_ed": r["fwd_cont_gain_ed"],
                        "filler_delta": r["filler_delta"],
                        "uni_rep_delta": r["uni_rep_delta"],
                        "ov_prev_words": r["ov_prev_words"],
                    }
                    for r in f_rows
                    if r["accepted"]
                ],
                key=lambda x: x["fwd_cont_gain_ed"],
            )[:4],
        }

    # =========================================================================
    # 3. Numeric & English Recall Forensic Audit
    # =========================================================================
    num_per_file: list[dict[str, Any]] = []
    for fid in OOD_EDU5_IDS:
        d = file_data[fid]
        na = _audit_numbers(d["ref_clean"], d["loc_text"], d["hyp_text"], d["clova_full"])
        num_per_file.append({"file_id": fid, **na})

    all_ref = " ".join(file_data[fid]["ref_clean"] for fid in OOD_EDU5_IDS)
    all_loc = " ".join(file_data[fid]["loc_text"] for fid in OOD_EDU5_IDS)
    all_hyp = " ".join(file_data[fid]["hyp_text"] for fid in OOD_EDU5_IDS)
    all_clv = " ".join(file_data[fid]["clova_full"] for fid in OOD_EDU5_IDS)
    num_agg = _audit_numbers(all_ref, all_loc, all_hyp, all_clv)

    # Sum exact per-file multiset counts (matching ood5_long90_report.json aggregation)
    num_agg["per_file_sum_ref_total"] = sum(r["ref_num_total"] for r in num_per_file)
    num_agg["per_file_sum_loc_m"] = sum(r["loc_num_matched"] for r in num_per_file)
    num_agg["per_file_sum_hyp_m"] = sum(r["hyp_num_matched"] for r in num_per_file)
    num_agg["per_file_sum_clv_m"] = sum(r["clv_num_matched"] for r in num_per_file)
    num_agg["per_file_sum_lost_vs_loc"] = sum(r["ref_vs_local_lost_by_hyp"] for r in num_per_file)
    num_agg["per_file_sum_gained_vs_loc"] = sum(r["ref_vs_local_gained_by_hyp"] for r in num_per_file)
    num_agg["per_file_sum_lost_comma"] = sum(r["lost_due_to_comma_split"] for r in num_per_file)
    num_agg["per_file_sum_loc_to_hangul"] = sum(r["loc_digit_spans_to_hangul_numeral"] for r in num_per_file)
    num_agg["per_file_sum_loc_to_other_digit"] = sum(r["loc_digit_spans_to_other_digit"] for r in num_per_file)
    num_agg["per_file_sum_loc_deleted"] = sum(r["loc_digit_spans_deleted"] for r in num_per_file)
    num_agg["per_file_sum_loc_to_nonnum"] = sum(r["loc_digit_spans_to_nonnum_word"] for r in num_per_file)
    num_agg["per_file_sum_hangul_to_digit"] = sum(r["loc_hangul_spans_to_hyp_digit"] for r in num_per_file)

    eng_agg = {
        "ref_eng_total": sum(r["eng_total"] for r in per_file_sdi),
        "loc_eng_matched": sum(r["eng_loc_m"] for r in per_file_sdi),
        "hyp_eng_matched": sum(r["eng_hyp_m"] for r in per_file_sdi),
        "clv_eng_matched": sum(r["eng_clv_m"] for r in per_file_sdi),
    }
    if eng_agg["ref_eng_total"] > 0:
        eng_agg["loc_eng_recall_pct"] = round(eng_agg["loc_eng_matched"] / eng_agg["ref_eng_total"] * 100, 1)
        eng_agg["hyp_eng_recall_pct"] = round(eng_agg["hyp_eng_matched"] / eng_agg["ref_eng_total"] * 100, 1)
        eng_agg["clv_eng_recall_pct"] = round(eng_agg["clv_eng_matched"] / eng_agg["ref_eng_total"] * 100, 1)

    # =========================================================================
    # 4. Zero-Cost Post-Processing & Upper-Guard Counterfactual Ablations
    # =========================================================================
    def _eval_postproc(name: str, transform_fn) -> dict[str, Any]:
        c_ed = k_ed = 0
        s = de = ins = cs = cd = ci_ = 0
        f_conts: dict[str, float] = {}
        f_cleans: dict[str, float] = {}
        fill_cnt = 0
        rej_cnt = 0
        for fid in OOD_EDU5_IDS:
            d = file_data[fid]
            chunks_out, extra_rej = transform_fn(d)
            rej_cnt += extra_rej
            txt = " ".join(chunks_out)
            rc, rk = normalize(d["ref_clean"]), normalize_content(d["ref_clean"])
            hc, hk = normalize(txt), normalize_content(txt)
            ce = exact_edit_distance(hc, rc)
            ke = exact_edit_distance(hk, rk)
            c_ed += ce
            k_ed += ke
            f_cleans[fid] = round(ce / len(rc) * 100, 2)
            f_conts[fid] = round(ke / len(rk) * 100, 2)
            es, ed_, ei, _, _ = edit_ops(hc, rc)
            ecs, ecd, eci, _, _ = edit_ops(hk, rk)
            s += es; de += ed_; ins += ei
            cs += ecs; cd += ecd; ci_ += eci
            fill_cnt += _filler_count(txt)
        clean_cer = round(c_ed / tot_ref_c * 100, 2)
        cont_cer = round(k_ed / tot_ref_k * 100, 2)
        clean_rec = round((tot_loc_ced - c_ed) / max(1, tot_loc_ced - tot_clv_ced) * 100, 1)
        cont_rec = round((tot_loc_ked - k_ed) / max(1, tot_loc_ked - tot_clv_ked) * 100, 1)
        return {
            "variant": name,
            "clean_cer": clean_cer,
            "cont_cer": cont_cer,
            "clean_rec_pct": clean_rec,
            "cont_rec_pct": cont_rec,
            "clean_sdi": [s, de, ins],
            "cont_sdi": [cs, cd, ci_],
            "fillers_hyp": fill_cnt,
            "rejected_chunks": rej_cnt,
            "F221576_clean_cer": f_cleans["F221576"],
            "F221576_cont_cer": f_conts["F221576"],
            "F221724_cont_cer": f_conts["F221724"],
        }

    ablations = [
        _eval_postproc("baseline_long90_b2_guarded", lambda d: (d["guarded_chunks"], sum(1 for ok, _ in d["guard_flags"] if not ok))),
        _eval_postproc(
            "diff_strip_SPOKEN_FILLERS",
            lambda d: (
                [_strip_newly_added_fillers(dr, hy, SPOKEN_FILLERS) for dr, hy in zip(d["chunk_drafts"], d["guarded_chunks"])],
                sum(1 for ok, _ in d["guard_flags"] if not ok),
            ),
        ),
        _eval_postproc(
            "diff_strip_SPOKEN_plus_PROMPT_FILLERS",
            lambda d: (
                [
                    _strip_newly_added_fillers(dr, hy, SPOKEN_FILLERS | PROMPT_EXTRA_FILLERS)
                    for dr, hy in zip(d["chunk_drafts"], d["guarded_chunks"])
                ],
                sum(1 for ok, _ in d["guard_flags"] if not ok),
            ),
        ),
        _eval_postproc(
            "diff_strip_EXTENDED_FILLERS",
            lambda d: (
                [
                    _strip_newly_added_fillers(dr, hy, SPOKEN_FILLERS | EXTENDED_DISCOURSE_FILLERS)
                    for dr, hy in zip(d["chunk_drafts"], d["guarded_chunks"])
                ],
                sum(1 for ok, _ in d["guard_flags"] if not ok),
            ),
        ),
        _eval_postproc(
            "boundary_dedup_ge2w",
            lambda d: (_strip_boundary_duplication(d["guarded_chunks"]), sum(1 for ok, _ in d["guard_flags"] if not ok)),
        ),
        _eval_postproc(
            "diff_strip_SPOKEN_plus_PROMPT_and_boundary_dedup",
            lambda d: (
                _strip_boundary_duplication(
                    [
                        _strip_newly_added_fillers(dr, hy, SPOKEN_FILLERS | PROMPT_EXTRA_FILLERS)
                        for dr, hy in zip(d["chunk_drafts"], d["guarded_chunks"])
                    ]
                ),
                sum(1 for ok, _ in d["guard_flags"] if not ok),
            ),
        ),
    ]

    for max_r in (1.10, 1.12, 1.15):
        def _mk_cap(cap: float):
            def _fn(d):
                out = []
                rej = 0
                for dr, hy, (ok, _) in zip(d["chunk_drafts"], d["guarded_chunks"], d["guard_flags"]):
                    ratio = len(normalize(hy)) / max(1, len(normalize(dr)))
                    if (not ok) or ratio > cap:
                        out.append(dr)
                        rej += 1
                    else:
                        out.append(hy)
                return out, rej
            return _fn
        ablations.append(_eval_postproc(f"upper_len_ratio_cap_{max_r:.2f}", _mk_cap(max_r)))

    # =========================================================================
    # 5. Segment-JSON Transition Overhead Estimate
    # =========================================================================
    segs_per_chunk = [r["n_segs"] for r in chunk_rows]
    tot_out_toks = sum(r["output_tokens"] for r in chunk_rows)
    tot_est_extra_out_toks = round(sum(r["est_seg_json_extra_out_tokens"] for r in chunk_rows), 1)
    seg_json_est = {
        "total_chunks": len(chunk_rows),
        "total_15s_segments": sum(segs_per_chunk),
        "segs_per_chunk_min_med_max": [min(segs_per_chunk), statistics.median(segs_per_chunk), max(segs_per_chunk)],
        "current_total_output_tokens": tot_out_toks,
        "est_extra_output_tokens_for_seg_json": tot_est_extra_out_toks,
        "est_output_token_increase_pct": round(tot_est_extra_out_toks / max(1, tot_out_toks) * 100, 1),
    }

    report = {
        "sanity_check": sanity,
        "per_file_sdi": per_file_sdi,
        "insertion_forensics_agg": dict(agg_ins),
        "insertion_forensics_per_file": ins_per_file,
        "f221584_chunk2_truncation": f221584_c2_diag,
        "hidden_partial_omissions_in_accepted": hidden_omission_chunks,
        "high_len_ratio_chunks_ge110": high_ratio_summary,
        "loco_summary": {
            "total_accepted_chunks": len(accepted_chunks),
            "help_cont_chunks": len(help_cont_chunks),
            "hurt_cont_chunks": len(hurt_cont_chunks),
            "tie_cont_chunks": len(accepted_chunks) - len(help_cont_chunks) - len(hurt_cont_chunks),
            "by_file": loco_by_file,
        },
        "numeric_forensics_agg": num_agg,
        "numeric_forensics_per_file": num_per_file,
        "english_forensics_agg": eng_agg,
        "zero_cost_postproc_ablations": ablations,
        "segment_json_overhead_est": seg_json_est,
    }

    out_json = OUT_DIR / "long90_forensics_report.json"
    out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    out_csv = OUT_DIR / "long90_chunk_loco.csv"
    with out_csv.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(chunk_rows[0].keys()))
        w.writeheader()
        w.writerows(chunk_rows)

    # Print strictly numeric summary
    print("=== 0. SANITY CHECK ===")
    print(json.dumps(sanity, ensure_ascii=False, indent=2))
    print("\n=== 1. INSERTION FORENSICS (AGG) ===")
    for k in sorted(agg_ins.keys()):
        print(f"  {k}: {agg_ins[k]}")
    print("\n=== 2. F221584 CHUNK #2 & HIDDEN PARTIAL OMISSIONS ===")
    print(json.dumps(f221584_c2_diag, ensure_ascii=False))
    print(f"  hidden_omission_chunks_count: {len(hidden_omission_chunks)}")
    for h in hidden_omission_chunks:
        print(f"    {h}")
    print("\n=== 3. HIGH LEN_RATIO (>=1.10) CHUNKS ===")
    for h in high_ratio_summary:
        print(f"    {h}")
    print("\n=== 4. LOCO BY FILE ===")
    print(json.dumps(loco_by_file, ensure_ascii=False, indent=2))
    print("\n=== 5. NUMERIC & ENGLISH FORENSICS ===")
    print(json.dumps(num_agg, ensure_ascii=False, indent=2))
    print(json.dumps(eng_agg, ensure_ascii=False, indent=2))
    print("\n=== 6. ZERO-COST POST-PROCESSING ABLATIONS ===")
    for a in ablations:
        print(
            f"  {a['variant']:48s} | Clean {a['clean_cer']:5.2f}% ({a['clean_rec_pct']:5.1f}%) "
            f"| Cont {a['cont_cer']:5.2f}% ({a['cont_rec_pct']:5.1f}%) "
            f"| INS={a['clean_sdi'][2]:4d} cINS={a['cont_sdi'][2]:4d} fill={a['fillers_hyp']:4d} "
            f"| F576_c={a['F221576_cont_cer']:5.2f}% F724_c={a['F221724_cont_cer']:5.2f}% rej={a['rejected_chunks']}"
        )
    print("\n=== 7. SEGMENT JSON OVERHEAD EST ===")
    print(json.dumps(seg_json_est, ensure_ascii=False, indent=2))
    print(f"\nSaved: {out_json} and {out_csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
