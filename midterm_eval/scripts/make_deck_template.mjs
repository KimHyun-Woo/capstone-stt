// Update the original template in place. Never rebuild its layouts or furniture.
import fs from 'node:fs/promises';
import path from 'node:path';
import os from 'node:os';
import crypto from 'node:crypto';
import {createRequire} from 'node:module';
import {fileURLToPath,pathToFileURL} from 'node:url';
const ROOT=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..').replaceAll('\\','/');
const WORK=ROOT+'/results/runs/template_revision';
const modules=process.env.RUNTIME_NODE_MODULES||path.join(os.homedir(),'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules');
const require=createRequire(path.join(modules,'artifact-task.cjs'));
const {PresentationFile,FileBlob}=await import(pathToFileURL(require.resolve('@oai/artifact-tool')).href);
const SKILL=process.env.PRESENTATION_SKILL_DIR||path.join(os.homedir(),'.codex/plugins/cache/openai-primary-runtime/presentations/26.1011.11113/skills/presentations');
const PY=process.env.RUNTIME_PYTHON||path.join(os.homedir(),'.cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe');
process.env.RUNTIME_NODE_MODULES=modules;
await fs.mkdir(WORK,{recursive:true});await fs.mkdir(ROOT+'/templates',{recursive:true});
const source=ROOT+'/templates/midterm_reference.pptx';
try{await fs.access(source)}catch{await fs.copyFile(ROOT+'/results/runs/artifacts/template.pptx',source);}
try{await fs.access(WORK+'/midterm_previous.pptx')}catch{await fs.copyFile(ROOT+'/deliverables/midterm.pptx',WORK+'/midterm_previous.pptx');}
const N={...JSON.parse(await fs.readFile(ROOT+'/results/deck_numbers.json','utf8')),...JSON.parse(await fs.readFile(ROOT+'/deliverables/cer_statistics.json','utf8'))};
const talk=JSON.parse(await fs.readFile(ROOT+'/deliverables/presentation_plan.json','utf8'));
if(talk.slides.length!==9||talk.slides.reduce((n,s)=>n+s.seconds,0)!==600)throw new Error('Talk must allocate 600 seconds over nine slides');
const d=k=>N[k].display;
const p=await PresentationFile.importPptx(await FileBlob.load(source));
const reference=(await p.inspect({select:'$.slides[*]',include:['id','index','layout','elements.id','elements.kind','elements.text','elements.position','elements.style','elements.paragraphs']})).records;
await fs.writeFile(WORK+'/source-inspect.json',JSON.stringify(reference,null,2));
// The legacy PPTX encodes font inheritance in a form the packaged font inspector
// cannot resolve. A content-identical Artifact Tool import/export makes the
// same theme-resolved Malgun Gothic declarations explicit for font validation.
const fontReference=WORK+'/reference-fonts.pptx';
await (await PresentationFile.exportPptx(p)).save(fontReference);
const fontSha=crypto.createHash('sha256').update(await fs.readFile(fontReference)).digest('hex');
const element=(s,i)=>reference[s-1].elements[i];
const target=(s,i)=>p.resolve(element(s,i).id);
const changes=[];
function text(s,i,value){const e=element(s,i);target(s,i).text.replace(e.text,value);changes.push({slide:s,id:e.id,before:e.text,after:value});}
function paras(s,i,values){
 const e=element(s,i);if(e.paragraphs.length!==values.length)throw new Error(`Paragraph count changed: ${s}/${i}`);
 // Replace paragraphs from the end so a replacement never becomes a later match.
 for(let j=values.length-1;j>=0;j--)target(s,i).text.replace(e.paragraphs[j].text,values[j]);
 changes.push({slide:s,id:e.id,before:e.text,after:values.join('\n')});
}
function addedText(s,value,position,size,color='#1B2A2F'){
 const sh=p.slides.items[s-1].shapes.add({geometry:'textbox',position,fill:'none',line:{fill:'none',width:0}});
 sh.text=value;sh.text.style={typeface:'Malgun Gothic',fontSize:size,color,insets:0,verticalAlignment:'top',autoFit:'none',wrap:'square'};
 return sh;
}
async function chartImage(s,boxIndex,labelIndex,name){
 const position=element(s,boxIndex).position;
 target(s,boxIndex).fill='none';target(s,boxIndex).line={fill:'none',width:0};
 p.delete(element(s,labelIndex).id);
 p.slides.items[s-1].images.add({blob:new Uint8Array(await fs.readFile(ROOT+'/charts/'+name+'.png')),contentType:'image/png',fit:'contain',alt:name,position});
}

