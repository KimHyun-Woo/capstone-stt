"""7단계: results/raw.jsonl + results/env.json → deliverables/results.xlsx

요약·비용 시트의 값은 모두 엑셀 수식이다. 측정 데이터가 없으면 수식이 "TBD"를 표시한다.
가정 셀(파란 글씨, 노란 칸)만 바꾸면 비용이 다시 계산된다.

    python build_results.py [--raw ../results/raw.jsonl] [--out ../deliverables/results.xlsx]
    python <xlsx skill>/scripts/recalc.py ../deliverables/results.xlsx   # 수식 값 계산 (LibreOffice)
"""
import argparse
import json
from pathlib import Path

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

HERE = Path(__file__).resolve().parent
EVAL = HERE.parent
SURVEY_DATE = "2026-10-10"
ATTRIBUTION = "본 결과는 한국지능정보사회진흥원(NIA) AI 허브의 「방송콘텐츠 대화체 음성인식 데이터」를 활용함"
SHARE = False  # --share: 전사 원문(정답·STT·교정 텍스트)을 넣지 않은 공유용 버전

FONT = "Arial"
BLUE = Font(name=FONT, color="0000FF")
BLACK = Font(name=FONT)
GREEN = Font(name=FONT, color="008000")
BOLD = Font(name=FONT, bold=True)
TITLE = Font(name=FONT, bold=True, size=14)
HEAD_FILL = PatternFill("solid", fgColor="D9E1F2")
INPUT_FILL = PatternFill("solid", fgColor="FFFF00")
THIN = Border(bottom=Side(style="thin", color="BFBFBF"))
WRAP = Alignment(wrap_text=True, vertical="top")

S_SAMPLES, S_SEGS, S_COST, S_SUM, S_CASES, S_ENV = "샘플별 결과", "저신뢰 구간", "비용 분석", "요약", "오류 사례", "환경·가정·출처"
S_SAMPLES_UTT = "샘플별 결과(발화만)"
COND_LABEL = {"wide": "넓게 자른 구간", "utterance": "발화만 자른 구간"}
PRIMARY, SECONDARY = "wide", "utterance"  # 요약 B열(비용 계산에 쓰는 주 결과) / C열(비교)
q = lambda name: f"'{name}'"  # 시트 이름에 공백·기호가 있으면 따옴표

# ---------- 클라우드 단가 (조사일 2026-10-10) ----------
# (서비스, 모델/모드, USD/분 또는 수식, 과금 단위 초, 최소 과금 초, 확인 수준, 출처, 메모)
PROVIDERS = [
    ("Google Cloud STT", "V2 Standard (0~50만 분/월)", 0.016, 1, 0, "공식 페이지 확인",
     "https://cloud.google.com/speech-to-text/pricing",
     "요청마다 1초 단위 올림. V2 Standard 무료 구간 없음(V1은 월 60분 무료)"),
    ("AWS Transcribe", "Standard batch Tier 1 (US)", 0.024, 1, 15, "2차 출처(공식 페이지 직접 접속 불가)",
     "https://aws.amazon.com/transcribe/pricing/",
     "1초 단위, 요청당 최소 15초 (공식 페이지 문구가 검색 결과에 인용됨). 단가는 리전·티어별 상이"),
    ("Azure AI Speech", "Standard real-time", "=1/60", 1, 0, "2차 출처",
     "https://azure.microsoft.com/pricing/details/speech/",
     "$1.00/시간. 과금 단위 미확인(초 단위 가정)"),
    ("Azure AI Speech", "Standard batch", "=0.18/60", 1, 0, "2차 출처",
     "https://azure.microsoft.com/pricing/details/speech/",
     "$0.18/시간 (tokenprice.fyi 등). 과거 $0.36/시간 자료와 상충 → 공식 확인 필요"),
    ("OpenAI", "gpt-4o-transcribe", 0.006, 1, 0, "2차 출처(공식 페이지 스냅샷 인용)",
     "https://platform.openai.com/docs/pricing",
     "토큰 과금, 분당 추정치. 초 단위 가정"),
    ("OpenAI", "gpt-4o-mini-transcribe", 0.003, 1, 0, "2차 출처",
     "https://platform.openai.com/docs/pricing",
     "토큰 과금, 분당 추정치. 초 단위 가정"),
    ("NAVER CLOVA Speech", "장문 인식", None, None, None, "미확인 — 콘솔 요금 안내 확인 필요",
     "https://www.ncloud.com/product/aiService/clovaSpeech",
     "공식 문서가 단가를 콘솔 요금 안내에서만 제공(10/10 재검색에도 공개 단가 없음). 약 4년 전 블로그에 '요청당 15초 단위 과금' 언급(미검증). 단가·과금 단위 입력 시 자동 계산"),
]
BASELINE = 0  # 요약의 '클라우드' 기준 행: Google V2 (공식 페이지로 확인한 단가)

