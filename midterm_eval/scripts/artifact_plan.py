"""Read-only extraction of measured data and the existing workbook template."""
import sys,json,re
from pathlib import Path
from openpyxl import load_workbook
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT/'scripts'))
import build_results as b
raw=b.load_raw(ROOT/'results/raw_wide.jsonl'); utt=b.load_raw(ROOT/'results/raw_utterance.jsonl')
template=ROOT/'results/runs/artifacts/template.xlsx'
wb=load_workbook(template if template.exists() else ROOT/'deliverables/results_share.xlsx')
plan={s.title:{c.coordinate:c.value for row in s for c in row if c.value is not None} for s in wb}
for sheet,data in [(b.S_SAMPLES,raw),(b.S_SAMPLES_UTT,utt)]:
    cells=plan[sheet]
    cells.clear()
    for j,(h,f,fmt) in enumerate(b.SAMPLE_COLS,1):
        col=b.get_column_letter(j);cells[col+'1']=h
        for i,d in enumerate(data,2):cells[col+str(i)]=f.format(r=i) if isinstance(f,str) else f(d)
segments=[]
for d in raw:
    for k,dur in enumerate(d['review_durations'],1):segments.append([d['id'],k,dur])
cs=plan[b.S_SEGS]
for r,vals in enumerate(segments,2):
    for j,v in enumerate(vals,1):cs[b.get_column_letter(j)+str(r)]=v
    for j in range(7):
        pr=27+j;inc=f"'비용 분석'!$D${pr}";mn=f"'비용 분석'!$E${pr}"
        cs[b.get_column_letter(4+j)+str(r)]=f'=IF({inc}="","",MAX({mn},ROUNDUP(C{r}/{inc},0)*{inc}))'
for sheet,cells in plan.items():
    for key,v in list(cells.items()):
        if not isinstance(v,str) or not v.startswith('='):continue
        for name,last in [(b.S_SAMPLES,47),(b.S_SAMPLES_UTT,47),(b.S_SEGS,len(segments)+1)]:
            v=re.sub(re.escape("'"+name+"'!")+r'\$?([A-Z]+):\$?\1',lambda m:"'"+name+"'!$"+m[1]+'$2:$'+m[1]+'$'+str(last),v)
        v=re.sub(r"(?<!')환경·가정·출처!", "'환경·가정·출처'!", v)
        cells[key]=v
sm=plan[b.S_SUM];sm['C8']='=C7-C6'
sm['A2']='조건별 46개 · 기본 지시문 · 교정용 용어 목록 없음 · 정답 용어는 채점에만 사용'
sm['C23']="='환경·가정·출처'!C16";sm['C24']="='환경·가정·출처'!C17"
sm['E28']='교정 중 장치 전체 GPU 사용량 (LLM만의 메모리가 아님)'
sm['E38']='서로 다른 모델·평가 구성이므로 직접 우열 비교 불가'
for k in list(sm):
    if int(re.sub('[A-Z]','',k))>=42:del sm[k]
sm['A40']='교정 실패 구간 수';sm['B40']="=SUM('샘플별 결과'!R2:R47)";sm['C40']="=SUM('샘플별 결과(발화만)'!R2:R47)";sm['E40']='실패 구간은 STT 출력 유지, 제외·재측정하지 않음'
sm['A41']='순수 처리 시간(초)';sm['B41']="=SUM('샘플별 결과'!G2:G47)";sm['C41']="=SUM('샘플별 결과(발화만)'!G2:G47)"
r=42
for title,column,values in [('잡음 조건별 CER','AM',sorted({d['environment'] for d in raw})),('도메인별 CER','B',sorted({d['domain'] for d in raw}))]:
    sm[f'A{r}']=title;r+=1
    for j,h in enumerate(['조건','샘플 수','CER 전','CER 후'],1):sm[b.get_column_letter(j)+str(r)]=h
    r+=1
    ref=lambda col:f"'샘플별 결과'!${col}$2:${col}$47"
    for v in values:
        sm[f'A{r}']=v;sm[f'B{r}']=f'=COUNTIF({ref(column)},A{r})'
        for j,col in [('C','T'),('D','U')]:sm[j+str(r)]=f'=IFERROR(SUMIFS({ref(col)},{ref(column)},A{r})/SUMIFS({ref("S")},{ref(column)},A{r}),"TBD")'
        r+=1
    r+=1
sm[f'A{r}']=b.ATTRIBUTION
cost=plan[b.S_COST];cost['B13']=250
cost['D6']='비용 시나리오 입력값 1,340원/USD (현재 환율 실측 아님)'
cost['D7']='전기요금 시나리오 가정 · 실제 고지서 단가로 수정 가능'
cost['D8']='전기요금 시나리오 가정';cost['D9']='전기요금 시나리오 가정'
cost['D13']='PC 전체 평균 250W 가정 · 전력계 실측 아님 · 파워 정격 600W와 구분 · 수정 가능'
for rr in (31,32):
    cost[f'J{rr}']='공식 페이지 확인 (분당 추정치)'
    cost[f'K{rr}']='https://developers.openai.com/api/docs/pricing'
