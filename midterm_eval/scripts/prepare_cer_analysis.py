"""Recompute CER decomposition locally; export counts only, never transcripts."""
import collections
import json
from pathlib import Path
import jiwer

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'results/runs/cer_analysis'
OUT.mkdir(parents=True,exist_ok=True)
cells={'A1':'CER 계산과 오류 분석','A2':'항목','B2':'넓게','C2':'발화만','D2':'산식·해석'}
numbers={}
labels={3:'평가 클립 수',4:'정답 글자 수 (공백 포함)',5:'교정 전 글자 오류 수',6:'교정 후 글자 오류 수',
7:'교정 전 CER',8:'교정 후 CER',9:'전체 글자 오류 증감',11:'개선 샘플 수',12:'동일 샘플 수',13:'악화 샘플 수',
15:'개선 샘플에서 줄어든 오류 수',16:'악화 샘플에서 늘어난 오류 수',17:'오류 증감 (악화−개선)',
19:'대체 오류 (전)',20:'대체 오류 (후)',21:'대체 오류 증감',23:'삭제·누락 오류 (전)',24:'삭제·누락 오류 (후)',25:'삭제·누락 오류 증감',
27:'삽입 오류 (전)',28:'삽입 오류 (후)',29:'삽입 오류 증감',31:'전 오류 수 분해 대조 (0이면 일치)',32:'후 오류 수 분해 대조 (0이면 일치)',
34:'c0001 정답 글자 수',35:'c0001 오류 수 (전)',36:'c0001 오류 수 (후)',37:'c0001 오류 증감',
38:'c0001 출력 글자 수 (전)',39:'c0001 출력 글자 수 (후)',40:'c0001 출력 길이 증감',41:'c0001 누락 오류 (전)',42:'c0001 누락 오류 (후)',43:'c0001 누락 오류 증감',
45:'채점 용어 수',46:'전문용어 적중 수 (전)',47:'전문용어 적중 수 (후)',48:'전문용어 적중률 (전)',49:'전문용어 적중률 (후)',
51:'정답 글자 수 (공백 제외)',52:'공백 제외 오류 수 (전)',53:'공백 제외 오류 수 (후)',54:'공백 제외 CER (전)',55:'공백 제외 CER (후)',
59:'공백 삭제 오류 (전)',60:'공백 삭제 오류 (후)',61:'공백 삽입 오류 (전)',62:'공백 삽입 오류 (후)',63:'공백 포함 대체 오류 (전)',64:'공백 포함 대체 오류 (후)',65:'공백 관련 오류 합계 (전)',66:'공백 관련 오류 합계 (후)',67:'전체 오류 중 공백 관련 비중 (전)',68:'전체 오류 중 공백 관련 비중 (후)',69:'공백 관련 오류 증감'}
for r,label in labels.items():cells[f'A{r}']=label
cells['D4']='공백을 포함한 정규화 문자열. 모든 클립을 합산하며 클립별 CER의 단순 평균이 아님.'
cells['D7']='(대체+삭제+삽입) / 정답 글자 수. 낮을수록 좋음.'
cells['D9']='교정 후 오류−교정 전 오류. 양수는 악화.'
cells['D25']='정답과 출력의 최소 편집거리 정렬에서 삭제로 분류된 글자 수의 변화.'
cells['D34']='전체 결과 중 누락 증가 사례. 샘플을 제외하지 않았으며 원문은 공유하지 않음.'
cells['D45']='용어 입력을 주지 않은 기본 교정 평가. 용어 적중률은 CER과 다른 지표.'
cells['A57']='추가 분석 출처'
cells['D57']='기존 로컬 raw_wide/utterance.jsonl의 정규화 출력과 정답을 jiwer로 재정렬. run_eval.py와 같은 규칙. 전사 원문 없이 집계값만 보관.'
cells['A58']='공백 관련 오류와 CER 해석'
cells['D58']='B열 넓게 / C열 발화만. 조사·추임새 비중은 아직 미확정. 글자 일치와 의미 보존·가독성을 구분해 해석.'
cells['D63']='대체 정렬에서 정답 또는 출력 글자가 공백인 위치. 순수 공백 삽입·삭제와 구분.'
cells['D67']='공백 관련 편집 수 / 전체 글자 오류 수. 공백 제외 CER와의 차이를 뺀 값이 아님.'
cells['D69']='최소 편집거리 정렬 기준. CER 증감만으로 의미 손실을 확정하지 않음. 어·음 등은 제거하나 그·저·이제·네는 정규화에 유지.'