SOURCES = [
    ("Google Cloud Speech-to-Text 가격", "https://cloud.google.com/speech-to-text/pricing", "공식 페이지 직접 확인: V2 Standard $0.016/분, 1초 단위 올림"),
    ("AWS Transcribe 가격", "https://aws.amazon.com/transcribe/pricing/", "검색 결과 인용: 1초 단위·요청당 최소 15초. Tier1 $0.024/분은 다수 2차 출처"),
    ("AWS Transcribe 2차 출처", "https://brasstranscripts.com/blog/amazon-transcribe-pricing-2026-cost-calculator-guide", "$0.024/분"),
    ("Azure Speech 가격", "https://azure.microsoft.com/pricing/details/speech/", "공식 페이지 금액이 동적 로딩이라 직접 확인 실패"),
    ("Azure Speech 2차 출처", "https://tokenprice.fyi/models/azure-ai-speech", "real-time $1.00/h, batch $0.18/h"),
    ("OpenAI 가격", "https://platform.openai.com/docs/pricing", "gpt-4o-transcribe 추정 $0.006/분 (검색 스냅샷)"),
    ("OpenAI 2차 출처", "https://costgoat.com/pricing/openai-transcription", "gpt-4o-mini-transcribe $0.003/분, 신모델 GPT-Transcribe $0.0045/분 언급(미반영)"),
    ("CLOVA Speech 사용 준비", "https://guide.ncloud-docs.com/docs/clovaspeech-spec", "사용 시간 기반 과금, 단가는 콘솔 요금 안내"),
    ("클로바노트 무료 시간 (2차 출처)", "https://subanana.com/ko/blog/clovanote-unlimited-alternatives", "개인 월 300분, 동의 시 600분. 개인 유료 구매 불가"),
    ("클로바노트 (2차 출처)", "https://smarttechnote.com/clovanote-guide/", "월 300분/600분, 기업 Lite 월 2만 원/인"),
    ("원/달러 환율", "https://kr.investing.com/currencies/usd-krw", "2026-10-10(토) 기준 약 1,338~1,345원. 1,340원 사용"),
    ("주택용 전기요금 (2차 출처)", "https://glasswallet.com/calculate/electricity-bill/progressive-rate/", "기타계절 저압 2구간 214.6원/kWh, 기후환경 9.0, 연료비조정 +5"),
    ("4분기 전기요금 동결 (2차 출처)", "https://www.make2t.kr/2026/09/electricity-rate-october-2026.html", "2026년 4분기 연료비조정단가 +5원/kWh 유지"),
    ("교정 파트 측정치", "correction/README.md", "i5-1135G7, RAM 16GB, GPU 없음: 구간당 약 3초, 메모리 약 5.6GB"),
]


def style_header(ws, row, ncols):
    for c in range(1, ncols + 1):
        cell = ws.cell(row=row, column=c)
        cell.font, cell.fill, cell.alignment = BOLD, HEAD_FILL, Alignment(wrap_text=True, vertical="center")


def set_widths(ws, widths):
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w


ENV_VALUES, DOMAIN_VALUES = [], []


def load_raw(path):
    if not path or not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


# ---------- 샘플별 결과 ----------
SAMPLE_COLS = [
    # (헤더, 값 함수 또는 수식 템플릿 "{r}"=행, 숫자 형식)
    ("id", lambda d: d["id"], None),
    ("도메인", lambda d: d.get("domain") or d.get("genre"), None),
    ("프로그램", lambda d: d.get("program"), None),
    ("오디오 길이(초)", lambda d: d["audio_sec"], "0.0"),
    ("STT 시간(초)", lambda d: d["stt_sec"], "0.00"),
    ("교정 시간(초)", lambda d: d["llm_sec"], "0.00"),
    ("총 시간(초)", "=E{r}+F{r}", "0.00"),
    ("RTF STT", "=E{r}/D{r}", "0.000"),
    ("RTF 교정", "=F{r}/D{r}", "0.000"),
    ("RTF 총", "=G{r}/D{r}", "0.000"),
    ("구간 수(전사 있음)", lambda d: d["segments_nonempty"], "0"),
    ("저신뢰 구간 수", lambda d: d["review_segments"], "0"),
    ("저신뢰 길이(초)", lambda d: d["review_sec"], "0.0"),
    ("저신뢰 비율(길이)", "=M{r}/D{r}", "0.0%"),
    ("저신뢰 비율(구간)", "=IF(K{r}=0,0,L{r}/K{r})", "0.0%"),
    ("저신뢰 판정 규칙", lambda d: d["review_rule"], None),
    ("교정 변경 구간", lambda d: d["llm_changed"], "0"),
    ("교정 실패 구간", lambda d: d["llm_failed"], "0"),
    ("정답 글자 수", lambda d: d["before"]["char_ref"], "0"),
    ("글자 편집(교정 전)", lambda d: d["before"]["char_edits"], "0"),
    ("글자 편집(교정 후)", lambda d: d["after"]["char_edits"], "0"),
    ("CER 교정 전", "=IF(S{r}=0,\"\",T{r}/S{r})", "0.0%"),
    ("CER 교정 후", "=IF(S{r}=0,\"\",U{r}/S{r})", "0.0%"),
    ("정답 어절 수", lambda d: d["before"]["word_ref"], "0"),
    ("어절 편집(교정 전)", lambda d: d["before"]["word_edits"], "0"),
    ("어절 편집(교정 후)", lambda d: d["after"]["word_edits"], "0"),
    ("WER 교정 전", "=IF(X{r}=0,\"\",Y{r}/X{r})", "0.0%"),
    ("WER 교정 후", "=IF(X{r}=0,\"\",Z{r}/X{r})", "0.0%"),
    ("정답 글자 수(공백 제외)", lambda d: d["before"]["nospace_ref"], "0"),
    ("공백무시 편집(교정 전)", lambda d: d["before"]["nospace_edits"], "0"),
    ("공백무시 편집(교정 후)", lambda d: d["after"]["nospace_edits"], "0"),
    ("공백무시 CER 전", "=IF(AC{r}=0,\"\",AD{r}/AC{r})", "0.0%"),
    ("공백무시 CER 후", "=IF(AC{r}=0,\"\",AE{r}/AC{r})", "0.0%"),
    ("교정 판정", "=IF(U{r}<T{r},\"개선\",IF(U{r}>T{r},\"악화\",\"동일\"))", None),
    ("피크 RAM STT(MB)", lambda d: d["peak"].get("stt_rss_mb"), "0"),
    ("피크 RAM LLM(MB)", lambda d: d["peak"].get("llm_rss_mb"), "0"),
    ("피크 VRAM STT(MB)", lambda d: d["peak"].get("stt_vram_mb"), "0"),
    ("GPU 사용 LLM(MB)", lambda d: d["peak"].get("llm_gpu_used_mb"), "0"),
    ("잡음 조건", lambda d: d.get("environment") or "", None),
    ("전문용어 수", lambda d: d.get("term_total", 0), "0"),
    ("용어 적중(교정 전)", lambda d: d["before"].get("term_hits", 0), "0"),
    ("용어 적중(교정 후)", lambda d: d["after"].get("term_hits", 0), "0"),
]
TEXT_COLS = [
    ("정답(원문)", lambda d: d["ref_raw"], None),
    ("STT 출력", lambda d: d["stt_text"], None),
    ("교정 출력", lambda d: d["corrected_text"], None),
]
COL = {h: get_column_letter(i) for i, (h, _, _) in enumerate(SAMPLE_COLS, 1)}


