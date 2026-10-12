"""Build an offline, git-ignored report for the user's local inspection.

Never prints reference or transcription text. HTML uses escaped data, no network
assets, and no external links. The report is deliberately outside deliverables.
"""
import html
import json
from pathlib import Path
import jiwer

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'results/runs/cer_analysis'


def alignment(ref, hyp):
    result = jiwer.process_characters(ref, hyp)
    states = ['unknown'] * len(ref)
    for chunk in result.alignments[0]:
        for idx in range(chunk.ref_start_idx, chunk.ref_end_idx):
            states[idx] = chunk.type
    return result, states


def runs(indices):
    result = []
    for idx in indices:
        if result and result[-1][-1]+1 == idx:
            result[-1].append(idx)
        else:
            result.append([idx])
    return result


def visible(text):
    return text.replace(' ', '·')


def missing_list(ref, spans):
    if not spans:
        return '<p class="muted">해당 누락 없음</p>'
    result = []
    for span in spans:
        lo, hi = span[0], span[-1]+1
        context = html.escape(ref[max(0, lo-18):lo]) + '<mark>' + html.escape(visible(ref[lo:hi])) + '</mark>' + html.escape(ref[hi:hi+18])
        result.append(f'<li><b>{len(span)}자</b> <code>{html.escape(visible(ref[lo:hi]))}</code><p>{context}</p></li>')
    return '<ol>'+''.join(result)+'</ol>'


def card(kind, row):
    ref = row['ref_norm']
    before, bs = alignment(ref, row['before']['hyp_norm'])
    after, ats = alignment(ref, row['after']['hyp_norm'])
    assert before.substitutions+before.deletions+before.insertions == row['before']['char_edits']
    assert after.substitutions+after.deletions+after.insertions == row['after']['char_edits']
    pre = runs([i for i, state in enumerate(bs) if state == 'delete'])
    new = runs([i for i, state in enumerate(ats) if state == 'delete' and bs[i] == 'equal'])
    after_all = runs([i for i, state in enumerate(ats) if state == 'delete'])
    label = '넓게' if kind == 'wide' else '발화만'
    delta = row['after']['char_edits']-row['before']['char_edits']
    default = ' open' if kind == 'wide' and row['id'] == 'c0001' else ''
    parts = [f'<details class="case" data-condition="{kind}" data-id="{html.escape(row["id"])}" data-new="{int(bool(new))}"{default}>',
             f'<summary>{label} · {html.escape(row["id"])} — 오류 {row["before"]["char_edits"]} → {row["after"]["char_edits"]} ({delta:+d}), 누락 {before.deletions} → {after.deletions}</summary>',
             '<div class="inside"><h3>실제 정답과 결과 — 평가에 사용한 정규화 문자열</h3><div class="three">']
    for name, text in [('정답', ref), ('STT · LLM 처리 전', row['before']['hyp_norm']), ('LLM 교정 후', row['after']['hyp_norm'])]:
        parts.append(f'<section><h4>{name}</h4><p class="transcript">{html.escape(text)}</p></section>')
    parts.extend(['</div><div class="two"><section><h3>① LLM 처리 전부터 누락된 부분</h3>',
                  missing_list(ref, pre), '</section><section><h3>② LLM 후 새로 누락된 부분</h3><p class="muted">전에는 정답과 일치했고, 후에는 삭제로 판정된 위치만 표시합니다.</p>',
                  missing_list(ref, new), '</section></div><details><summary>LLM 후 전체 누락 목록</summary>',
                  missing_list(ref, after_all), '</details><details><summary>정규화 전 원문 및 실제 교정 구간</summary>'])
    for name, text in [('정답 원문', row['ref_raw']), ('STT 출력 원문', row['stt_text']), ('LLM 출력 원문', row['corrected_text'])]:
        parts.append(f'<h4>{name}</h4><p class="transcript">{html.escape(text)}</p>')
    for change in row['changes']:
        parts.append(f'<h4>{html.escape(change["segment_id"])} · 실제 교정 입력 → 출력</h4><div class="two"><p class="transcript">{html.escape(change["before"])}</p><p class="transcript">{html.escape(change["after"])}</p></div>')
    parts.append('</details></div></details>')
    return ''.join(parts)


