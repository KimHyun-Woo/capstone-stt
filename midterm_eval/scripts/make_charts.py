"""7단계 차트: deliverables/results.xlsx(재계산된 값) → charts/*.png

숫자는 전부 results.xlsx에서 읽는다. 측정 데이터가 없으면 정확도·RTF 차트는 만들지 않고 건너뛴다.

    python build_results.py && python <xlsx skill>/scripts/recalc.py ../deliverables/results.xlsx
    python make_charts.py
"""
import argparse
from pathlib import Path

try:
    import koreanize_matplotlib  # noqa: F401
except ImportError:
    pass  # Windows에서는 아래 맑은 고딕 사용
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
plt.rcParams['font.family'] = 'Malgun Gothic'
plt.rcParams['axes.unicode_minus'] = False
from openpyxl import load_workbook  # noqa: E402

HERE = Path(__file__).resolve().parent
EVAL = HERE.parent
# dataviz 기본 팔레트(라이트) 앞 3개 슬롯 + 중립 회색
BLUE, ORANGE, AQUA, GRAY = "#2a78d6", "#eb6834", "#1baf7a", "#8c8b86"
INK, INK2, GRID = "#0b0b0b", "#52514e", "#e4e3df"


def style(ax, title):
    ax.set_title(title, loc="left", fontsize=14, color=INK, pad=12)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(GRID)
    ax.tick_params(colors=INK2, labelsize=11)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def num(v):
    return v if isinstance(v, (int, float)) else None


def summary(wb):
    ws = wb["요약"]
    return {ws.cell(r, 1).value: ws.cell(r, 2).value for r in range(4, ws.max_row + 1)}


def chart_cer(s, out):
    keys = [("CER", "CER 교정 전 (전체 기준)", "CER 교정 후 (전체 기준)"),
            ("띄어쓰기 무시 CER", "띄어쓰기 무시 CER 교정 전", "띄어쓰기 무시 CER 교정 후")]
    if not all(num(s[b]) is not None for _, b, _ in keys):
        return None
    fig, ax = plt.subplots(figsize=(7, 4.2), dpi=200)
    x = range(len(keys))
    w = 0.34
    for off, idx, color, label in ((-w / 2 - 0.01, 1, BLUE, "교정 전"), (w / 2 + 0.01, 2, ORANGE, "교정 후")):
        vals = [s[k[idx]] * 100 for k in keys]
        bars = ax.bar([i + off for i in x], vals, w, color=color, label=label)
        for b, v in zip(bars, vals):
            ax.text(b.get_x() + b.get_width() / 2, v, f"{v:.2f}%", ha="center", va="bottom", fontsize=11, color=INK)
    ax.set_xticks(list(x), [k[0] for k in keys])
    ax.set_ylabel("오류율 (%)", color=INK2)
    style(ax, "교정 전·후 글자 오류율 (전체 기준)")
    ax.legend(frameon=False, loc="upper center", bbox_to_anchor=(0.5, -0.12), ncol=2)
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)
    return out


def chart_verdict(s, out):
    labels = ["개선", "동일", "악화"]
    vals = [num(s[f"교정 {l} 샘플 비율"]) for l in labels]
    if any(v is None for v in vals):
        return None
    fig, ax = plt.subplots(figsize=(7, 3.6), dpi=200)
    bars = ax.bar(labels, [v * 100 for v in vals], 0.55, color=[BLUE, GRAY, ORANGE])
    for b, v in zip(bars, vals):
        ax.text(b.get_x() + b.get_width() / 2, v * 100, f"{v * 100:.0f}%", ha="center", va="bottom", fontsize=12, color=INK)
    ax.set_ylabel("샘플 비율 (%)", color=INK2)
    style(ax, f"교정 판정 (샘플 {s['샘플 수']}개, 샘플 CER 기준)")
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)
    return out