def sheet_samples(wb, raw, name=S_SAMPLES):
    ws = wb.create_sheet(name)
    cols = SAMPLE_COLS + ([] if SHARE else TEXT_COLS)
    for c, (h, _, _) in enumerate(cols, 1):
        ws.cell(row=1, column=c, value=h)
    style_header(ws, 1, len(cols))
    for r, d in enumerate(raw, 2):
        for c, (_, fn, fmt) in enumerate(cols, 1):
            cell = ws.cell(row=r, column=c, value=fn.format(r=r) if isinstance(fn, str) else fn(d))
            cell.font = BLACK
            if fmt:
                cell.number_format = fmt
    ws.freeze_panes = "B2"
    set_widths(ws, [8, 10, 14] + [11] * (len(SAMPLE_COLS) - 3) + ([] if SHARE else [50, 50, 50]))
    if not raw:
        ws.cell(row=2, column=1, value="측정 데이터 없음 — run_eval.py 실행 후 build_results.py 재실행").font = Font(name=FONT, italic=True, color="C00000")


# ---------- 비용 분석 (가정 셀 위치를 다른 시트가 참조하므로 고정) ----------
A = {}  # 이름 → 셀 주소 (비용 시트)


def sheet_cost(wb):
    ws = wb.create_sheet(S_COST)
    ws["A1"] = "비용 분석 — 오디오 1시간 전사당 비용(원)"
    ws["A1"].font = TITLE
    ws["A2"] = "파란 글씨 = 입력값, 노란 칸 = 확인·입력 필요. 클라우드는 실제 호출 없이 공개 단가로 추정. 하드웨어 구매비는 범위 밖(기존 PC 사용 전제)."
    ws["A2"].font = Font(name=FONT, italic=True)

    ws["A4"] = "공통 가정"
    ws["A4"].font = BOLD
    for c, h in enumerate(["항목", "값", "단위", "출처·메모"], 1):
        ws.cell(row=5, column=c, value=h)
    style_header(ws, 5, 4)
    sm = q(S_SUM)
    rows = [
        ("fx", "원/달러 환율", 1340, "원/USD", f"{SURVEY_DATE}(토) 기준 약 1,338~1,345원 (Investing.com, Wise). 반올림 1,340"),
        ("tariff", "전력량요금 (주택용 저압, 기타계절 2구간 201~400kWh)", 214.6, "원/kWh", "2차 출처. 일반 가정 월 사용량이 이 구간이라고 가정 (한계 단가)"),
        ("climate", "기후환경요금", 9.0, "원/kWh", "2차 출처"),
        ("fuel", "연료비조정요금 (2026년 4분기)", 5.0, "원/kWh", "2차 출처, 4분기 동결"),
        ("vat", "부가가치세", 0.10, "비율", ""),
        ("fund", "전력산업기반기금", 0.027, "비율", ""),
        ("price_kwh", "실효 전기요금", "=(B7+B8+B9)*(1+B10+B11)", "원/kWh", "수식"),
        ("watt", "처리 중 평균 소비전력 (가정)", 65, "W", "노트북 어댑터 65W를 상한으로 가정 (교정 측정 PC i5-1135G7 TDP 28W). 데스크톱+GPU면 바꿔 입력"),
        ("hours_month", "월 사용량 (시나리오)", 20, "시간/월", "대학생 강의 녹음 예: 주 5시간 × 4주"),
        ("rtf_total", "측정 RTF (STT+교정, 전체 기준)", f"={sm}!B21", "배", "요약 시트에서 연결"),
        ("rtf_stt", "측정 RTF (STT만)", f"={sm}!B19", "배", "요약 시트에서 연결"),
        ("ratio", "저신뢰 비율 (길이 기준)", f"={sm}!B15", "비율", "요약 시트에서 연결. STT 규칙상 클립당 상위 절반 구간"),
        ("audio_total", "측정 오디오 총 길이", f"=SUM({q(S_SAMPLES)}!D:D)", "초", "구간별 전송 계산용"),
    ]
    for i, (key, label, val, unit, note) in enumerate(rows, 6):
        ws.cell(row=i, column=1, value=label)
        cell = ws.cell(row=i, column=2, value=val)
        if isinstance(val, str) and val.startswith("="):
            cell.font = GREEN if "!" in val else BLACK
        else:
            cell.font = BLUE
        ws.cell(row=i, column=3, value=unit)
        ws.cell(row=i, column=4, value=note).alignment = WRAP
        cell.number_format = "0.0%" if unit == "비율" else "#,##0.000" if unit == "배" else "#,##0.0"
        A[key] = f"$B${i}"
    # 행 번호 확인 (위 수식이 B7~B11을 참조)
    assert A["tariff"] == "$B$7" and A["fund"] == "$B$11"

    def ref(key):
        return A[key]

    # 로컬 비용
    r0 = 21
    ws.cell(row=r0, column=1, value="로컬 처리 전기요금").font = BOLD
    local_rows = [
        ("local_hour", "로컬(STT+LLM 교정) 1시간 처리 비용", f"=IFERROR({ref('rtf_total')}*{ref('watt')}/1000*{ref('price_kwh')},\"TBD\")",
         "원/오디오 1시간", "RTF × 1시간 × 소비전력(kW) × 실효 전기요금"),
        ("local_stt_hour", "로컬 STT만 1시간 처리 비용", f"=IFERROR({ref('rtf_stt')}*{ref('watt')}/1000*{ref('price_kwh')},\"TBD\")",
         "원/오디오 1시간", "하이브리드의 로컬 부분"),
    ]
    for i, (key, label, val, unit, note) in enumerate(local_rows, r0 + 1):
        ws.cell(row=i, column=1, value=label)
        c = ws.cell(row=i, column=2, value=val)
        c.number_format = "#,##0.00"
        ws.cell(row=i, column=3, value=unit)
        ws.cell(row=i, column=4, value=note)
        A[key] = f"$B${i}"

    # 클라우드 단가 표
    p0 = 26
    ws.cell(row=p0 - 1, column=1, value="클라우드 STT 단가와 1시간당 비용").font = BOLD
    heads = ["서비스", "모델/모드", "단가(USD/분)", "과금 단위(초)", "최소 과금(초)",
             "전체 전송 1시간(원)", "하이브리드-묶어서 1시간(원)", "하이브리드-구간별 1시간(원)",
             f"전체 전송 월 사용량(원)", "확인 수준", "출처", "조사일", "메모"]
    for c, h in enumerate(heads, 1):
        ws.cell(row=p0, column=c, value=h)
    style_header(ws, p0, len(heads))
    seg_sheet = q(S_SEGS)
    for i, (svc, mode, price, inc, mn, level, url, memo) in enumerate(PROVIDERS):
        r = p0 + 1 + i
        seg_col = get_column_letter(4 + i)  # 저신뢰 구간 시트의 이 업체 과금 초 열
        vals = [svc, mode, price, inc, mn]
        for c, v in enumerate(vals, 1):
            cell = ws.cell(row=r, column=c, value=v)
            if c >= 3:
                cell.font = BLUE
                if v is None:
                    cell.fill = INPUT_FILL
        ws.cell(row=r, column=3).number_format = "0.00000"
        ws.cell(row=r, column=6, value=f"=IF(C{r}=\"\",\"TBD\",C{r}*60*{ref('fx')})").number_format = "#,##0"
        ws.cell(row=r, column=7, value=f"=IFERROR(IF(C{r}=\"\",\"TBD\",{ref('ratio')}*60*C{r}*{ref('fx')}+{ref('local_stt_hour')}),\"TBD\")").number_format = "#,##0"
        ws.cell(row=r, column=8, value=(f"=IFERROR(IF(C{r}=\"\",\"TBD\",SUM({seg_sheet}!{seg_col}:{seg_col})/{ref('audio_total')}"
                                        f"*60*C{r}*{ref('fx')}+{ref('local_stt_hour')}),\"TBD\")")).number_format = "#,##0"
        ws.cell(row=r, column=9, value=f"=IFERROR(F{r}*{ref('hours_month')},\"TBD\")").number_format = "#,##0"
        ws.cell(row=r, column=10, value=level)
        ws.cell(row=r, column=11, value=url)
        ws.cell(row=r, column=12, value=SURVEY_DATE)
        ws.cell(row=r, column=13, value=memo).alignment = WRAP
        A[f"prov{i}"] = r
    last = p0 + len(PROVIDERS)
    A["prov_first"], A["prov_last"] = p0 + 1, last
    ws.cell(row=last + 1, column=1, value=("하이브리드 = 로컬 STT 전기요금 + 저신뢰 구간만 클라우드 전송. "
                                           "묶어서: 저신뢰 구간을 이어붙여 한 번에 전송(올림 손해 없음). "
                                           "구간별: 구간마다 따로 전송 → 과금 단위 올림·최소 과금 적용 ('저신뢰 구간' 시트)")).alignment = WRAP

    # 방식 비교 (요약·차트용)
    b = last + 4
    ws.cell(row=b - 1, column=1, value="방식 비교 (클라우드 기준: Google V2 Standard — 공식 페이지로 단가 확인)").font = BOLD
    for c, h in enumerate(["방식", "1시간(원)", "월 사용량(원)", "클라우드 대비 절감률"], 1):
        ws.cell(row=b, column=c, value=h)
    style_header(ws, b, 4)
    base = A["prov0"]
    aws = A["prov1"]
    compare = [
        ("클라우드 전체 전송 (Google V2)", f"=F{base}"),
        ("클라우드 전체 전송 (조사 업체 중 최저가)", f"=IFERROR(MIN(F{A['prov_first']}:F{A['prov_last']}),\"TBD\")"),
        ("우리 로컬 (STT + 로컬 LLM 교정)", f"={ref('local_hour')}"),
        ("하이브리드 묶어서 (로컬 STT + 저신뢰 구간 Google)", f"=G{base}"),
        ("하이브리드 구간별 (로컬 STT + 저신뢰 구간 Google)", f"=H{base}"),
        ("하이브리드 구간별 (AWS, 요청당 최소 15초)", f"=H{aws}"),
    ]
    for i, (label, f) in enumerate(compare, b + 1):
        ws.cell(row=i, column=1, value=label)
        ws.cell(row=i, column=2, value=f).number_format = "#,##0.00"
        ws.cell(row=i, column=3, value=f"=IFERROR(B{i}*{ref('hours_month')},\"TBD\")").number_format = "#,##0"
        ws.cell(row=i, column=4, value=f"=IFERROR(1-B{i}/$B${b + 1},\"TBD\")").number_format = "0.0%"
    A["cmp_first"] = b + 1
    A["cmp_rows"] = {k: b + 1 + i for i, k in enumerate(["cloud", "cloud_min", "local", "hyb_bundle", "hyb_seg", "hyb_seg_aws"])}

    # 클로바노트 비교
    c0 = b + len(compare) + 3
    ws.cell(row=c0 - 1, column=1, value="소비자 비교: 클로바노트 (개인)").font = BOLD
    clova = [
        ("free_base", "기본 무료 제공", 300, "분/월", "2차 출처 (공식 도움말 미확인)"),
        ("free_max", "동의 시 무료 제공", 600, "분/월", "2차 출처"),
        ("need", "시나리오 월 사용량", f"={ref('hours_month')}*60", "분/월", "수식"),
        ("over", "무료 초과분 (동의 시 기준)", f"=MAX(0,B{c0 + 2}-B{c0 + 1})", "분/월", "개인용 추가 구매 불가로 소개됨(2차 출처) → 초과분은 다른 서비스 필요"),
    ]
    for i, (key, label, val, unit, note) in enumerate(clova, c0):
        ws.cell(row=i, column=1, value=label)
        cell = ws.cell(row=i, column=2, value=val)
        cell.font = BLACK if isinstance(val, str) else BLUE
        ws.cell(row=i, column=3, value=unit)
        ws.cell(row=i, column=4, value=note)
        A[key] = f"$B${i}"

    ws.cell(row=c0 + 6, column=1, value="범위 밖: 하드웨어 구매비·감가상각 (기존 PC 사용 전제), 인건비, 클라우드 데이터 전송비").font = Font(name=FONT, italic=True)

    # 손익분기와 RTF 가정별 로컬 비용 (측정 전 참고용 — 측정값이 아님)
    k0 = c0 + 9
    ws.cell(row=k0 - 1, column=1, value="손익분기 RTF와 RTF 가정별 로컬 비용 (측정값 아님, 가정 시나리오)").font = BOLD
    per_rtf = f"{ref('watt')}/1000*{ref('price_kwh')}"  # RTF 1일 때 오디오 1시간당 전기요금
    ws.cell(row=k0, column=1, value="RTF 1당 로컬 전기요금")
    ws.cell(row=k0, column=2, value=f"={per_rtf}").number_format = "#,##0.00"
    ws.cell(row=k0, column=3, value="원/오디오 1시간")
    ws.cell(row=k0 + 1, column=1, value="손익분기 RTF — 조사 업체 최저가 대비")
    ws.cell(row=k0 + 1, column=2, value=f"=IFERROR(B{A['cmp_rows']['cloud_min']}/B{k0},\"TBD\")").number_format = "#,##0.0"
    ws.cell(row=k0 + 1, column=3, value="배")
    ws.cell(row=k0 + 1, column=4, value="로컬 RTF가 이 값보다 작으면 전기요금이 최저가 클라우드보다 쌈")
    ws.cell(row=k0 + 2, column=1, value="손익분기 RTF — Google V2 대비")
    ws.cell(row=k0 + 2, column=2, value=f"=IFERROR(B{A['cmp_rows']['cloud']}/B{k0},\"TBD\")").number_format = "#,##0.0"
    ws.cell(row=k0 + 2, column=3, value="배")
    A["breakeven_min"], A["breakeven_google"], A["per_rtf"] = f"$B${k0 + 1}", f"$B${k0 + 2}", f"$B${k0}"
    ws.cell(row=k0 + 4, column=1, value="가정 RTF")
    ws.cell(row=k0 + 4, column=2, value="로컬 1시간(원)")
    ws.cell(row=k0 + 4, column=3, value="월 사용량(원)")
    style_header(ws, k0 + 4, 3)
    for i, rtf in enumerate([0.25, 0.5, 1, 2], k0 + 5):
        ws.cell(row=i, column=1, value=rtf).font = BLUE
        ws.cell(row=i, column=2, value=f"=A{i}*$B${k0}").number_format = "#,##0.00"
        ws.cell(row=i, column=3, value=f"=B{i}*{ref('hours_month')}").number_format = "#,##0"
    set_widths(ws, [46, 16, 14, 16, 12, 16, 18, 18, 18, 22, 40, 11, 50])
    return ws