def main():
    records = {}
    for kind in ['wide', 'utterance']:
        records[kind] = [json.loads(x) for x in (ROOT / f'results/raw_{kind}.jsonl').read_text(encoding='utf-8').splitlines() if x]
    cards = []
    for kind, rows in records.items():
        rows.sort(key=lambda r: (r['id'] != 'c0001', -(r['after']['char_edits']-r['before']['char_edits']), r['id']))
        cards.extend(card(kind, row) for row in rows)
    document = '''<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'none'; img-src 'none'; form-action 'none'; base-uri 'none'">
<title>실제 평가 오류 — PC 내 확인용</title><style>
*{box-sizing:border-box}body{margin:0;background:#f4f7f6;color:#182f2c;font:16px/1.7 'Malgun Gothic',sans-serif}main{max-width:1450px;margin:auto;padding:28px}h1{font-size:28px}h3{font-size:18px}h4{margin:0 0 10px}header,.controls{padding:18px;background:#e6efec;border-radius:12px;margin-bottom:20px}.muted{color:#526963;font-size:14px}.controls{display:flex;gap:15px;flex-wrap:wrap;align-items:center}select,input{font:inherit;padding:6px}.case{background:white;margin:12px 0;border:1px solid #ccd8d4;border-radius:8px}.case>summary{padding:16px;cursor:pointer;font-weight:bold}.inside{padding:0 18px 22px}.three,.two{display:grid;gap:16px}.three{grid-template-columns:repeat(3,minmax(0,1fr))}.two{grid-template-columns:repeat(2,minmax(0,1fr))}section{background:#f8faf9;border:1px solid #dee6e3;padding:15px;border-radius:6px}.transcript{white-space:pre-wrap;overflow-wrap:anywhere;margin:0 0 15px}mark{background:#ffe0b5;color:#702e00;padding:1px 3px}code{font:inherit;background:#fee7d0;padding:3px 6px}li{margin-bottom:15px}li p{margin:5px 0}details details{margin-top:16px}details details>summary{cursor:pointer;font-weight:bold}footer{font-size:13px;margin-top:30px}[hidden]{display:none!important}@media(max-width:900px){.three,.two{grid-template-columns:1fr}}
</style></head><body><main><h1>실제 평가 오류 비교</h1>
<header><b>기존 실제 평가 결과를 그대로 비교합니다.</b><p>먼저 열린 <b>넓게 · c0001</b>에서 정답 → STT → LLM 결과와 아래의 두 누락 목록을 비교하세요. 다른 샘플도 펼쳐 볼 수 있습니다.</p>
<p class="muted">원문이 포함된 PC 내 확인용 파일입니다. 발표·Git·클라우드 공유용 자료와 분리했습니다. 이 보고서는 네트워크 요청을 하지 않습니다.</p>
<p class="muted">누락은 정답과 출력의 최소 편집거리 정렬에서 삭제로 판정된 글자입니다. 자연스러운 문장 여부와 다릅니다. 대응 위치가 애매할 수 있으며 음성 재청취로 확인한 것은 아닙니다. 누락 표시 안의 ·는 공백 1개입니다.</p></header>
<div class="controls"><label>조건 <select id="condition"><option value="wide">넓게</option><option value="utterance">발화만</option><option value="all">둘 다</option></select></label>
<label>샘플 ID <input id="sample" placeholder="예: c0001"></label><label><input type="checkbox" id="onlyNew"> LLM 후 새 누락이 있는 샘플만</label><span id="count"></span></div>
''' + ''.join(cards) + '''<footer>본 결과는 한국지능정보사회진흥원(NIA) AI 허브의 「방송콘텐츠 대화체 음성인식 데이터」를 활용함. 기존 wide/utterance 각 46개 결과 사용.</footer></main><script>
function filter(){let count=0;const kind=document.getElementById('condition').value;const id=document.getElementById('sample').value.trim().toLowerCase();const only=document.getElementById('onlyNew').checked;document.querySelectorAll('.case').forEach(x=>{const show=(kind==='all'||x.dataset.condition===kind)&&x.dataset.id.includes(id)&&(!only||x.dataset.new==='1');x.hidden=!show;if(show)count++});document.getElementById('count').textContent=count+'개 표시'}
document.querySelectorAll('.controls input,.controls select').forEach(x=>x.addEventListener('input',filter));filter();
</script></body></html>'''
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / 'actual_error_report.html'
    path.write_text(document, encoding='utf-8')
    # Counts and a path only; never print document contents.
    assert len(cards) == 92
    assert document.count('class="case"') == 92
    print(json.dumps({'report': str(path), 'cases': len(cards), 'source_text_printed': False}, ensure_ascii=False))


if __name__ == '__main__':
    main()
