"""재계산된 results.xlsx에서 발표에 쓰는 숫자를 꺼내 results/deck_numbers.json으로 저장한다.

발표 자료(make_deck.js)와 발표자 메모는 이 JSON의 display 문자열만 쓴다 → 숫자의 출처가 항상 results.xlsx의 한 셀.
number_check.md는 이 JSON의 시트·셀 주소로 대조표를 만든다.
"""
import argparse
import json
from pathlib import Path

from openpyxl import load_workbook

HERE = Path(__file__).resolve().parent
EVAL = HERE.parent


def find_row(ws, col, startswith, start=1):
    for r in range(start, ws.max_row + 1):
        v = ws.cell(r, col).value
        if isinstance(v, str) and v.startswith(startswith):
            return r
    raise KeyError(startswith)


def fmt(value, kind):
    if not isinstance(value, (int, float)):
        return str(value) if value not in (None, "") else "TBD"
    return {
        "pct": f"{value * 100:.1f}%",
        "pct2": f"{value * 100:.2f}%",
        "pctp": f"{value * 100:+.1f}%p",
        "pct0": f"{value * 100:.0f}%",
        "won": f"{value:,.0f}원",
        "won1": f"{value:,.1f}원",
        "x": f"{value:.2f}",
        "x1": f"{value:.1f}",
        "int": f"{value:,.0f}",
        "min": f"{value:.1f}분",
        "gb": f"{value:.1f}GB",
        "sec": f"{value:.1f}초",
        "num": f"{value:,}",
    }[kind]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--xlsx", type=Path, default=EVAL / "deliverables" / "results.xlsx")
    p.add_argument("--out", type=Path, default=EVAL / "results" / "deck_numbers.json")
    args = p.parse_args()
    wb = load_workbook(args.xlsx, data_only=True)
    sm, cost = wb["요약"], wb["비용 분석"]
    if sm["B4"].value is None:
        raise SystemExit("값이 비어 있습니다. 엑셀에서 results.xlsx를 열고 저장한 뒤 다시 실행하세요 (수식 값 계산).")
    out = {}

    def put(key, ws, row, col, kind, label):
        v = ws.cell(row, col).value
        out[key] = {"value": v, "display": fmt(v, kind), "ref": f"{ws.title}!{ws.cell(row, col).coordinate}", "label": label}

    summary_items = [
        ("n_samples", "샘플 수", "int"), ("audio_min", "총 오디오 길이", "min"),
        ("cer_before", "CER 교정 전", "pct"), ("cer_after", "CER 교정 후", "pct"), ("cer_delta", "CER 변화", "pctp"),
        ("cer_ns_before", "띄어쓰기 무시 CER 교정 전", "pct"), ("cer_ns_after", "띄어쓰기 무시 CER 교정 후", "pct"),
        ("wer", "WER 교정 전 / 후", "num"),
        ("improved", "교정 개선 샘플 비율", "pct0"), ("same", "교정 동일 샘플 비율", "pct0"), ("worse", "교정 악화 샘플 비율", "pct0"),
        ("lowconf_time", "저신뢰 비율 (길이", "pct"), ("lowconf_seg", "저신뢰 비율 (구간", "pct"),
        ("changed", "교정 변경 구간", "num"),
        ("rtf_stt", "RTF STT", "x"), ("rtf_llm", "RTF 교정", "x"), ("rtf_total", "RTF 총 (전체", "x"),
        ("stt_load", "STT 모델 로딩", "sec"), ("llm_load", "LLM 워밍업", "sec"),
        ("ram_stt", "피크 RAM — STT", "gb"), ("ram_llm", "피크 RAM — LLM", "gb"),
        ("vram_stt", "피크 VRAM", "gb"), ("gpu_llm", "GPU 메모리", "gb"),
        ("cost_cloud", "1시간당 비용 — 클라우드", "won"), ("cost_local", "1시간당 비용 — 우리 로컬", "won1"),
        ("cost_hybrid", "1시간당 비용 — 하이브리드", "won"),
        ("save_local", "절감률 — 로컬", "pct"), ("save_hybrid", "절감률 — 하이브리드", "pct"),
        ("term_before", "전문용어 정확도 교정 전", "pct"), ("term_after", "전문용어 정확도 교정 후", "pct"),
        ("term_count", "전문용어 포함 클립", "num"),
        ("baseline_cer", "데이터셋 공식 기준 CER", "pct2"), ("baseline_wer", "데이터셋 공식 기준 WER", "pct2"),
    ]
    for key, label, kind in summary_items:
        put(key, sm, find_row(sm, 1, label, 4), 2, kind, label)
    # 비교 조건(발화만 자른 구간) — 요약 C열
    for key in ("n_samples", "audio_min", "cer_before", "cer_after", "cer_ns_before", "cer_ns_after", "improved", "worse",
                "lowconf_time", "rtf_total", "term_before", "term_after"):
        label, kind = next((l, k) for kk, l, k in summary_items if kk == key)
        put(f"{key}_utt", sm, find_row(sm, 1, label, 4), 3, kind, f"{label} (발화만)")
    out["review_rule"] = {"value": sm.cell(find_row(sm, 1, "저신뢰 판정 규칙"), 2).value,
                          "display": str(sm.cell(find_row(sm, 1, "저신뢰 판정 규칙"), 2).value),
                          "ref": f"요약!B{find_row(sm, 1, '저신뢰 판정 규칙')}", "label": "저신뢰 판정 규칙"}

    # 비용 분석 시트
    head = find_row(cost, 1, "서비스")
    r = head + 1
    providers = []
    while cost.cell(r, 1).value and cost.cell(r, 2).value:
        k = f"prov{len(providers)}"
        put(k, cost, r, 6, "won", f"{cost.cell(r, 1).value} {cost.cell(r, 2).value} 1시간")
        put(k + "_month", cost, r, 9, "won", f"{cost.cell(r, 1).value} {cost.cell(r, 2).value} 월")
        put(k + "_price", cost, r, 3, "num", f"{cost.cell(r, 1).value} 단가 USD/분")
        out[k]["name"] = f"{cost.cell(r, 1).value} {cost.cell(r, 2).value}"
        out[k]["level"] = cost.cell(r, 10).value
        providers.append(k)
        r += 1
    out["providers"] = providers
    put("cloud_min", cost, find_row(cost, 1, "클라우드 전체 전송 (조사 업체 중 최저가)"), 2, "won", "클라우드 최저가 1시간")
    put("cloud_month", cost, find_row(cost, 1, "클라우드 전체 전송 (Google"), 3, "won", "Google 월 사용량 비용")
    put("cloud_min_month", cost, find_row(cost, 1, "클라우드 전체 전송 (조사 업체 중 최저가)"), 3, "won", "최저가 월 비용")
    put("local_month", cost, find_row(cost, 1, "우리 로컬"), 3, "won", "로컬 월 비용")
    put("hybrid_month", cost, find_row(cost, 1, "하이브리드 묶어서"), 3, "won", "하이브리드 월 비용")
    put("hybrid_seg_aws", cost, find_row(cost, 1, "하이브리드 구간별 (AWS"), 2, "won", "하이브리드 구간별 AWS 1시간")
    put("fx", cost, find_row(cost, 1, "원/달러"), 2, "int", "환율")
    put("kwh", cost, find_row(cost, 1, "실효 전기요금"), 2, "won1", "실효 전기요금(원/kWh)")
    put("watt", cost, find_row(cost, 1, "처리 중 평균 소비전력"), 2, "int", "소비전력 가정(W)")
    put("hours_month", cost, find_row(cost, 1, "월 사용량"), 2, "int", "월 사용 시간")
    put("per_rtf", cost, find_row(cost, 1, "RTF 1당 로컬 전기요금"), 2, "won1", "RTF 1당 로컬 전기요금")
    put("breakeven_min", cost, find_row(cost, 1, "손익분기 RTF — 조사 업체 최저가"), 2, "x1", "손익분기 RTF(최저가)")
    put("breakeven_google", cost, find_row(cost, 1, "손익분기 RTF — Google"), 2, "x1", "손익분기 RTF(Google)")
    for rtf in (0.5, 1):
        rr = next(r for r in range(1, cost.max_row + 1) if cost.cell(r, 1).value == rtf)
        put(f"local_at_rtf{str(rtf).replace('.', '_')}", cost, rr, 2, "won1", f"가정 RTF {rtf} 로컬 1시간")
    put("clova_free", cost, find_row(cost, 1, "기본 무료 제공"), 2, "int", "클로바노트 기본 무료(분)")
    put("clova_free_max", cost, find_row(cost, 1, "동의 시 무료 제공"), 2, "int", "클로바노트 동의 시 무료(분)")
    put("clova_need", cost, find_row(cost, 1, "시나리오 월 사용량"), 2, "int", "시나리오 월 사용(분)")
    put("clova_over", cost, find_row(cost, 1, "무료 초과분"), 2, "int", "클로바노트 무료 초과(분)")

    # 오류 사례 (결론형/분석형 슬라이드용 — 텍스트)
    cases = wb["오류 사례"]
    examples = {"개선": [], "악화": []}
    for r in range(3, cases.max_row + 1):
        kind, cid = cases.cell(r, 1).value, cases.cell(r, 2).value
        if kind in examples and cases.cell(r, 6).value:
            # 발표용 예시는 짧게 (데이터 이용정책: 슬라이드당 1~2문장). 바뀐 구간 하나 + 정답 앞부분만
            cut = lambda t, n=60: (t or "") if len(t or "") <= n else (t[:n] + "…")
            first_change = (cases.cell(r, 9).value or "").split("\n")[0]
            before, _, after = first_change.partition(" → ")
            examples[kind].append({"id": cid, "edits": cases.cell(r, 3).value, "ref": cut(cases.cell(r, 6).value),
                                   "stt": cut(before or cases.cell(r, 7).value), "corrected": cut(after or cases.cell(r, 8).value),
                                   "sheet_ref": f"오류 사례!A{r}"})
    out["examples"] = examples
    has = lambda k: isinstance(out[k]["value"], (int, float))
    out["has_data"] = has("cer_before")
    out["branch"] = ("TBD" if not out["has_data"] else
                     "conclusion" if out["cer_after"]["value"] < out["cer_before"]["value"]
                     and out["improved"]["value"] > out["worse"]["value"] else "analysis")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"저장: {args.out} (측정 데이터 {'있음' if out['has_data'] else '없음'}, 분기 {out['branch']})")


if __name__ == "__main__":
    main()
