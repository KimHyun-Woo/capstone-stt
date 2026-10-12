"""최종 검증: PPT와 발표자 메모의 숫자를 results.xlsx와 대조해 deliverables/number_check.md를 만든다.

1) deck_numbers.json(results.xlsx 셀 값)의 각 항목이 슬라이드·메모 어디에 쓰였는지 + 셀 주소
2) 셀 값을 다시 읽어 display 문자열과 일치하는지 재확인
3) 슬라이드·메모에서 결과 시트에 없는 숫자를 모두 뽑아 분류 (일정·모델명 등은 측정값이 아님을 명시)
"""
import json
import re
from pathlib import Path

from openpyxl import load_workbook
from pptx import Presentation

HERE = Path(__file__).resolve().parent
EVAL = HERE.parent
sys_path = str(HERE)
import sys  # noqa: E402
sys.path.insert(0, sys_path)
from export_numbers import fmt  # noqa: E402

# 결과 시트 값이 아닌 숫자 — 이유를 붙여 허용 (측정값·단가가 아님)
NON_MEASURE = [
    (r"c0001", "평가 샘플 ID (CER 분석 시트의 사례)"),
    (r"×\s*100", "CER을 퍼센트로 환산하는 상수"),
    (r"발표 시간: \d+초", "대본의 목표 시간 배분 (presentation_plan.json, 실측 아님)"),
    (r"2026-10-10", "단가 조사 시점 (비용 시나리오)"),
    (r"Test01", "사용자가 직접 녹음한 시연 파일 이름 (demo/DEMO.md)"),
    (r"Gemma 4 E4B|E4B|gemma4", "모델 이름"), (r"large-v3", "모델 이름"), (r"gpt-4o", "모델 이름"),
    (r"V2", "API 버전 이름"), (r"10/1[46]", "팀 일정 (README 일정표)"), (r"\b5조\b", "팀 이름"),
    (r"1시간", "비용 기준 단위 정의"), (r"RTF(가)? 1(보다|일 때| =|\b)", "RTF 정의 (실시간 기준선)"), (r"실시간\(RTF 1\)", "RTF 정의"),
    (r"앞뒤 한", "설명"), (r"세 (가지|파트|브랜치|조건)", "설명"), (r"(두|한) (가지|구간|번)", "설명"), (r"\b1차\b", "설명"),
    (r"최소 15초", "AWS 과금 규칙 (비용 분석 시트 E열 입력값)"), (r"float16", "기술 용어"), (r"\d+~\d+분", "발표 조건"),
    (r"--nll-threshold", "옵션 이름"), (r"월 ?\d+ ?시간 녹음", "시나리오 설명 (월 사용량 셀)"),
    (r"01_repo_status", "파일 이름"), (r"5조(?:입니다|의)", "팀 이름"), (r"\(1회\)", "설명 (모델 로딩은 1회)"),
    (r"1보다", "RTF 정의 (실시간 기준선)"), (r"슬라이드 \d", "슬라이드 번호 언급"), (r"2차 출처", "출처 등급 표기"),
    (r"RTX 4060 Ti|8GB", "측정 장비 사양 (환경·가정·출처!B8 확인)"),
    (r"float32", "측정 정밀도 설정 (환경·가정·출처!B12 확인)"),
    (r"(?:요약|비용 분석|환경·가정·출처|CER 분석)![A-Z]+\d+", "숫자의 출처 셀 주소"),
]


def slide_texts(path):
    prs = Presentation(path)
    out = []
    for i, slide in enumerate(prs.slides, 1):
        parts = []
        for shape in slide.shapes:
            if shape.is_placeholder and "SLIDE_NUMBER" in str(shape.placeholder_format.type):
                continue
            if shape.has_text_frame and shape.text_frame.text.strip().isdigit() and shape.text_frame.text.strip() == str(i):
                continue  # 슬라이드 번호 필드
            if shape.has_text_frame:
                parts.append(shape.text_frame.text)
            if shape.has_table:
                parts += [c.text for row in shape.table.rows for c in row.cells]
        notes = slide.notes_slide.notes_text_frame.text if slide.has_notes_slide else ""
        out.append({"slide": i, "text": "\n".join(parts), "notes": notes})
    return out