// 1. Same cover, four-stage flow, and typography.
text(1,13,'로컬 처리: 오디오를 외부로 전송하지 않고, 강의·회의 전문용어를 교정에 반영');

// 2. Restore all five original columns and the narrow screenshot slot.
text(2,0,'프로포절 대비 진행 수준: 실제 연결·GPU 평가 완료');
const rows=[['파트','계획 (프로포절)','완료','진행 중','미착수'],
 ['앱','데스크톱 앱:\n전사·비교·저장','실제 전사·교정,\n비교·사용자 검토,\nJSON·TXT 저장','사용성 검증','DB 저장소,\n클라우드 모드'],
 ['STT','로컬 STT +\n구간 신뢰도','Whisper 전사,\nNLL·저신뢰 판정,\n앱 형식·병합','저신뢰 기준\n검토','—'],
 ['교정','로컬 LLM 교정\n+ 용어 목록','Gemma 교정,\n사용자 용어 지원,\nGPU CER 평가','과교정\n원인 분석','PDF 용어\n자동 추출'],
 ['통합','세 파트를\n하나의 흐름으로','실제 모델 연결,\nGPU 전체 평가,\n앱 시연 확인','반복 검증\n준비','—']];
const table=target(2,1);
for(let r=0;r<rows.length;r++)for(let c=0;c<rows[r].length;c++)table.cells.set(r,c,rows[r][c]);
p.delete(element(2,3).id);
target(2,2).line={fill:'#D9E1E0',width:1,style:'solid'};
p.slides.items[1].images.add({blob:new Uint8Array(await fs.readFile(ROOT+'/screenshots/app_demo_reviewed.png')),contentType:'image/png',fit:'contain',alt:'직접 녹음 Test01의 사용자 검토 완료 화면',position:{left:715.2,top:130,width:196.8,height:147}});
addedText(2,'직접 녹음한 앱 시연\n전사·교정·검토·저장\n\n젠마 → 젬마\n전문 영어 → 전문용어\n\n실시간 개수는 미교정',{left:728,top:291,width:171,height:156},16);
text(2,4,'근거: HANDOFF.md · PROGRESS.md · 직접 녹음 앱 시연');

// 3. Keep the original data / metrics / cost columns and native bullets.
text(3,0,'테스트 설계: 같은 방송 발화로 정확도·속도·비용 비교');
paras(3,3,['AI Hub 방송콘텐츠 대화체 음성인식 데이터','정답 전사·전문용어 표시, 지식교육·시사 분야','같은 구간을 두 방식으로: 넓게 / 발화만',`조건별 ${d('n_samples')}개, 넓게 ${d('audio_min')} / 발화만 ${d('audio_min_utt')}`]);
paras(3,6,['CER: 글자 오류율 (낮을수록 좋음)','조사·어미·공백 변화도 오류','전문용어 적중 / 개선·동일·악화','RTF·피크 RAM·VRAM']);
paras(3,9,['오디오 1시간 처리 비용','클라우드: 공개 단가 추정','로컬: 처리시간 × 소비전력 × 전기요금','하이브리드: 로컬 STT + 저신뢰 구간만 클라우드']);
text(3,10,'동일 정규화: 어·음 제거, 그·이제·네 유지 · 기본 지시문 평가 · 정답 용어는 채점에만 사용');

// 4. CER chart at left; terminology and the three verdict tiles at right.
text(4,0,`교정 효과(넓게): CER ${d('cer_delta')}, 전문용어는 상승`);
await chartImage(4,1,2,'cer_before_after');
text(4,4,`${d('term_before')} → ${d('term_after')}`);
text(4,5,`전문용어 적중: ${d('cer_term_hits_before')}/${d('cer_term_total')} → ${d('cer_term_hits_after')}/${d('cer_term_total')}`);
text(4,7,d('improved'));text(4,10,d('same'));text(4,13,d('worse'));
text(4,8,`좋아진 샘플 (${d('cer_improved_count')}/${d('cer_samples')})`);
text(4,11,`그대로 (${d('cer_same_count')}/${d('cer_samples')})`);
text(4,14,`나빠진 샘플 (${d('cer_worse_count')}/${d('cer_samples')})`);
paras(4,16,['CER(%) = 오류 수 / 정답 글자 수 ×100',`전: ${d('cer_errors_before')} / ${d('cer_ref_chars')} ×100 = ${d('cer_before')}\n후: ${d('cer_errors_after')} / ${d('cer_ref_chars')} ×100 = ${d('cer_after')}`]);
text(4,17,`발화만: CER ${d('cer_before_utt')} → ${d('cer_after_utt')} · 전문용어 ${d('term_before_utt')} → ${d('term_after_utt')}`);