def chart_rtf(wb, out):
    ws = wb["샘플별 결과"]
    head = [c.value for c in ws[1]]
    col = head.index("RTF 총") + 1
    vals = [ws.cell(r, col).value for r in range(2, ws.max_row + 1)]
    vals = [v for v in vals if isinstance(v, (int, float))]
    if not vals:
        return None
    fig, ax = plt.subplots(figsize=(7, 3.8), dpi=200)
    ax.hist(vals, bins=min(20, max(5, len(vals) // 5)), color=BLUE, edgecolor="white", linewidth=1)
    ax.axvline(1.0, color=INK2, linestyle="--", linewidth=1.5)
    ax.text(1.0, ax.get_ylim()[1] * 0.95, " 실시간(RTF 1)", color=INK2, va="top", fontsize=10)
    ax.set_xlabel("RTF (처리시간 ÷ 오디오 길이, 작을수록 빠름)", color=INK2)
    ax.set_ylabel("샘플 수", color=INK2)
    style(ax, "샘플별 처리 속도 분포 (STT + 교정)")
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)
    return out


def chart_cost(wb, out):
    ws = wb["비용 분석"]
    rows = []
    for r in range(1, ws.max_row + 1):
        if ws.cell(r, 1).value == "서비스":
            r += 1
            while ws.cell(r, 1).value and ws.cell(r, 2).value:
                svc, mode, cost = ws.cell(r, 1).value, ws.cell(r, 2).value, ws.cell(r, 6).value
                level = str(ws.cell(r, 10).value or '')
                if '공식 페이지 확인' in level:
                    rows.append((f"{svc} {mode.split(' (')[0]}", cost, BLUE))
                r += 1
            break
    for r in range(1, ws.max_row + 1):
        label = str(ws.cell(r, 1).value or "")
        if label.startswith("우리 로컬"):
            rows.append(("우리 로컬 (STT + LLM 교정)", ws.cell(r, 2).value, ORANGE))
        elif label.startswith("하이브리드 묶어서"):
            rows.append(("하이브리드 (저신뢰 구간만 Google)", ws.cell(r, 2).value, AQUA))
    rows = rows[::-1]
    fig, ax = plt.subplots(figsize=(7, 4.6), dpi=200)
    y = range(len(rows))
    vals = [v if isinstance(v, (int, float)) else 0 for _, v, _ in rows]
    ax.barh(list(y), vals, 0.6, color=[c for *_, c in rows])
    xmax = max(vals) or 1
    for i, (_, v, _) in enumerate(rows):
        label = rows[i][0]
        tbd = "단가 미확인 (콘솔 요금 안내 확인 필요)" if label.startswith("NAVER") else "TBD (측정 후 계산)"
        txt = f"{v:,.0f}원" if isinstance(v, (int, float)) and v >= 10 else (f"{v:,.1f}원" if isinstance(v, (int, float)) else tbd)
        ax.text((v if isinstance(v, (int, float)) else 0) + xmax * 0.01, i, txt, va="center", fontsize=11, color=INK)
    ax.set_yticks(list(y), [l.replace(" Standard", "").replace("Cloud STT ", "").replace("AI Speech ", "").replace(" Tier 1", "") for l, _, _ in rows])
    ax.set_xlim(0, xmax * 1.45)
    ax.set_xlabel("오디오 1시간 전사 비용 (원)", color=INK2)
    style(ax, "오디오 1시간 전사 비용 비교")
    ax.grid(axis="y", visible=False)
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    fig.text(0.01, 0.01, f"공식 확인 단가만 표시 · 환율 {ws['B6'].value:,.0f}원/USD, PC {ws['B13'].value:.0f}W 가정 · 전기요금만 · 서비스 간 품질 비교 없음",
             fontsize=8.5, color=INK2)
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    fig.savefig(out)
    plt.close(fig)
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--xlsx", type=Path, default=EVAL / "deliverables" / "results.xlsx")
    p.add_argument("--out", type=Path, default=EVAL / "charts")
    args = p.parse_args()
    wb = load_workbook(args.xlsx, data_only=True)
    if wb["요약"]["B4"].value is None and wb["비용 분석"]["B6"].value is None:
        raise SystemExit("값이 비어 있습니다. 엑셀에서 results.xlsx를 열고 저장한 뒤 다시 실행하세요 (수식 값 계산).")
    args.out.mkdir(parents=True, exist_ok=True)
    s = summary(wb)
    for name, fn in (("cer_before_after.png", lambda o: chart_cer(s, o)), ("verdict_ratio.png", lambda o: chart_verdict(s, o)),
                     ("rtf_distribution.png", lambda o: chart_rtf(wb, o)), ("cost_per_hour.png", lambda o: chart_cost(wb, o))):
        path = fn(args.out / name)
        print(f"{name}: {'생성' if path else '건너뜀 (측정 데이터 없음)'}")


if __name__ == "__main__":
    main()