def main():
    N = json.loads((EVAL / "results" / "deck_numbers.json").read_text(encoding="utf-8"))
    if (EVAL / 'deliverables/cer_statistics.json').exists():
        N.update(json.loads((EVAL / 'deliverables/cer_statistics.json').read_text(encoding='utf-8')))
    deck = EVAL / 'deliverables/midterm_CER_revised.pptx'
    if not deck.exists():
        deck = EVAL / 'deliverables/midterm_CER.pptx'
    if not deck.exists():
        deck = EVAL / 'deliverables/midterm.pptx'
    slides = slide_texts(deck)
    md_notes = (EVAL / "deliverables" / "speaker_notes.md").read_text(encoding="utf-8")
    wb = load_workbook(EVAL / "deliverables" / "results_share.xlsx", data_only=True)

    rows, used_displays = [], set()
    for key, item in N.items():
        if not isinstance(item, dict) or "display" not in item or key == "review_rule":
            continue
        disp = item["display"]
        has = lambda text: re.search(rf"(?<!\d)(?<!\d[,.]){re.escape(disp)}(?!\d)(?![,.]\d)", text) is not None
        on_slides = [str(s["slide"]) for s in slides if disp != "TBD" and has(s["text"])]
        in_notes = disp != "TBD" and has(md_notes)
        if disp == "TBD":
            # TBD는 문자열로 위치를 찾을 수 없으므로 라벨 기준으로 사용처 표시하지 않음
            continue
        elif not on_slides and not in_notes:
            continue
        sheet, cell = item["ref"].split("!")
        live = wb[sheet][cell].value
        same = (live == item["value"]) or (live is None and item["value"] is None)
        used_displays.add(disp)
        rows.append((item["label"], disp, item["ref"], live, ", ".join(on_slides) or "—", "O" if in_notes else "—", "일치" if same else "불일치"))

    lines = ["# 숫자 대조표 — 발표 자료 ↔ results_share.xlsx", "",
             "자동 생성: `scripts/number_check.py`. 기존 집계와 추가 CER 분석은 각각 `results/deck_numbers.json`, `deliverables/cer_statistics.json`에서 읽고 공유용 결과 시트의 출처 셀과 대조한다.", "",
             f"- 측정 데이터: **{'있음' if N['has_data'] else '없음 — 정확도·속도·리소스·로컬 비용은 TBD'}**",
             f"- 슬라이드 7 분기: **{N['branch']}**", "",
             "## 1. 결과 시트 숫자", "",
             "| 항목 | 발표 표기 | results_share.xlsx 셀 | 셀 값(재확인) | 슬라이드 | 메모 | 대조 |", "|---|---|---|---|---|---|---|"]
    for label, disp, ref, live, sl, nt, ok in rows:
        live_s = f"{live:.6g}" if isinstance(live, float) else str(live)
        lines.append(f"| {label} | {disp} | `{ref}` | {live_s} | {sl} | {nt} | {ok} |")
    tbd = [r for r in rows if r[1] == "TBD"]

    # 결과 시트 밖 숫자 찾기
    lines += ["", "## 2. 결과 시트 밖의 숫자 (측정값·단가가 아님을 확인)", "",
              "| 위치 | 숫자가 든 구절 | 분류 |", "|---|---|---|"]
    unexplained = []
    sources = [(f"슬라이드 {s['slide']}", s["text"]) for s in slides] + [(f"슬라이드 {s['slide']} 메모", s["notes"]) for s in slides]
    seen = set()
    for where, text in sources:
        # Protect the recorded date before stripping numeric result displays.
        # Otherwise a result such as 10 can partially erase 2026-10-10.
        scrub = text.replace('2026-10-10', '[단가 조사일]')
        for disp in sorted(used_displays, key=len, reverse=True):
            if disp != "TBD":
                scrub = re.sub(rf"(?<!\d)(?<!\d[,.]){re.escape(disp)}(?!\d)(?![,.]\d)", " ", scrub)
        for m in re.finditer(r"[^\s]*\d[^\s]*", scrub):
            ctx = scrub[max(0, m.start() - 12): m.end() + 12].replace("\n", " ").strip()
            reason = next((why for pat, why in NON_MEASURE if re.search(pat, scrub[max(0, m.start() - 15): m.end() + 15])), None)
            key = (where.split(" 메모")[0], m.group(), reason)
            if key in seen:
                continue
            seen.add(key)
            if reason is None:
                unexplained.append((where, ctx))
            lines.append(f"| {where} | …{ctx}… | {reason or '**확인 필요**'} |")
    lines += ["", "## 3. 요약", "",
              f"- 결과 시트 숫자 {len(rows)}개 대조, 불일치 {sum(r[6] != '일치' for r in rows)}개",
              f"- TBD로 남은 항목 {len(tbd)}개" + (": " + ", ".join(r[0] for r in tbd) if tbd else ""),
              f"- 분류되지 않은 숫자 {len(unexplained)}개" + ("" if not unexplained else " — 위 표의 '확인 필요' 행"), ""]
    out = EVAL / "deliverables" / "number_check.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"저장: {out} — 대조 {len(rows)}개, 불일치 {sum(r[6] != '일치' for r in rows)}, TBD {len(tbd)}, 미분류 숫자 {len(unexplained)}")
    for u in unexplained:
        print("  확인 필요:", u)


if __name__ == "__main__":
    main()