// 5. Preserve six metric tiles and the original RTF distribution slot.
text(5,0,`속도·메모리: 전체 RTF ${d('rtf_total')}, STT 피크 RAM ${d('ram_stt')}`);
for(const [i,k] of [[2,'rtf_stt'],[5,'rtf_llm'],[8,'ram_stt'],[11,'ram_llm'],[14,'vram_stt'],[17,'stt_load']])text(5,i,d(k));
text(5,12,'피크 RAM — Ollama');text(5,18,'STT 로딩 (별도)');
await chartImage(5,19,20,'rtf_distribution');

// 6. Keep the chart, break-even tile, and monthly cost tile in their slots.
text(6,0,`비용: 오디오 1시간의 로컬 전기요금은 약 ${d('cost_local')}`);
const costImage=target(6,1);const costFrame=costImage.frame;
costImage.replace({blob:new Uint8Array(await fs.readFile(ROOT+'/charts/cost_per_hour.png')),contentType:'image/png',alt:'공식 확인 단가와 로컬 비용 시나리오'});costImage.frame=costFrame;costImage.fit='contain';
text(6,3,`RTF ${d('breakeven_min')} 이하`);
text(6,4,'이면 로컬 전기요금이\n조사한 클라우드 최저가보다 낮음');
paras(6,6,[`월 ${d('hours_month')}시간 사용 시`,`Google: ${d('cloud_month')}`,`클라우드 최저: ${d('cloud_min_month')}`,`우리 로컬: ${d('local_month')}`,`하이브리드: ${d('hybrid_month')}`]);
text(6,7,`PC ${d('watt')}W 가정 · 전기요금만 · 하드웨어 구매비 제외 · 하이브리드는 비용 시나리오`);

// 7. Keep the example / hypothesis two-column composition; only own demo text.
text(7,6,'교정 오류와 CER 해석');
text(7,1,'오류 종류별 증감 (넓게)');text(7,2,'');
text(7,4,'글자 일치와 의미 보존의 구분');
const signed=k=>(N[k].value>0?'+':'')+d(k);
const decomposition=[['오류 종류','교정 전','교정 후','증감'],['대체',d('cer_sub_before'),d('cer_sub_after'),signed('cer_sub_delta')],['삭제(누락)',d('cer_delete_before'),d('cer_delete_after'),signed('cer_delete_delta')],['삽입',d('cer_insert_before'),d('cer_insert_after'),signed('cer_insert_delta')],['전체',d('cer_errors_before'),d('cer_errors_after'),signed('cer_net_errors')]];
const evidence=p.slides.items[6].tables.add({rows:5,columns:4,left:67.2,top:176,width:384,height:160,columnWidths:[108,92,92,92],values:decomposition});
evidence.borders.assign({fill:'#D9E1E0',width:1,style:'solid'});
evidence.cells.block({row:0,column:0,rowCount:5,columnCount:4}).assign({fill:'#FFFFFF',textStyle:{typeface:'Malgun Gothic',fontSize:16,color:'#1B2A2F'},margins:{top:6,bottom:6,left:8,right:8},anchor:'center'});
evidence.cells.block({row:0,column:0,rowCount:1,columnCount:4}).assign({fill:'#0E4D4A',textStyle:{typeface:'Malgun Gothic',fontSize:16,bold:true,color:'#FFFFFF'}});
evidence.cells.block({row:2,column:0,rowCount:1,columnCount:4}).assign({fill:'#FFF2E8',textStyle:{typeface:'Malgun Gothic',fontSize:16,bold:true,color:'#B85117'}});
addedText(7,`개선 −${d('cer_removed')}개 / 악화 +${d('cer_added')}개 = +${d('cer_net_errors')}개\n공백 제외 CER: ${d('cer_ns_before_precise')} → ${d('cer_ns_after_precise')}\nc0001 누락: ${d('cer_case_delete_before')} → ${d('cer_case_delete_after')}개`,{left:68,top:354,width:380,height:70},16);
paras(7,5,['CER은 글자 일치를 평가: 조사·어미·추임새 변화도 오류. 의미 보존·가독성은 별도 확인',`공백 관련 오류 ${d('cer_space_errors_before')}→${d('cer_space_errors_after')}개, 전체의 ${d('cer_space_share_before')}→${d('cer_space_share_after')}. 조사·추임새 비중은 미확정`,'문장 정리와 충실한 받아쓰기를 구분해 평가. 큰 삭제는 검토하고 의미 보존 지표를 추가 비교']);