# ---------- 저신뢰 구간 (구간별 과금 계산) ----------
def sheet_segments(wb, raw):
    ws = wb.create_sheet(S_SEGS)
    heads = ["샘플 id", "구간 순번", "길이(초)"] + [f"과금 초: {s} {m}" for s, m, *_ in PROVIDERS]
    for c, h in enumerate(heads, 1):
        ws.cell(row=1, column=c, value=h)
    style_header(ws, 1, len(heads))
    cost = q(S_COST)
    r = 2
    for d in raw:
        for k, dur in enumerate(d["review_durations"]):
            ws.cell(row=r, column=1, value=d["id"])
            ws.cell(row=r, column=2, value=k + 1)
            ws.cell(row=r, column=3, value=dur).number_format = "0.000"
            for i in range(len(PROVIDERS)):
                pr = A[f"prov{i}"]
                inc, mn = f"{cost}!$D${pr}", f"{cost}!$E${pr}"
                ws.cell(row=r, column=4 + i, value=f"=IF({inc}=\"\",\"\",MAX({mn},ROUNDUP(C{r}/{inc},0)*{inc}))").number_format = "0.0"
            r += 1
    set_widths(ws, [10, 10, 10] + [18] * len(PROVIDERS))
    ws.freeze_panes = "A2"


