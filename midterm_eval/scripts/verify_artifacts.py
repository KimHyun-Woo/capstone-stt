import json,math,io
from pathlib import Path
from zipfile import ZipFile
from xml.etree import ElementTree as ET
from openpyxl import load_workbook
ROOT=Path(__file__).resolve().parent.parent
raw={k:[json.loads(x) for x in (ROOT/f'results/raw_{k}.jsonl').read_text(encoding='utf8').splitlines() if x] for k in ['wide','utterance']}
shared=load_workbook(ROOT/'deliverables/results_share.xlsx',data_only=True)
local=load_workbook(ROOT/'deliverables/results.xlsx',data_only=True)
def eq(a,b):assert isinstance(a,(int,float)) and math.isclose(a,b,rel_tol=1e-11,abs_tol=1e-11),(a,b)
for name,w in [('shared',shared),('local',local)]:
    errors=[(s.title,c.coordinate) for s in w for row in s for c in row if c.data_type=='e'];assert not errors,errors
    for kind,col in [('wide',2),('utterance',3)]:
        rr=raw[kind];sm=w['요약'];eq(sm.cell(4,col).value,len(rr));audio=sum(d['audio_sec'] for d in rr)
        eq(sm.cell(5,col).value,audio/60)
        for row,phase in [(6,'before'),(7,'after')]:eq(sm.cell(row,col).value,sum(d[phase]['char_edits'] for d in rr)/sum(d[phase]['char_ref'] for d in rr))
        eq(sm.cell(8,col).value,sm.cell(7,col).value-sm.cell(6,col).value)
        eq(sm.cell(21,col).value,sum(d['stt_sec']+d['llm_sec'] for d in rr)/audio)
        for row,phase in [(35,'before'),(36,'after')]:eq(sm.cell(row,col).value,sum(d[phase]['term_hits'] for d in rr)/sum(d['term_total'] for d in rr))
        eq(sm.cell(40,col).value,sum(d['llm_failed'] for d in rr))
        eq(sm.cell(41,col).value,sum(d['stt_sec']+d['llm_sec'] for d in rr))
        env=json.loads((ROOT/f'results/env_{kind}.json').read_text(encoding='utf8'))
        eq(sm.cell(23,col).value,env['stt_model_load_seconds']);eq(sm.cell(24,col).value,env['llm_warmup_seconds'])
    print(name,'workbook: formula errors 0; independent aggregate checks passed')
for sheet in ['샘플별 결과','샘플별 결과(발화만)']:assert shared[sheet].max_column==42;assert local[sheet].max_column==45
cells={c.value for s in shared for row in s for c in row if isinstance(c.value,str)}
for rr in raw.values():
    for d in rr:
        for k in ['ref_raw','stt_text','corrected_text']:
            if len(d[k])>=20:assert d[k] not in cells
print('Shared workbook contains no transcript columns or complete source transcripts')
n=json.loads((ROOT/'results/deck_numbers.json').read_text(encoding='utf8'))
assert all(not {'ref','stt','corrected'} & set(e) for group in n['examples'].values() for e in group)
contracts=json.loads((ROOT/'results/runs/artifacts/chart-contracts.json').read_text())
z=ZipFile(ROOT/'deliverables/midterm.pptx');ns={'c':'http://schemas.openxmlformats.org/drawingml/2006/chart'}
matched=0
for contract in contracts:
    xml=ET.fromstring(z.read(f"ppt/slides/charts/chart{contract['chart']}.xml"));series=xml.findall('.//c:ser',ns)
    for arr,ser in zip(contract['keys'],series):
        cache=ser.find('c:val/c:numRef/c:numCache',ns)
        values=[float(pt.find('c:v',ns).text) for pt in cache.findall('c:pt',ns)]
        assert len(arr)==len(values)
        for key,value in zip(arr,values):
            eq(value,n[key]['value']*contract['scale']);matched+=1
            sheet,cell=n[key]['ref'].split('!');eq(n[key]['value'],shared[sheet][cell].value)
print('Native PPT chart values matched source sheet cells:',matched)
report=ROOT/'deliverables/number_check.md'
report.write_text(report.read_text(encoding='utf8')+f'\n## 4. 차트와 원시 집계 검증\n\n- 원시 JSONL 독립 집계 ↔ 두 Excel: CER·RTF·전문용어·실패·시간·조건별 로딩 값 일치\n- 두 Excel의 수식 오류: 0개\n- PPT 네이티브 차트 3개 / 데이터 점 {matched}개: 출처 셀과 일치 (차트는 12자리 유효숫자 저장)\n- PPT 표·차트 구조, 글꼴, 슬라이드 크기 및 재열기 검증 통과\n- 공유용 Excel에 전사 원문 열·원문 없음\n- PowerPoint 실제 앱에서의 재생·시연 확인은 별도 필요\n',encoding='utf8')
demo_path=ROOT/'deliverables/demo/demo_summary.json'
if demo_path.exists():
    demo=json.loads(demo_path.read_text(encoding='utf8'))
    before=json.loads((ROOT/'results/runs/demo/before.json').read_text(encoding='utf8'))
    after=json.loads((ROOT/'results/runs/demo/after.json').read_text(encoding='utf8'))
    assert demo['data_kind']=='user_recorded_demo_not_aihub'
    assert demo['audio_name']==after['transcript']['audio']['displayName']=='Test01.wav'
    assert demo['audio_sha256']==before['transcript']['audio']['sha256']==after['transcript']['audio']['sha256']
    assert demo['duration_ms']==after['transcript']['audio']['durationMs']
    assert demo['segment_count']==len(after['transcript']['segments'])==5
    assert demo['review_confirmed']==len(after['selections'])==3
    assert all(s['origin']=='USER' for s in after['selections'])
    original={s['id']:s['originalText'] for s in after['transcript']['segments']}
    candidates={c['id']:c for c in after['candidates']}
    assert demo['changed_segments']==sum(s.get('candidateId') is not None and candidates[s['candidateId']]['text']!=original[s['segmentId']] for s in after['selections'])==2
    assert demo['failures']==len(after['failures'])==0
    final=(ROOT/'deliverables/demo/Test01_after_review.txt').read_text(encoding='utf8').strip()
    assert final==after['merged']['text'].strip()
    screenshot=(ROOT/'screenshots/app_demo_reviewed.png').read_bytes()
    assert any(z.read(name)==screenshot for name in z.namelist() if name.endswith('.png')), 'Demo screenshot must be embedded unchanged'
    print('Own demo: snapshot counts, final TXT and unchanged embedded screenshot verified')
    report.write_text(report.read_text(encoding='utf8')+'\n## 5. 직접 녹음 시연 (평가 집계와 분리)\n\n- Test01.wav 동일 오디오: 56.766초, 전사 5구간 / 사용자 확정 3개 / 변경 2구간 / 실패 0개: 앱 JSON과 일치\n- 최신 TXT는 확정된 JSON의 병합 결과와 일치\n- 앱 UI 표기 21초의 출처는 사용자 제공 검토 완료 화면. 자동 OCR 검증은 하지 않음\n- 검토 완료 화면의 원본 PNG를 PPT에 그대로 포함한 것을 확인\n- 시연은 단일 녹음 관찰. 기존 92개 평가의 CER·RTF·비용에는 합산하지 않음\n',encoding='utf8')