// 8. Keep all original timeline circles, connectors and four cards.
text(8,0,'다음 목표: 교정 품질 개선, 문서 용어 추출, 클라우드 비교');
paras(8,5,['MVP + 첫 실측','실제 모델 연결, GPU 평가·앱 시연 완료']);
paras(8,9,['교정 품질 개선','저신뢰 기준 비교, 과교정 제한, 용어 유무 비교']);
paras(8,13,['문서 기반 용어 추출','강의 자료 PDF에서 용어·고유명사를 추출해 교정에 반영']);
paras(8,17,['클라우드 모드 + 데모','허가된 직접 녹음으로 정확도·속도·비용 실측 비교·사용자 평가']);

// 9. Same minimal closing slide; point only to the shareable workbook.
text(9,1,'공유용 결과 시트: results_share.xlsx\n평가 코드: midterm_eval/scripts/');
for(const s of talk.slides){
 const refs=s.sources.map(x=>`${x.key}: ${x.ref} = ${x.display}`).join('\n');
 const extra=s.slide===6?'\n공개 단가 조사: 2026-10-10. 비용 시나리오.\nhttps://cloud.google.com/speech-to-text/pricing\nhttps://developers.openai.com/api/docs/pricing':s.slide===2||s.slide===7?'\n직접 녹음 사례: deliverables/demo/DEMO.md. AI Hub 원문과 별도.':'';
 p.slides.items[s.slide-1].speakerNotes.text=`발표 시간: ${s.seconds}초\n\n${s.script}\n\n진행 메모: ${s.cue}\n\n${s.qa}\n\n숫자 출처\n${refs}${extra}`;
}
const edited=(await p.inspect({select:'$.slides[*]',include:['id','index','layout','elements.id','elements.kind','elements.text','elements.position','elements.style']})).records;
const preserved=reference.flatMap(s=>s.elements).filter(e=>edited.some(s=>s.elements.some(a=>a.id===e.id)));
for(const before of preserved){
 const after=edited.flatMap(s=>s.elements).find(e=>e.id===before.id);
 if(JSON.stringify(before.position)!==JSON.stringify(after.position))throw new Error(`Template element moved: ${before.id}`);
}
await fs.writeFile(WORK+'/template-geometry-check.json',JSON.stringify({source,slideCount:9,preservedElements:preserved.length,movedElements:0,tableColumns:rows[0],imageSlots:[2,4,5,6]},null,2));
await fs.writeFile(WORK+'/edited-inspect.json',JSON.stringify(edited,null,2));
await fs.writeFile(WORK+'/changes.json',JSON.stringify(changes,null,2));
await fs.writeFile(WORK+'/chart-image-contracts.json',JSON.stringify([{slide:4,file:'cer_before_after.png'},{slide:5,file:'rtf_distribution.png'},{slide:6,file:'cost_per_hour.png'}],null,2));
await fs.mkdir(WORK+'/draft',{recursive:true});await fs.mkdir(WORK+'/final',{recursive:true});
const candidate=WORK+'/draft/candidate.pptx';await (await PresentationFile.exportPptx(p)).save(candidate);
const {finalizePresentation}=await import(pathToFileURL(SKILL+'/container_tools/artifact_tool_utils.mjs').href);
const revision=Date.now();const final=WORK+`/final/midterm-template-${revision}.pptx`;
await finalizePresentation({workspaceDir:WORK,candidatePath:candidate,finalPath:final,pythonExecutable:PY,integrityValidatorPath:SKILL+'/container_tools/inspect_presentation_package_integrity.py',layoutValidatorPath:SKILL+'/container_tools/inspect_presentation_layout_geometry.py',layoutArgs:['--expected-slide-size-emu','9144000,5143500','--validate-bullet-geometry','--validate-heading-fit','--require-native-table-slide','2','--require-native-table-slide','7'],explicitTotalSlideCount:9,requiredNativeTableOwnerSlides:[2,7],requiredNativeChartOwnerSlides:[],tableArithmeticContracts:[{slide:7,table:1,label_column:0,total_row:4,value_columns:[1,2,3],component_rows:[1,2,3]}],fontPolicy:{basis:'reference',families:['Malgun Gothic'],referencePath:fontReference,referenceSha256:fontSha},verifyArtifactToolImport:true,receiptPath:WORK+`/validation-${revision}.json`});
const finalP=await PresentationFile.importPptx(await FileBlob.load(final));
for(let i=0;i<finalP.slides.items.length;i++)await fs.writeFile(WORK+`/final-${i+1}.png`,new Uint8Array(await (await finalP.export({slide:finalP.slides.items[i],format:'png',scale:1.5})).arrayBuffer()));
await fs.copyFile(final,ROOT+'/deliverables/midterm_CER_revised.pptx');
console.log('Template restored, finalized and rendered: nine slides; ten-minute talk embedded');