# ---------- 요약 ----------
def sheet_summary(wb):
    ws = wb[S_SUM]
    cost, env = q(S_COST), q(S_ENV)
    cr = A["cmp_rows"]

    def build(sheet_name):
        s = q(sheet_name)
        col = lambda h: f"{s}!${COL[h]}:${COL[h]}"
        n = f"COUNT({col('오디오 길이(초)')})"
        tbd = lambda expr: f"=IFERROR(IF({n}=0,\"TBD\",{expr}),\"TBD\")"
        rows = [
            # 4
            ("샘플 수", tbd(n), "개", "샘플별 결과 행 수"),
            ("총 오디오 길이", tbd(f"SUM({col('오디오 길이(초)')})/60"), "분", ""),
            ("CER 교정 전 (전체 기준)", tbd(f"SUM({col('글자 편집(교정 전)')})/SUM({col('정답 글자 수')})"), "", "편집거리 합 ÷ 정답 글자 수 합 (주 지표)"),
            ("CER 교정 후 (전체 기준)", tbd(f"SUM({col('글자 편집(교정 후)')})/SUM({col('정답 글자 수')})"), "", ""),
            ("CER 변화 (후 − 전)", tbd("B7-B6"), "%p", "음수면 개선"),
            ("띄어쓰기 무시 CER 교정 전", tbd(f"SUM({col('공백무시 편집(교정 전)')})/SUM({col('정답 글자 수(공백 제외)')})"), "", ""),
            # 10
            ("띄어쓰기 무시 CER 교정 후", tbd(f"SUM({col('공백무시 편집(교정 후)')})/SUM({col('정답 글자 수(공백 제외)')})"), "", ""),
            ("WER 교정 전 / 후", tbd(f"TEXT(SUM({col('어절 편집(교정 전)')})/SUM({col('정답 어절 수')}),\"0.0%\")&\" → \"&TEXT(SUM({col('어절 편집(교정 후)')})/SUM({col('정답 어절 수')}),\"0.0%\")"), "", ""),
            ("교정 개선 샘플 비율", tbd(f"COUNTIF({col('교정 판정')},\"개선\")/{n}"), "", "샘플 CER 기준"),
            ("교정 동일 샘플 비율", tbd(f"COUNTIF({col('교정 판정')},\"동일\")/{n}"), "", ""),
            ("교정 악화 샘플 비율", tbd(f"COUNTIF({col('교정 판정')},\"악화\")/{n}"), "", ""),
            # 15
            ("저신뢰 비율 (길이 기준)", tbd(f"SUM({col('저신뢰 길이(초)')})/SUM({col('오디오 길이(초)')})"), "", "클라우드로 보낼 분량"),
            ("저신뢰 비율 (구간 기준)", tbd(f"SUM({col('저신뢰 구간 수')})/SUM({col('구간 수(전사 있음)')})"), "", ""),
            ("저신뢰 판정 규칙", f"={env}!B18", "", "환경 시트"),
            ("교정 변경 구간 / 저신뢰 구간", tbd(f"SUM({col('교정 변경 구간')})&\" / \"&SUM({col('저신뢰 구간 수')})"), "개", "교정 실패 구간은 원문 유지"),
            # 19
            ("RTF STT (전체 기준)", tbd(f"SUM({col('STT 시간(초)')})/SUM({col('오디오 길이(초)')})"), "배", "처리시간 ÷ 오디오 길이. 1보다 작으면 실시간보다 빠름"),
            ("RTF 교정 (전체 기준)", tbd(f"SUM({col('교정 시간(초)')})/SUM({col('오디오 길이(초)')})"), "배", ""),
            ("RTF 총 (전체 기준)", tbd(f"SUM({col('총 시간(초)')})/SUM({col('오디오 길이(초)')})"), "배", ""),
            ("RTF 총 (샘플 평균 / 중앙값)", tbd(f"TEXT(AVERAGE({col('RTF 총')}),\"0.000\")&\" / \"&TEXT(MEDIAN({col('RTF 총')}),\"0.000\")"), "배", "보조 지표"),
            ("STT 모델 로딩 시간", f"=IF({env}!B16=\"\",\"TBD\",{env}!B16)", "초", "1회, 샘플 시간에 미포함"),
            # 24
            ("LLM 워밍업(로딩) 시간", f"=IF({env}!B17=\"\",\"TBD\",{env}!B17)", "초", "1회, 샘플 시간에 미포함"),
            ("피크 RAM — STT 단계", tbd(f"MAX({col('피크 RAM STT(MB)')})/1024"), "GB", "평가 프로세스 RSS"),
            ("피크 RAM — LLM 단계 (올라마)", tbd(f"MAX({col('피크 RAM LLM(MB)')})/1024"), "GB", "올라마 프로세스 RSS 합"),
            ("피크 VRAM — STT", tbd(f"IF(COUNT({col('피크 VRAM STT(MB)')})=0,\"GPU 없음\",MAX({col('피크 VRAM STT(MB)')})/1024)"), "GB", "torch.cuda.max_memory_allocated"),
            ("GPU 메모리 — LLM", tbd(f"IF(COUNT({col('GPU 사용 LLM(MB)')})=0,\"GPU 없음\",MAX({col('GPU 사용 LLM(MB)')})/1024)"), "GB", "nvidia-smi 폴링"),
            # 29
            ("1시간당 비용 — 클라우드 전체 (Google V2)", f"={cost}!B{cr['cloud']}", "원", "공개 단가 추정"),
            ("1시간당 비용 — 우리 로컬", f"={cost}!B{cr['local']}", "원", "전기요금만"),
            ("1시간당 비용 — 하이브리드 묶어서", f"={cost}!B{cr['hyb_bundle']}", "원", "로컬 STT + 저신뢰 구간 Google"),
            ("절감률 — 로컬 vs 클라우드", f"={cost}!D{cr['local']}", "", ""),
            ("절감률 — 하이브리드 vs 클라우드", f"={cost}!D{cr['hyb_bundle']}", "", ""),
            # 34
            ("월 사용량 비용 — 클라우드 / 로컬 / 하이브리드", (f"=IFERROR(TEXT({cost}!C{cr['cloud']},\"#,##0\")&\" / \"&IF(ISNUMBER({cost}!C{cr['local']}),TEXT({cost}!C{cr['local']},\"#,##0\"),\"TBD\")"
                                                      f"&\" / \"&IF(ISNUMBER({cost}!C{cr['hyb_bundle']}),TEXT({cost}!C{cr['hyb_bundle']},\"#,##0\"),\"TBD\"),\"TBD\")"),
             "원/월", f"=\"월 \"&{cost}!{A['hours_month']}&\"시간 기준\""),
            # 35
            ("전문용어 정확도 교정 전", tbd(f"SUM({col('용어 적중(교정 전)')})/SUM({col('전문용어 수')})"), "", "라벨 term 용어가 출력에 그대로 있는 비율"),
            ("전문용어 정확도 교정 후", tbd(f"SUM({col('용어 적중(교정 후)')})/SUM({col('전문용어 수')})"), "", "용어 보정 효과 (차별점)"),
            ("전문용어 포함 클립 / 전체 용어 수", tbd(f"COUNTIF({col('전문용어 수')},\">0\")&\" / \"&SUM({col('전문용어 수')})"), "개", ""),
            ("데이터셋 공식 기준 CER (참고선)", 0.1114, "", "AI Hub 71314 공식 성능: 이 데이터로 학습한 Conformer. 우리는 학습 없는 범용 로컬 모델"),
            ("데이터셋 공식 기준 WER (참고선)", 0.2514, "", "같은 출처 (AI Hub 데이터셋 페이지, 2026-10-10 확인)"),
        ]
        return rows, n, col

    rows, n, col = build(S_SAMPLES)
    rows2, _, _ = build(S_SAMPLES_UTT)
    ws["A1"] = "요약 — 저비용 로컬 개인화 STT 중간 평가"
    ws["A1"].font = TITLE
    ws["A2"] = f'=IF({n}=0,"측정 데이터 없음: 정확도·속도·리소스·로컬 비용은 TBD. 클라우드 단가만 계산됨","샘플 "&{n}&"개 측정 결과 (조건별 같은 구간)")'
    ws["A2"].font = Font(name=FONT, italic=True, color="C00000")
    for c, h in enumerate(["지표", f"{COND_LABEL[PRIMARY]} (주 결과)", COND_LABEL[SECONDARY], "단위", "계산 방법"], 1):
        ws.cell(row=3, column=c, value=h)
    style_header(ws, 3, 5)
    fmt = {6: "0.0%", 7: "0.0%", 8: "0.0%", 9: "0.0%", 10: "0.0%", 12: "0.0%", 13: "0.0%", 14: "0.0%", 15: "0.0%", 16: "0.0%",
           19: "0.000", 20: "0.000", 21: "0.000", 23: "0.0", 24: "0.0", 25: "0.00", 26: "0.00", 27: "0.00", 28: "0.00",
           29: "#,##0", 30: "#,##0.00", 31: "#,##0.00", 32: "0.0%", 33: "0.0%", 5: "0.0", 35: "0.0%", 36: "0.0%", 38: "0.00%", 39: "0.00%"}
    both = set(range(4, 29)) | {35, 36, 37}  # 조건별로 다른 값이 나오는 행 (비용·참고선은 주 결과만)
    for i, ((label, val, unit, note), (_, val2, _, _)) in enumerate(zip(rows, rows2), 4):
        ws.cell(row=i, column=1, value=label)
        for col_i, v in ((2, val), (3, val2 if i in both else None)):
            if v is None:
                continue
            c = ws.cell(row=i, column=col_i, value=v)
            c.font = BLUE if not isinstance(v, str) else GREEN if "!" in v and not v.startswith("=IFERROR(IF(COUNT") else BLACK
            if i in fmt:
                c.number_format = fmt[i]
        ws.cell(row=i, column=4, value=unit)
        ws.cell(row=i, column=5, value=note)
    assert ws["A19"].value.startswith("RTF STT") and ws["A21"].value.startswith("RTF 총 (전체") and ws["A15"].value.startswith("저신뢰 비율 (길이")
    assert ws["A38"].value.startswith("데이터셋 공식 기준 CER")

    # 잡음 조건별·도메인별 CER (값 목록은 데이터에서, 계산은 수식)
    r = 42
    for title, header, values in (("잡음 조건별 CER", "잡음 조건 (environment)", ENV_VALUES), ("도메인별 CER", "도메인", DOMAIN_VALUES)):
        ws.cell(row=r, column=1, value=title).font = BOLD
        for c, h in enumerate([header, "샘플 수", "CER 교정 전", "CER 교정 후"], 1):
            ws.cell(row=r + 1, column=c, value=h)
        style_header(ws, r + 1, 4)
        key_col = col("잡음 조건" if "잡음" in title else "도메인")
        r += 2
        for v in values or ["TBD (측정 전)"]:
            ws.cell(row=r, column=1, value=v)
            if values:
                ws.cell(row=r, column=2, value=f"=COUNTIF({key_col},A{r})")
                for c, h in ((3, "글자 편집(교정 전)"), (4, "글자 편집(교정 후)")):
                    ws.cell(row=r, column=c, value=f"=IFERROR(SUMIFS({col(h)},{key_col},A{r})/SUMIFS({col('정답 글자 수')},{key_col},A{r}),\"TBD\")").number_format = "0.0%"
            r += 1
        r += 1
    ws.cell(row=r + 1, column=1, value=ATTRIBUTION).font = Font(name=FONT, italic=True)
    set_widths(ws, [44, 24, 24, 10, 52])


