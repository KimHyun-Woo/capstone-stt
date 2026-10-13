"""측정 결과(results/raw_*.jsonl)를 숫자만 집계해 출력한다. 전사 원문은 출력하지 않는다 (Claude에게 붙여 넣어도 되는 내용).

    python summarize_raw.py                      # raw_wide.jsonl, raw_utterance.jsonl
    python summarize_raw.py ..\\results\\raw_pilot_wide.jsonl
"""
import json
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = HERE.parent / "results"


def pct(a, b):
    return f"{a / b * 100:.2f}%" if b else "—"


def summarize(path):
    rows = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    if not rows:
        print(f"[{path.name}] 비어 있음")
        return
    S = lambda f: sum(f(r) for r in rows)
    audio = S(lambda r: r["audio_sec"])
    print(f"\n===== {path.name} — 샘플 {len(rows)}개, 오디오 {audio / 60:.1f}분")
    # 정확도
    for name, key in (("CER", "char"), ("CER 띄어쓰기 무시", "nospace"), ("WER", "word")):
        ref = S(lambda r: r["before"][f"{key}_ref"])
        b, a = S(lambda r: r["before"][f"{key}_edits"]), S(lambda r: r["after"][f"{key}_edits"])
        print(f"{name}: {pct(b, ref)} → {pct(a, ref)}  (편집 {b} → {a}, 정답 {ref})")
    v = defaultdict(int)
    for r in rows:
        v[r["verdict"]] += 1
    print(f"교정 판정: 개선 {v['improved']} / 동일 {v['same']} / 악화 {v['worse']}")
    tt = S(lambda r: r.get("term_total", 0))
    if tt:
        tb, ta = S(lambda r: r["before"].get("term_hits", 0)), S(lambda r: r["after"].get("term_hits", 0))
        print(f"전문용어 정확도: {pct(tb, tt)} → {pct(ta, tt)}  (적중 {tb} → {ta} / 용어 {tt}개, 용어 있는 샘플 {sum(1 for r in rows if r.get('term_total'))}개)")
    # 저신뢰·교정
    seg, rev = S(lambda r: r["segments_nonempty"]), S(lambda r: r["review_segments"])
    print(f"저신뢰 구간: {rev}/{seg} ({pct(rev, seg)}), 길이 기준 {pct(S(lambda r: r['review_sec']), audio)}"
          f" | 교정으로 바뀐 구간 {S(lambda r: r['llm_changed'])}, 교정 실패 {S(lambda r: r['llm_failed'])}")
    # 속도
    stt, llm = S(lambda r: r["stt_sec"]), S(lambda r: r["llm_sec"])
    rtfs = sorted(r["rtf_total"] for r in rows)
    print(f"시간: STT {stt / 60:.1f}분, 교정 {llm / 60:.1f}분, 합계 {(stt + llm) / 60:.1f}분")
    print(f"RTF(전체 기준): STT {stt / audio:.3f}, 교정 {llm / audio:.3f}, 합계 {(stt + llm) / audio:.3f}"
          f" | 샘플 RTF 중앙값 {st.median(rtfs):.3f}, 최소 {rtfs[0]:.3f}, 최대 {rtfs[-1]:.3f}")
    print(f"→ 오디오 1시간 처리 예상: {(stt + llm) / audio:.2f}시간")
    # 리소스
    mx = lambda k: max((r.get("peak", {}).get(k) or 0) for r in rows)
    print(f"피크 RAM: STT {mx('stt_rss_mb') / 1024:.2f}GB, LLM(올라마) {mx('llm_rss_mb') / 1024:.2f}GB"
          f" | VRAM: STT {mx('stt_vram_mb') / 1024:.2f}GB, GPU 사용(LLM 단계) {mx('llm_gpu_used_mb') / 1024:.2f}GB")
    # 조건별
    for field, label in (("environment", "잡음 조건"), ("domain", "도메인")):
        groups = defaultdict(list)
        for r in rows:
            groups[r.get(field) or "?"].append(r)
        parts = []
        for k, g in sorted(groups.items()):
            ref = sum(r["before"]["char_ref"] for r in g)
            parts.append(f"{k}: {len(g)}개 {pct(sum(r['before']['char_edits'] for r in g), ref)}→{pct(sum(r['after']['char_edits'] for r in g), ref)}")
        print(f"{label}별 CER: " + " | ".join(parts))


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    paths = [Path(p) for p in sys.argv[1:]] or [RESULTS / "raw_wide.jsonl", RESULTS / "raw_utterance.jsonl"]
    env = RESULTS / "env.json"
    if env.exists():
        e = json.loads(env.read_text(encoding="utf-8"))
        print("환경:", {k: e.get(k) for k in ("cpu", "cpu_cores_logical", "ram_gb", "gpu", "stt_device", "stt_dtype",
                                              "stt_threads", "stt_model_load_seconds", "llm_warmup_seconds", "review_rule")})
    for p in paths:
        if p.exists():
            summarize(p)
        else:
            print(f"[{p}] 없음")


if __name__ == "__main__":
    main()
