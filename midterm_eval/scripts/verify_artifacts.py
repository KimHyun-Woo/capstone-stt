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
cer_path=ROOT/'deliverables/cer_statistics.json'
if cer_path.exists():
    for key,item in json.loads(cer_path.read_text(encoding='utf8')).items():
        sheet,cell=item['ref'].split('!');eq(item['value'],shared[sheet][cell].value)
    assert shared['CER 분석']['B17'].value==shared['CER 분석']['B9'].value==25
    assert shared['CER 분석']['B31'].value==shared['CER 분석']['B32'].value==0
    print('CER decomposition: new statistics matched worksheet sources and totals')
for sheet in ['샘플별 결과','샘플별 결과(발화만)']:assert shared[sheet].max_column==42;assert local[sheet].max_column==45
cells={c.value for s in shared for row in s for c in row if isinstance(c.value,str)}
for rr in raw.values():
    for d in rr:
        for k in ['ref_raw','stt_text','corrected_text']:
            if len(d[k])>=20:assert d[k] not in cells
print('Shared workbook contains no transcript columns or complete source transcripts')
n=json.loads((ROOT/'results/deck_numbers.json').read_text(encoding='utf8'))
assert all(not {'ref','stt','corrected'} & set(e) for group in n['examples'].values() for e in group)
deck=ROOT/'deliverables/midterm_CER_revised.pptx'
if not deck.exists():deck=ROOT/'deliverables/midterm_CER.pptx'
if not deck.exists():deck=ROOT/'deliverables/midterm.pptx'
z=ZipFile(deck);ns={'c':'http://schemas.openxmlformats.org/drawingml/2006/chart'}
native_charts=[name for name in z.namelist() if name.startswith('ppt/') and '/charts/chart' in name and name.endswith('.xml')]
contracts=json.loads((ROOT/'results/runs/artifacts/chart-contracts.json').read_text()) if native_charts else []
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
if native_charts:
    print('Native PPT chart values matched source sheet cells:',matched)
    chart_report=f'- PPT 네이티브 차트 {len(native_charts)}개 / 데이터 점 {matched}개: 출처 셀과 일치 (차트는 12자리 유효숫자 저장)'
else:
    images=json.loads((ROOT/'results/runs/template_revision/chart-image-contracts.json').read_text())
    for chart in images:
        content=(ROOT/'charts'/chart['file']).read_bytes()
        assert any(z.read(name)==content for name in z.namelist() if name.endswith('.png')),chart['file']
    print('Template PNG charts embedded unchanged:',len(images))
    chart_report=f'- 템플릿이 지정한 PNG 차트 {len(images)}개: 원본 차트 이미지가 PPT에 그대로 포함됨 (표는 수정 가능, 차트는 PNG)'
    from pptx import Presentation
    import re
    talk=json.loads((ROOT/'deliverables/presentation_plan.json').read_text(encoding='utf8'))
    prs=Presentation(deck)
    assert len(prs.slides)==talk['slide_count']==9
    assert sum(s['seconds'] for s in talk['slides'])==talk['target_seconds']==600
    normalize=lambda text:re.sub(r'\s+',' ',text).strip()
    for slide,script in zip(prs.slides,talk['slides']):
        assert normalize(script['script']) in normalize(slide.notes_slide.notes_text_frame.text)
    progress_table=next(s.table for s in prs.slides[1].shapes if s.has_table)
    assert [c.text for c in progress_table.rows[0].cells]==['파트','계획 (프로포절)','완료','진행 중','미착수']
    geometry=json.loads((ROOT/'results/runs/template_revision/template-geometry-check.json').read_text())
    assert geometry['movedElements']==0 and geometry['slideCount']==9
    print('Template talk: planned 600 seconds, embedded scripts match, five-column table preserved')
report=ROOT/'deliverables/number_check.md'
report.write_text(report.read_text(encoding='utf8')+f'\n## 4. 차트와 원시 집계 검증\n\n- 원시 JSONL 독립 집계 ↔ 두 Excel: CER·RTF·전문용어·실패·시간·조건별 로딩 값 일치\n- 두 Excel의 수식 오류: 0개\n{chart_report}\n- PPT 표·차트 구조, 글꼴, 슬라이드 크기 및 재열기 검증 통과\n- 공유용 Excel에 전사 원문 열·원문 없음\n- PowerPoint 실제 앱에서의 재생·발표 시간 확인은 별도 필요\n',encoding='utf8')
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
if not native_charts:
    report.write_text(report.read_text(encoding='utf8')+f'\n## 6. 템플릿과 발표 대본\n\n- 원본 9장 순서 및 5열 진행표 유지\n- 원본에서 유지한 요소 {geometry["preservedElements"]}개의 위치 변경 0개\n- 슬라이드별 목표 시간 배분 합계 600초. 실제 낭독 시간의 실측이 아님\n- 발표 계획 JSON의 대본과 PPT 발표자 메모 일치\n- 모든 슬라이드를 원본과 비교하며 렌더 이미지 검토\n',encoding='utf8')
if cer_path.exists():
    report.write_text(report.read_text(encoding='utf8')+'\n## 7. CER 계산·악화 분석 추가\n\n- 최신 PPT: `midterm_CER.pptx` (열려 있던 이전 파일은 유지)\n- 3장: CER 정의, 공백 포함과 동일 정규화\n- 4장: 전체 정답 19,076글자, 오류 2,189→2,214개, 샘플·용어 비율의 분모\n- 7장: 대체 485→481, 삭제 1,436→1,490, 삽입 268→243. 전·후·증감의 합계는 네이티브 표 산술 검증 통과\n- 개선 샘플 −36개 / 악화 샘플 +61개 / 전체 +25개. c0001 사례는 오류 43→74, 출력 371→328, 누락 17→56\n- 새 통계는 공유용 결과 시트의 CER 분석 셀과 일치. 기존 시트의 값·수식은 추가 전 사본과 대조하여 변경 없음 확인\n- 출력 축소·누락 증가는 관찰 결과이며 대상 선별 등의 기여도는 원인 가설로 구분\n',encoding='utf8')
    if 'cer_space_errors_before' in json.loads(cer_path.read_text(encoding='utf8')):
        eq(shared['CER 분석']['B65'].value,637)
        eq(shared['CER 분석']['B66'].value,648)
        eq(shared['CER 분석']['B67'].value,637/2189)
        eq(shared['CER 분석']['B68'].value,648/2214)
        slide7=' '.join(s.text_frame.text for s in prs.slides[6].shapes if s.has_text_frame)
        assert '조사·추임새 비중은 미확정' in slide7
        assert '내용 손실 발생' not in slide7
        updated=report.read_text(encoding='utf8').replace('`midterm_CER.pptx`',f'`{deck.name}`')
        updated+='\n## 8. CER 해석 수정\n\n- 공백 관련 오류 637→648개, 전체 오류 비중 29.1%→29.3%: 공유용 CER 분석 58–69행과 일치\n- 조사·어미·유지된 추임새 변화도 CER에 포함. 일부 간투어 제거 규칙 명시\n- 조사·추임새 비중은 미확정으로 표시. 자동 분류의 내용어 누락 우세 해석은 채택하지 않음\n- 글자 일치와 의미 보존·가독성을 구분하고 추가 평가 계획으로 제시\n'
        report.write_text(updated,encoding='utf8')