for kind,col,suffix,sheet in [('wide','B','','샘플별 결과'),('utterance','C','_utt','샘플별 결과(발화만)')]:
 rows=[json.loads(x) for x in (ROOT/f'results/raw_{kind}.jsonl').read_text(encoding='utf-8').splitlines() if x]
 totals={p:collections.Counter() for p in ['before','after']}
 alignments={}
 for row in rows:
  for p in totals:
   o=jiwer.process_characters(row['ref_norm'],row[p]['hyp_norm'])
   assert o.substitutions+o.deletions+o.insertions==row[p]['char_edits']
   totals[p].update(sub=o.substitutions,delete=o.deletions,insert=o.insertions,errors=row[p]['char_edits'],ref=row[p]['char_ref'],terms=row[p]['term_hits'],ns_ref=row[p]['nospace_ref'],ns_errors=row[p]['nospace_edits'])
   for chunk in o.alignments[0]:
    rr=row['ref_norm'][chunk.ref_start_idx:chunk.ref_end_idx]
    hh=row[p]['hyp_norm'][chunk.hyp_start_idx:chunk.hyp_end_idx]
    if chunk.type=='delete':totals[p]['space_delete']+=sum(c.isspace() for c in rr)
    elif chunk.type=='insert':totals[p]['space_insert']+=sum(c.isspace() for c in hh)
    elif chunk.type=='substitute':
     assert len(rr)==len(hh)
     totals[p]['space_sub']+=sum(x.isspace() or y.isspace() for x,y in zip(rr,hh))
   if row['id']=='c0001':alignments[p]=o
 b,a=totals['before'],totals['after']
 delta=[r['after']['char_edits']-r['before']['char_edits'] for r in rows]
 verdict=collections.Counter(r['verdict'] for r in rows)
 case=next(r for r in rows if r['id']=='c0001')
 values={3:len(rows),4:b['ref'],5:b['errors'],6:a['errors'],7:b['errors']/b['ref'],8:a['errors']/a['ref'],9:a['errors']-b['errors'],
 11:verdict['improved'],12:verdict['same'],13:verdict['worse'],15:-sum(x for x in delta if x<0),16:sum(x for x in delta if x>0),17:sum(delta),
 19:b['sub'],20:a['sub'],21:a['sub']-b['sub'],23:b['delete'],24:a['delete'],25:a['delete']-b['delete'],27:b['insert'],28:a['insert'],29:a['insert']-b['insert'],31:0,32:0,
 34:case['before']['char_ref'],35:case['before']['char_edits'],36:case['after']['char_edits'],37:case['after']['char_edits']-case['before']['char_edits'],38:len(case['before']['hyp_norm']),39:len(case['after']['hyp_norm']),40:len(case['after']['hyp_norm'])-len(case['before']['hyp_norm']),41:alignments['before'].deletions,42:alignments['after'].deletions,43:alignments['after'].deletions-alignments['before'].deletions,
 45:sum(r['term_total'] for r in rows),46:b['terms'],47:a['terms'],48:b['terms']/sum(r['term_total'] for r in rows),49:a['terms']/sum(r['term_total'] for r in rows),51:b['ns_ref'],52:b['ns_errors'],53:a['ns_errors'],54:b['ns_errors']/b['ns_ref'],55:a['ns_errors']/a['ns_ref'],
 59:b['space_delete'],60:a['space_delete'],61:b['space_insert'],62:a['space_insert'],63:b['space_sub'],64:a['space_sub']}
 values[65]=values[59]+values[61]+values[63];values[66]=values[60]+values[62]+values[64]
 values[67]=values[65]/b['errors'];values[68]=values[66]/a['errors'];values[69]=values[66]-values[65]
 for r,v in values.items():cells[f'{col}{r}']=v
 for r,src in [(4,'S'),(5,'T'),(6,'U'),(51,'AC'),(52,'AD'),(53,'AE')]:
  cells[f'{col}{r}']=f"=SUM('{sheet}'!{src}2:{src}47)"
 for r,f in {7:'5/4',8:'6/4',9:'6-5',17:'16-15',21:'20-19',25:'24-23',29:'28-27',31:'5-19-23-27',32:'6-20-24-28',37:'36-35',40:'39-38',43:'42-41',48:'46/45',49:'47/45',54:'52/51',55:'53/51',65:'59+61+63',66:'60+62+64',67:'65/5',68:'66/6',69:'66-65'}.items():
  import re
  cells[f'{col}{r}']='='+re.sub(r'\d+',lambda m:col+m[0],f)
 keys={3:'cer_samples',4:'cer_ref_chars',5:'cer_errors_before',6:'cer_errors_after',9:'cer_net_errors',11:'cer_improved_count',12:'cer_same_count',13:'cer_worse_count',15:'cer_removed',16:'cer_added',19:'cer_sub_before',20:'cer_sub_after',21:'cer_sub_delta',23:'cer_delete_before',24:'cer_delete_after',25:'cer_delete_delta',27:'cer_insert_before',28:'cer_insert_after',29:'cer_insert_delta',34:'cer_case_ref',35:'cer_case_errors_before',36:'cer_case_errors_after',37:'cer_case_delta',38:'cer_case_output_before',39:'cer_case_output_after',41:'cer_case_delete_before',42:'cer_case_delete_after',45:'cer_term_total',46:'cer_term_hits_before',47:'cer_term_hits_after',54:'cer_ns_before_precise',55:'cer_ns_after_precise'}
 keys.update({59:'cer_space_delete_before',60:'cer_space_delete_after',61:'cer_space_insert_before',62:'cer_space_insert_after',63:'cer_space_sub_before',64:'cer_space_sub_after',65:'cer_space_errors_before',66:'cer_space_errors_after',67:'cer_space_share_before',68:'cer_space_share_after',69:'cer_space_errors_delta'})
 for r,key in keys.items():
  v=values[r];display=f'{v*100:.2f}%' if r in (54,55) else f'{v*100:.1f}%' if r in (67,68) else f'{v:,}'
  numbers[key+suffix]={'value':v,'display':display,'ref':f'CER 분석!{col}{r}','label':labels[r]+' ('+kind+')'}
 print(kind,'CER decomposition verified:',dict(b),'->',dict(a))

(OUT/'sheet_plan.json').write_text(json.dumps(cells,ensure_ascii=False,indent=2),encoding='utf-8')
(ROOT/'deliverables/cer_statistics.json').write_text(json.dumps(numbers,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
