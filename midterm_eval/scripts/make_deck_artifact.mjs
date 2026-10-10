import fs from 'node:fs/promises';
import crypto from 'node:crypto';
import path from 'node:path';
import os from 'node:os';
import {createRequire} from 'node:module';
import {fileURLToPath,pathToFileURL} from 'node:url';
const runtimeModules=process.env.RUNTIME_NODE_MODULES||path.join(os.homedir(),'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules');
const runtimeRequire=createRequire(path.join(runtimeModules,'artifact-builder.cjs'));
const {Presentation,PresentationFile,FileBlob}=await import(pathToFileURL(runtimeRequire.resolve('@oai/artifact-tool')).href);
const ROOT=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..').replaceAll('\\','/');
const WORK=ROOT+'/results/runs/artifacts';
const revision=Date.now();
const FINAL=WORK+'/final/midterm-'+revision+'.pptx';
const SKILL=process.env.PRESENTATION_SKILL_DIR||path.join(os.homedir(),'.codex/plugins/cache/openai-primary-runtime/presentations/26.1007.11041/skills/presentations');
const PY=process.env.RUNTIME_PYTHON||path.join(os.homedir(),'.cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe');
process.env.RUNTIME_NODE_MODULES=runtimeModules;
await fs.mkdir(WORK,{recursive:true});
try{await fs.access(WORK+'/template.pptx')}catch{await fs.copyFile(ROOT+'/deliverables/midterm.pptx',WORK+'/template.pptx');}
const N=JSON.parse(await fs.readFile(ROOT+'/results/deck_numbers.json','utf8'));
const d=k=>N[k].display,v=k=>N[k].value;
const C={dark:'#0E4D4A',green:'#0E7C6B',orange:'#E8833A',pale:'#EEF5F3',ink:'#1B2A2F',gray:'#8C8B86',blue:'#2A78D6'};
const p=Presentation.create({slideSize:{width:960,height:540}});p.theme.defaultFont='Malgun Gothic';
const contracts=[];const notes=[];
function text(s,t,x,y,w,h,size=18,color=C.ink,bold=false,align='left'){
 const z=s.shapes.add({geometry:'textbox',position:{left:x,top:y,width:w,height:h},fill:'none',line:{fill:'none',width:0}});
 z.text=t;z.text.style={typeface:'Malgun Gothic',fontSize:size,color,bold,alignment:align,verticalAlignment:'top',insets:0,autoFit:'none',wrap:'square'};return z;
}
function box(s,x,y,w,h,fill=C.pale){return s.shapes.add({geometry:'roundRect',position:{left:x,top:y,width:w,height:h},fill,line:{fill,width:0}});}
function slide(title,dark=false){const s=p.slides.add();s.background.fill=dark?C.dark:'#FFFFFF';if(title)text(s,title,48,27,864,80,30,dark?'#FFFFFF':C.dark,true);if(!dark){text(s,'캡스톤 5조 · 중간발표',48,508,400,20,11,C.gray);text(s,String(p.slides.items.length),875,508,35,20,11,C.gray,false,'right');}return s;}
function stat(s,x,y,w,value,label,color=C.green){box(s,x,y,w,100);text(s,value,x+16,y+14,w-32,44,32,color,true);text(s,label,x+16,y+66,w-32,28,14);}
function table(s,values,x,y,w,h,widths){const t=s.tables.add({rows:values.length,columns:values[0].length,left:x,top:y,width:w,height:h,columnWidths:widths,values});t.borders.assign({fill:'#D9E1E0',width:1,style:'solid'});t.cells.block({row:0,column:0,rowCount:values.length,columnCount:values[0].length}).assign({textStyle:{typeface:'Malgun Gothic',fontSize:16,color:C.ink},margins:{top:10,bottom:8,left:10,right:10},anchor:'top'});t.cells.block({row:0,column:0,rowCount:1,columnCount:values[0].length}).assign({fill:C.dark,textStyle:{typeface:'Malgun Gothic',fontSize:16,bold:true,color:'#FFFFFF'}});return t;}
function chart(s,title,cats,keys,x,y,w,h,{scale=1,max,format='0.00',names=['교정 전','교정 후'],direction='column'}={}){
 const series=keys.map((arr,i)=>({name:names[i],values:arr.map(k=>Number((v(k)*scale).toPrecision(12))),fill:i?C.orange:C.blue,valuesFormatCode:format}));
 s.charts.add('bar',{position:{left:x,top:y,width:w,height:h},title,titleTextStyle:{fontSize:18,bold:true,fill:C.dark},categories:cats,series,hasLegend:series.length>1,legend:{position:'bottom',textStyle:{fontSize:14}},barOptions:{direction,grouping:'clustered',gapWidth:110},xAxis:{textStyle:{fontSize:14}},yAxis:{min:0,...(max?{max}:{}),numberFormatCode:format,majorGridlines:{fill:'#E4E3DF',width:1,style:'solid'},textStyle:{fontSize:12}},dataLabels:{showValue:true,position:'outEnd',numberFormatCode:format,textStyle:{fontSize:15,fill:C.ink}},chartFill:'#FFFFFF'});
 contracts.push({chart:contracts.length+1,keys,scale,significantDigits:12});
}
function note(s,title,script,qa='',refs=[]){const source=refs.map(k=>`${k}: ${N[k].ref} = ${d(k)}`).join('\n');s.speakerNotes.text=`핵심: ${title}\n\n${script}\n\n${qa}\n\n숫자 출처\n${source}`;notes.push({title,script,qa,source});}
{
 const s=slide('',true);text(s,'내 PC 안에서 끝나는 받아쓰기',58,146,850,65,46,'#FFFFFF',true);text(s,'로컬 STT로 전사하고, 저신뢰 구간만 로컬 LLM으로 교정',58,223,845,55,22,'#EEF5F3');
 const steps=[['앱','WAV 선택·비교·저장'],['로컬 STT','Whisper large-v3-turbo'],['저신뢰 구간','NLL 상대 순위로 선별'],['로컬 LLM 교정','Gemma 4 E4B · 용어 지원']];
 steps.forEach(([a,b],i)=>{let x=58+i*216;box(s,x,315,188,94,i===3?C.orange:C.green);text(s,a,x+8,338,172,25,18,'#FFFFFF',true,'center');text(s,b,x+8,371,172,23,12,'#FFFFFF',false,'center');if(i<3)text(s,'→',x+190,341,25,35,24,'#FFFFFF');});
 text(s,'오디오를 외부로 보내지 않는 로컬 처리 · 사용자 용어 목록을 반영하는 교정',58,449,840,45,19,'#EEF5F3');
 note(s,'저비용 로컬 개인화 STT','녹음 파일을 내 PC 안에서 받아쓰고, 의심 구간만 교정하는 데스크톱 앱입니다. 전문용어 목록을 교정에 반영할 수 있으며, 이번 기본 평가는 교정용 용어 목록 없이 실시했습니다.');
}
{
 const s=slide('앱에서 전사·교정·사용자 검토·저장을 확인했습니다');
 s.images.add({blob:new Uint8Array(await fs.readFile(ROOT+'/screenshots/app_demo_reviewed.png')),contentType:'image/png',alt:'직접 녹음한 Test01.wav의 교정과 사용자 검토를 완료한 앱 화면',fit:'contain',position:{left:48,top:112,width:490,height:366}});
 text(s,'직접 녹음한 Test01.wav · 검토 완료 화면',48,480,490,20,13,C.gray);
 text(s,'원본 STT와 최종 결과 비교',568,119,344,34,21,C.green,true);
 text(s,'파일 선택, 전사, 교정 후보 확인\n사용자 확정 후 JSON 저장',568,163,344,48,17);
 table(s,[['원본 STT','최종 결과'],['젠마','젬마'],['글자 오류','글자 오류율'],['전문 영어','전문용어']],568,228,344,172,[172,172]);
 text(s,'남은 오류: 실시간 개수\n의도한 표현: 실시간 계수',568,418,344,58,18,C.orange,true);
 note(s,'직접 녹음한 파일로 앱 시연을 완료했습니다','직접 녹음한 Test01.wav를 앱에서 전사하고 교정 후보를 확인한 뒤 사용자 검토를 마쳤습니다. 원본 STT의 젠마, 글자 오류, 전문 영어가 최종 결과에서 젬마, 글자 오류율, 전문용어로 바뀌었습니다. 캡스턴도 캡스톤으로 교정됐습니다. 검토 대상으로 표시된 모든 구간을 확정했고 최종 JSON 저장을 확인했습니다. 다만 실시간 개수는 교정 대상으로 선택되지 않아 그대로 남았습니다.\n\n출처: screenshots/app_demo_reviewed.png, deliverables/demo/DEMO.md 및 demo_summary.json. 직접 녹음한 시연 자료이며 AI Hub 평가 집계와 분리했습니다.','Q. 사용자 용어의 효과를 입증한 실험인가요?\nA. 현재 지시문에 용어 목록이 들어 있고 교정 사례를 확인했습니다. 같은 녹음의 단일 시연이며 이전 지시문이 저장돼 있지 않아 효과의 크기나 원인을 단정할 수 없습니다.\nQ. 발표의 RTF와 화면의 걸린 시간은 같은 기준인가요?\nA. 평가 RTF는 로딩과 워밍업을 제외한 처리시간입니다. 앱 화면의 전체 대기시간은 별도 관찰입니다.');
}
{
 const s=slide('같은 방송 발화를 두 조건으로 비교했습니다');
 for(let i=0;i<3;i++)box(s,48+i*294,120,276,287);
 text(s,'데이터',66,140,240,32,21,C.green,true);text(s,`AI Hub 방송콘텐츠\n지식교육·시사 분야\n\n조건별 ${d('n_samples')}개\n넓게: ${d('audio_min')}\n발화만: ${d('audio_min_utt')}\n\n전문용어: ${d('term_count')}`,66,189,240,205,18);
 text(s,'평가 방법',360,140,240,32,21,C.green,true);text(s,'CER: 편집거리 합 /\n정답 글자 수 합\n\n전문용어 적중률\n샘플별 개선·동일·악화\nRTF·RAM·VRAM\n\n정답 용어는 채점에만 사용',360,189,240,205,18);
 text(s,'실행 설정',654,140,240,32,21,C.green,true);text(s,'RTX 4060 Ti / 8GB\nWhisper · float32\nGemma · 기본 지시문\n교정용 용어 목록 없음\n\n파일 안 NLL 상위 절반\n구간만 교정 대상\n클라우드 호출 없음',654,189,240,205,18);
 text(s,'정답·출력에 동일 정규화 적용 · 모델 로딩·워밍업 시간은 처리시간에서 분리',48,433,864,35,15,C.gray);
 text(s,'NIA AI 허브 「방송콘텐츠 대화체 음성인식 데이터」 활용',48,469,864,24,13,C.gray);
 note(s,'측정 조건을 고정했습니다',`같은 구간을 넓게 자른 조건과 발화만 자른 조건으로 비교했습니다. 각 조건은 ${d('n_samples')}개이며, 분량은 ${d('audio_min')}와 ${d('audio_min_utt')}입니다. 기본 교정 지시문을 사용했고 정답 용어를 교정 입력으로 주지 않았습니다. 정답 용어는 전문용어 정확도 채점에만 사용했습니다.`,'Q. 용어 정확도가 개인화 효과를 입증하나요?\nA. 이번 실험은 기본 교정 효과만 평가했습니다. 사용자 용어 목록을 넣는 실험은 따로 비교해야 합니다.',['n_samples','audio_min','audio_min_utt','term_count']);
}
{
 const s=slide('CER 개선은 제한적이며, 전문용어 적중률은 상승했습니다');
 chart(s,'글자 오류율 CER (%)',['넓게','발화만'],[['cer_before','cer_before_utt'],['cer_after','cer_after_utt']],45,119,485,322,{scale:100,max:14,format:'0.00'});
 stat(s,555,120,356,`${d('term_before')} → ${d('term_after')}`,'전문용어 정확도 · 넓게');
 text(s,`발화만: ${d('term_before_utt')} → ${d('term_after_utt')}`,570,235,325,31,18,C.green,true);
 box(s,555,280,356,142);text(s,`개선 ${d('improved')}  ·  동일 ${d('same')}\n악화 ${d('worse')}  (넓게)\n\n전체 CER의 일관된 개선은 미확인`,571,294,323,118,18);
 text(s,`넓게 ${d('cer_before')} → ${d('cer_after')} · 발화만 ${d('cer_before_utt')} → ${d('cer_after_utt')}`,48,453,864,34,18,C.dark,true);
 note(s,'전체 정확도와 전문용어 효과를 구분합니다',`넓게 자른 조건의 CER은 ${d('cer_before')}에서 ${d('cer_after')}로 소폭 악화했습니다. 발화만 조건은 ${d('cer_before_utt')}에서 ${d('cer_after_utt')}로 소폭 개선했습니다. 전문용어 정확도는 넓게 조건에서 ${d('term_before')}에서 ${d('term_after')}로 올랐습니다. 다만 작은 평가 집합이며 유의성 검정이나 반복 실행을 하지 않았으므로 일반적인 성능 우위를 주장하지 않습니다.`,'Q. 교정을 켜는 편이 항상 좋은가요?\nA. 이번 결과로는 그렇게 말할 수 없습니다. 올바른 표현을 바꾸는 과교정을 줄일 필요가 있습니다.',['cer_before','cer_after','cer_before_utt','cer_after_utt','term_before','term_after','improved','same','worse']);
}
{
 const s=slide('두 조건 모두 오디오 길이보다 빠르게 처리했습니다');
 chart(s,'처리 시간 / 오디오 길이 (RTF)',['STT','교정'],[['rtf_stt','rtf_llm']],48,122,432,282,{max:0.1,format:'0.000',names:['넓게']});
 stat(s,517,120,185,d('rtf_total'),'전체 RTF · 넓게');stat(s,720,120,192,d('rtf_total_utt'),'전체 RTF · 발화만');
 stat(s,517,236,185,d('ram_stt'),'피크 RAM · STT');stat(s,720,236,192,d('vram_stt'),'피크 VRAM · STT');
 text(s,`순수 처리 시간: 넓게 ${d('processing')} / 발화만 ${d('processing_utt')}`,48,431,864,31,18,C.dark,true);
 text(s,`STT 로딩 ${d('stt_load')} · LLM 워밍업 ${d('llm_load')} (넓게, 처리시간 미포함)`,48,470,864,26,15,C.gray);
 note(s,'RTF는 처리시간을 녹음 길이로 나눈 값입니다',`전체 RTF는 넓게 ${d('rtf_total')}, 발화만 ${d('rtf_total_utt')}였습니다. 순수 처리시간은 각각 ${d('processing')}와 ${d('processing_utt')}입니다. 모델 로딩과 워밍업, 자료 검증은 이 시간에서 제외했습니다. STT 피크 RAM은 ${d('ram_stt')}, 피크 VRAM은 ${d('vram_stt')}였습니다.`,'Q. 교정 GPU 메모리는 Gemma만의 값인가요?\nA. 시트의 교정 중 GPU 메모리는 장치 전체 사용량입니다. STT 모델 등 함께 올라간 메모리를 포함합니다.',['rtf_total','rtf_total_utt','processing','processing_utt','ram_stt','vram_stt','stt_load','llm_load']);
}
{
 const s=slide(`오디오 1시간 처리 전기요금은 약 ${d('cost_local')}로 추정됩니다`);
 chart(s,'오디오 1시간 비용 (원)',['Google 전체','로컬 처리','하이브리드'],[['cost_cloud','cost_local','cost_hybrid']],48,121,486,304,{format:'0.0',names:['비용 시나리오'],direction:'column'});
 box(s,568,120,344,294);text(s,'실측과 가정을 구분',586,140,305,32,21,C.green,true);
 text(s,`실측: 처리시간·RTF\n가정: PC 전체 ${d('watt')}W\n환율: ${d('fx')}원/USD\n전기요금: ${d('kwh')}/kWh\n\n로컬: 전기요금만 포함\n클라우드: 공개 단가 추정\n하드웨어 구매비 제외`,586,184,305,220,18);
 text(s,'하이브리드는 비용 계산 시나리오 · 클라우드 API의 정확도·속도 실측은 아직 없음',48,447,864,39,16,C.gray);
 note(s,'로컬 비용은 전기요금 추정치입니다',`실측 RTF에 PC 전체 ${d('watt')}W라는 소비전력 가정을 적용하면 오디오 한 시간의 전기요금은 ${d('cost_local')}입니다. 전력계 측정값은 아닙니다. Google 전체 전송은 ${d('cost_cloud')}, 하이브리드는 ${d('cost_hybrid')}로 계산했습니다. 환율은 ${d('fx')}원, 실효 전기요금은 ${d('kwh')}라는 시나리오 입력값입니다. 서로 다른 서비스의 품질을 동일하다고 가정한 비교는 아닙니다.`,'Q. 총운영비가 이것뿐인가요?\nA. 기존 PC 사용을 전제로 전기요금만 계산했습니다. 구매비·감가상각·인건비 등은 포함하지 않았습니다.\n가격 출처: https://cloud.google.com/speech-to-text/pricing\nhttps://developers.openai.com/api/docs/pricing',['cost_local','cost_cloud','cost_hybrid','watt','fx','kwh']);
}
{
 const s=slide('다음 개선의 중심은 과교정과 저신뢰 판정입니다');
 box(s,48,120,418,320);box(s,488,120,424,320);
 text(s,'실측에서 확인한 문제',68,142,380,34,21,C.orange,true);
 text(s,`넓게 CER 변화: ${d('cer_delta')}\n악화 샘플 비율: ${d('worse')}\n교정 실패: ${d('failed')}구간\n\n실패 구간은 원문 유지\n해당 구간을 제외하지 않고 평가\n\n자체 시연: ‘실시간 개수’ 미교정`,68,195,378,220,19);
 text(s,'원인 가설 → 비교 실험',508,142,380,34,21,C.green,true);
 text(s,'상대 순위로 약 절반을 선택\n→ 절대 신뢰도 기준과 비교\n\n맞는 표현을 바꾸는 과교정\n→ 변경 제한·후보 제안 방식\n\n문맥·전문용어 부족 가능성\n→ 문맥 확대·사용자 용어 실험',508,195,381,220,19);
 note(s,'원인 가설을 다음 실험으로 검증합니다',`넓게 조건의 CER 변화는 ${d('cer_delta')}이며, 악화 샘플 비율은 ${d('worse')}입니다. 교정 실패 ${d('failed')}구간은 원문을 유지했고 평가에서 제거하지 않았습니다. 상대 순위에 의한 저신뢰 선택과 과교정을 원인 가설로 세웠지만 아직 확정 원인은 아닙니다. 별도 직접 녹음 시연에서는 실시간 개수가 교정 대상으로 선택되지 않아 남았습니다. 오류가 있는 구간도 상대 점수가 낮으면 선별되지 않을 수 있음을 보여 줍니다. 다음에는 절대 기준, 전문용어 검사, 변경량 제한, 문맥 확대, 사용자 용어 목록을 따로 비교합니다.\n직접 녹음 사례 출처: deliverables/demo/DEMO.md.`,'Q. 악화 원인을 확인했나요?\nA. 현재는 가설입니다. 조건을 하나씩 바꾸는 비교 실험이 필요합니다.',['cer_delta','worse','failed']);
}
{
 const s=slide('시연을 완료했고, 발표 연습과 개인화 비교가 남았습니다');
 const cards=[['현재','통합·GPU 평가\n앱 시연 완료','실제 전사·교정·검토\nJSON·TXT 결과 확보\n시연 화면 반영'],['중간발표 (10/16)','발표 연습','PPT 실제 재생 확인\n시연 흐름 설명\n측정·가정·한계 구분'],['이후','교정 품질 개선','저신뢰 기준 비교\n문맥·용어 목록 실험\nPDF 용어 자동 추출'],['최종 목표','클라우드 비교','허가된 직접 녹음으로\n정확도·속도·비용 실측\n사용자 평가']];
 cards.forEach(([a,b,c],i)=>{let x=48+i*220;text(s,a,x,134,205,40,19,C.dark,true);box(s,x,211,204,237);text(s,b,x+16,231,173,53,21,C.green,true);text(s,c,x+16,294,174,135,18);});
 note(s,'다음은 발표 연습과 개인화 비교입니다','앱에서 직접 녹음 파일의 전사와 교정, 사용자 검토, 저장을 확인했고 시연 화면도 발표에 넣었습니다. 이제 PowerPoint에서 자료를 실제로 열어 재생하고 발표 메모에 따라 설명하는 연습이 남았습니다. 시연에서는 전문용어 교정 사례와 남은 오류를 함께 설명합니다. 그다음에는 사용자 용어 목록이 전문용어 정확도와 과교정에 주는 영향을 비교 조건을 고정해 검증합니다. 클라우드와의 품질 비교는 아직 남은 과제입니다.');
}
{
 const s=slide('',true);text(s,'질문 받겠습니다',58,153,840,80,48,'#FFFFFF',true);text(s,'공유용 결과 시트 · 측정 차트 · 숫자 대조표',58,248,840,52,23,'#EEF5F3');text(s,'내 PC에서 전사하고, 필요한 구간만 교정하는 개인화 STT',58,326,840,48,21,'#EEF5F3');note(s,'질의응답','측정 조건, 전체 CER과 전문용어 효과의 차이, 전기요금 추정 범위를 중심으로 설명합니다. 공유용 결과 시트와 숫자 대조표를 함께 제시합니다.');
}
await fs.writeFile(WORK+'/chart-contracts.json',JSON.stringify(contracts,null,2));
await fs.writeFile(ROOT+'/deliverables/speaker_notes.md','# 중간발표 발표자 메모\n\n'+notes.map((n,i)=>`## ${i+1}. ${n.title}\n\n${n.script}\n\n${n.qa}\n\n<details><summary>숫자 출처</summary>\n\n${n.source}\n\n</details>\n`).join('\n'));
await fs.mkdir(WORK+'/draft',{recursive:true});const candidate=WORK+'/draft/candidate.pptx';await (await PresentationFile.exportPptx(p)).save(candidate);
const {finalizePresentation}=await import(pathToFileURL(SKILL+'/container_tools/artifact_tool_utils.mjs').href);
const sha=crypto.createHash('sha256').update(await fs.readFile(WORK+'/template.pptx')).digest('hex');
await fs.mkdir(WORK+'/final',{recursive:true});
// The old generated template has unresolved font inheritance in its masters.
// Choose the same installed Malgun Gothic explicitly for this full content refresh.
const result=await finalizePresentation({workspaceDir:WORK,candidatePath:candidate,finalPath:FINAL,pythonExecutable:PY,integrityValidatorPath:SKILL+'/container_tools/inspect_presentation_package_integrity.py',layoutValidatorPath:SKILL+'/container_tools/inspect_presentation_layout_geometry.py',layoutArgs:['--expected-slide-size-emu','9144000,5143500','--validate-bullet-geometry','--validate-heading-fit','--require-native-table-slide','2'],explicitTotalSlideCount:9,requiredNativeTableOwnerSlides:[2],requiredNativeChartOwnerSlides:[4,5,6],materializeLiteralChartWorkbooks:true,fontPolicy:{basis:'design',families:['Malgun Gothic']},verifyArtifactToolImport:true,receiptPath:WORK+'/validation-'+revision+'.json'});
console.log('PPT validation passed:',result.finalPath);
const final=await PresentationFile.importPptx(await FileBlob.load(FINAL));
for(let i=0;i<final.slides.items.length;i++)await fs.writeFile(WORK+`/final-${i+1}.png`,new Uint8Array(await (await final.export({slide:final.slides.items[i],format:'png',scale:1})).arrayBuffer()));
console.log('Finalized and rendered 9 slides');
await fs.copyFile(FINAL,ROOT+'/deliverables/midterm.pptx');