# ---------- 오류 사례 ----------
def sheet_cases(wb, raw):
    ws = wb.create_sheet(S_CASES)
    ws["A1"] = "교정 개선·악화 상위 각 5개 (교정 전후 글자 편집 수 차이 기준)"
    ws["A1"].font = BOLD
    heads = ["구분", "id", "편집 수 전→후", "CER 전", "CER 후", "정답", "STT 출력", "교정 출력", "교정으로 바뀐 구간"]
    for c, h in enumerate(heads, 1):
        ws.cell(row=2, column=c, value=h)
    style_header(ws, 2, len(heads))
    delta = lambda d: d["after"]["char_edits"] - d["before"]["char_edits"]
    improved = sorted([d for d in raw if delta(d) < 0], key=lambda d: (delta(d), d["id"]))[:5]
    worse = sorted([d for d in raw if delta(d) > 0], key=lambda d: (-delta(d), d["id"]))[:5]
    r = 3
    for label, group in (("개선", improved), ("악화", worse)):
        if not group:
            ws.cell(row=r, column=1, value=label)
            ws.cell(row=r, column=2, value="해당 없음" if raw else "TBD (측정 전)")
            r += 1
        for d in group:
            changes = "\n".join(f"{c['before']} → {c['after']}" for c in d["changes"])
            texts = ["(공유용: 원문 생략)"] * 4 if SHARE else [d["ref_raw"], d["stt_text"], d["corrected_text"], changes]
            vals = [label, d["id"], f"{d['before']['char_edits']}→{d['after']['char_edits']}", d["before"]["cer"],
                    d["after"]["cer"], *texts]
            for c, v in enumerate(vals, 1):
                cell = ws.cell(row=r, column=c, value=v)
                cell.alignment = WRAP
                if c in (4, 5):
                    cell.number_format = "0.0%"
            r += 1
    set_widths(ws, [6, 8, 12, 8, 8, 45, 45, 45, 45])