cost['M32']='토큰 과금의 분당 추정 $0.003. 구간별 비용의 초 단위 과금은 시나리오 가정'
cost['A39']='클라우드 전체 전송 (조사 업체 중 최저가)'
cost['B39']='=MIN(F27,F31,F32)'
cost['D39']='=1-B39/$B$38'
cost['A36']='방식 비교 (공식 확인 단가 최저: Google·OpenAI만; 미확인 업체 제외)'
cases=plan[b.S_CASES]
for k in list(cases):
    if int(re.sub('[A-Z]','',k))>=3:del cases[k]
delta=lambda d:d['after']['char_edits']-d['before']['char_edits']
groups=[('개선',sorted([d for d in raw if delta(d)<0],key=lambda d:(delta(d),d['id']))[:5]),('악화',sorted([d for d in raw if delta(d)>0],key=lambda d:(-delta(d),d['id']))[:5])]
private_cases={};r=3
for label,items in groups:
    for d in items:
        vals=[label,d['id'],f"{d['before']['char_edits']}→{d['after']['char_edits']}",d['before']['cer'],d['after']['cer']]
        for j,v in enumerate(vals,1):cases[b.get_column_letter(j)+str(r)]=v
        for j in range(6,10):cases[b.get_column_letter(j)+str(r)]='(공유용: 원문 생략)'
        for col,v in zip('FGHI',[d['ref_raw'],d['stt_text'],d['corrected_text'],'\n'.join(f"{c['before']} → {c['after']}" for c in d['changes'])]):private_cases[col+str(r)]=v
        r+=1
envcells=plan[b.S_ENV];envcells['B2']='넓게';envcells['C2']='발화만'
for col,condition in [('B','wide'),('C','utterance')]:
    env=json.loads((ROOT/f'results/env_{condition}.json').read_text(encoding='utf8'))
    env.update(cores=f"{env.get('cpu_cores_logical')}/{env.get('cpu_cores_physical')}",libs=f"{env.get('torch')} / {env.get('transformers')}",stt_cfg=f"{env.get('stt_device')}, {env.get('stt_dtype')}, beam {env.get('stt_beam')}, threads {env.get('stt_threads')}",llm_runtime=json.dumps(env.get('llm_runtime'),ensure_ascii=False))
    for rr,(_,key) in enumerate(b.ENV_KEYS,3):envcells[col+str(rr)]=env.get(key) if env.get(key) is not None else '없음'
envcells['A21']='측정 코드 추가 수정';envcells['B21']='run_eval.py 용어 목록과 채점용 정답 용어 분리 (미커밋 수정 포함)';envcells['C21']='같은 수정 적용'
envcells['A22']='파워서플라이 정격 (사용자 제공)';envcells['B22']='600W · 실제 소비전력 측정값 아님';envcells['C22']='전기요금에는 250W 시나리오 사용'
envcells['C37']='공식 가격 페이지 재확인: transcribe $0.006/분, mini $0.003/분 (토큰 기반 추정치)'
envcells['B37']='https://developers.openai.com/api/docs/pricing'
envcells['C42']='비용 시나리오 환율 1,340원/USD 가정 · 현재 시세 주장 아님'
envcells['C43']='전기요금 구성은 시나리오 입력값 · 실제 고지서 단가로 수정 가능'
envcells['C44']='연료비조정단가 5원/kWh는 시나리오 가정'
envcells['A47']='단가 확인 수준과 가정을 구분. 클라우드 API 직접 호출·전력 실측 없음. 환율·전기요금은 비용 시나리오 입력값.'
private={}
for sheet,data in [(b.S_SAMPLES,raw),(b.S_SAMPLES_UTT,utt)]:
    private[sheet]={}
    for j,(h,f,_) in enumerate(b.TEXT_COLS,43):
        c=b.get_column_letter(j);private[sheet][c+'1']=h
        for rr,d in enumerate(data,2):private[sheet][c+str(rr)]=f(d)
private[b.S_CASES]=private_cases
out={'sheets':plan,'private':private,'formats':[x[2] for x in b.SAMPLE_COLS],'segmentCount':len(segments),'attribution':b.ATTRIBUTION}
(ROOT/'results/runs/artifacts/plan.json').write_text(json.dumps(out,ensure_ascii=False),encoding='utf8')
print('Extracted 46 + 46 measured rows; segments',len(segments),'; transcript text kept only in local files.')