# ---------- 환경·가정·출처 ----------
ENV_KEYS = [  # (표시 이름, env.json 키) — 요약 시트가 B16·B17·B18을 참조하므로 순서 고정
    ("측정 일시", "measured_at"), ("OS", "os"), ("CPU", "cpu"), ("CPU 코어(논리/물리)", "cores"),
    ("RAM(GB)", "ram_gb"), ("GPU·VRAM", "gpu"), ("Python", "python"), ("torch / transformers", "libs"),
    ("STT 모델", "stt_model"), ("STT 장치·정밀도·beam", "stt_cfg"), ("LLM 모델", "llm_model"),
    ("LLM 런타임(올라마)·양자화", "llm_runtime"), ("교정 프롬프트 버전", "llm_prompt_version"),
    ("STT 모델 로딩(초)", "stt_model_load_seconds"), ("LLM 워밍업(초)", "llm_warmup_seconds"),
    ("저신뢰 판정 규칙", "review_rule"), ("용어 목록", "glossary"), ("커밋", "commit"),
]


def sheet_env(wb, env):
    ws = wb.create_sheet(S_ENV)
    ws["A1"] = "실행 환경"
    ws["A1"].font = BOLD
    ws["C1"] = ATTRIBUTION
    ws["C1"].font = Font(name=FONT, italic=True)
    for c, h in enumerate(["항목", "값"], 1):
        ws.cell(row=2, column=c, value=h)
    style_header(ws, 2, 2)
    derived = dict(env)
    if env:
        derived["cores"] = f"{env.get('cpu_cores_logical')}/{env.get('cpu_cores_physical')}"
        derived["libs"] = f"{env.get('torch')} / {env.get('transformers')}"
        derived["stt_cfg"] = f"{env.get('stt_device')}, {env.get('stt_dtype')}, beam {env.get('stt_beam')}, threads {env.get('stt_threads')}"
        derived["llm_model"] = f"{env.get('llm_model')} ({env.get('llm_model_version')})"
        derived["llm_runtime"] = json.dumps(env.get("llm_runtime"), ensure_ascii=False)
    for i, (label, key) in enumerate(ENV_KEYS, 3):
        ws.cell(row=i, column=1, value=label)
        v = derived.get(key)
        ws.cell(row=i, column=2, value=v if v not in (None, "") else ("" if key in ("stt_model_load_seconds", "llm_warmup_seconds") else "TBD"))
    assert ws["A16"].value.startswith("STT 모델 로딩") and ws["A18"].value.startswith("저신뢰")
    if not env:
        ws["B18"] = "STT low_confidence: 파일(클립) 안 NLL 상위 ceil(N/2) 구간 (speech2text 기본 규칙)"

    r = len(ENV_KEYS) + 5
    ws.cell(row=r, column=1, value="정규화 규칙 요약 (상세: results/normalization_rules.md)").font = BOLD
    rules = ["정답 = original_form(철자 전사). form의 이중전사 (철자)/(발음)은 철자 쪽. 비식별 토큰(&name1&, @이름1) 발화·1초 미만 발화는 샘플에서 제외",
             "NFKC → 잡음 태그(b/ l/ o/ n/ u/)·표시된 간투어(어/) 제거 → *, + 제거 → 숫자를 한글 수사로 (hangeulToNumber 우선, 10분→십 분, 10시→열 시)",
             "→ 문장부호·기호 제거 → 순수 간투어 단독 토큰(어, 음, 아, 에 …) 제거 → 공백 정리",
             "같은 함수를 정답·STT·교정 출력에 적용. 주 지표 CER = 편집거리 합 ÷ 정답 글자 수 합 (공백 포함), 보조: 띄어쓰기 무시 CER, WER"]
    for k, t in enumerate(rules, r + 1):
        ws.cell(row=k, column=1, value=t)
    r += len(rules) + 3
    ws.cell(row=r, column=1, value=f"출처 (조사일 {SURVEY_DATE})").font = BOLD
    for c, h in enumerate(["항목", "URL", "내용"], 1):
        ws.cell(row=r + 1, column=c, value=h)
    style_header(ws, r + 1, 3)
    for k, (name, url, note) in enumerate(SOURCES, r + 2):
        ws.cell(row=k, column=1, value=name)
        ws.cell(row=k, column=2, value=url)
        ws.cell(row=k, column=3, value=note)
    k = r + 2 + len(SOURCES) + 1
    ws.cell(row=k, column=1, value="주의: 단가는 조사 시점 공개 자료 기준이며, '2차 출처' 항목은 공식 페이지에서 다시 확인 필요. 네트워크 정책상 일부 공식 페이지에 직접 접속하지 못함.").font = Font(name=FONT, italic=True)
    set_widths(ws, [40, 70, 70])


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--raw", type=Path, default=EVAL / "results" / "raw_wide.jsonl", help="주 결과: 넓게 자른 구간")
    p.add_argument("--raw2", type=Path, default=EVAL / "results" / "raw_utterance.jsonl", help="비교: 발화만 자른 구간")
    p.add_argument("--env", type=Path)
    p.add_argument("--out", type=Path, default=EVAL / "deliverables" / "results.xlsx")
    p.add_argument("--share", action="store_true", help="전사 원문 없는 공유용 (기본 출력: deliverables/results_share.xlsx)")
    args = p.parse_args()
    global SHARE, ENV_VALUES, DOMAIN_VALUES
    SHARE = args.share
    if SHARE and args.out == EVAL / "deliverables" / "results.xlsx":
        args.out = EVAL / "deliverables" / "results_share.xlsx"
    raw = load_raw(args.raw)
    raw2 = load_raw(args.raw2)
    ENV_VALUES = sorted({d.get("environment") or "" for d in raw} - {""})
    DOMAIN_VALUES = sorted({d.get("domain") or d.get("genre") or "" for d in raw} - {""})
    env_path = args.env or args.raw.parent / "env.json"
    env = json.loads(env_path.read_text(encoding="utf-8")) if env_path.exists() else {}

    wb = Workbook()
    wb.active.title = S_SUM
    sheet_samples(wb, raw)
    sheet_samples(wb, raw2, S_SAMPLES_UTT)
    sheet_cost(wb)  # A[] 채움 — 저신뢰 구간·요약보다 먼저
    sheet_segments(wb, raw)
    sheet_cases(wb, raw)
    sheet_env(wb, env)
    sheet_summary(wb)
    wb._sheets = [wb[n] for n in (S_SUM, S_SAMPLES, S_SAMPLES_UTT, S_COST, S_CASES, S_ENV, S_SEGS)]
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if cell.font is None or cell.font.name != FONT:
                    f = cell.font
                    cell.font = Font(name=FONT, bold=f.bold, italic=f.italic, color=f.color, size=f.size)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(args.out)
    print(f"저장: {args.out} (넓게 {len(raw)}개 / 발화만 {len(raw2)}개{', 공유용: 원문 없음' if SHARE else ''})")
    if (raw or raw2) and not SHARE:
        print("주의: 이 파일에는 AI Hub 전사 원문이 들어 있다 → 커밋·공유 금지 (공유는 --share 버전)")


if __name__ == "__main__":
    main()
