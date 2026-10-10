import fs from 'node:fs/promises';
import path from 'node:path';
import os from 'node:os';
import {createRequire} from 'node:module';
import {fileURLToPath,pathToFileURL} from 'node:url';
const runtimeModules=process.env.RUNTIME_NODE_MODULES||path.join(os.homedir(),'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules');
const runtimeRequire=createRequire(path.join(runtimeModules,'artifact-builder.cjs'));
const {FileBlob,SpreadsheetFile}=await import(pathToFileURL(runtimeRequire.resolve('@oai/artifact-tool')).href);
const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..').replaceAll('\\','/');
const out=root+'/results/runs/artifacts';
const p=JSON.parse(await fs.readFile(out+'/plan.json','utf8'));
try{await fs.access(out+'/template.xlsx')}catch{await fs.copyFile(root+'/deliverables/results_share.xlsx',out+'/template.xlsx');}
const wb=await SpreadsheetFile.importXlsx(await FileBlob.load(out+'/template.xlsx'));
function colNum(s){return [...s].reduce((n,c)=>n*26+c.charCodeAt(0)-64,0);}
function apply(sheet,cells){
  let rows=1,cols=1;for(const a of Object.keys(cells)){const m=a.match(/([A-Z]+)(\d+)/);rows=Math.max(rows,+m[2]);cols=Math.max(cols,colNum(m[1]));}
  const v=Array.from({length:rows},()=>Array(cols).fill(null));const forms=[];
  for(const [a,x] of Object.entries(cells)){const m=a.match(/([A-Z]+)(\d+)/);if(typeof x==='string'&&x.startsWith('='))forms.push([a,x]);else v[+m[2]-1][colNum(m[1])-1]=x;}
  sheet.getUsedRange().clear({applyTo:'contents'});sheet.getRangeByIndexes(0,0,rows,cols).values=v;
  for(const [a,f] of forms)sheet.getRange(a).formulas=[[f]];
}
for(const [name,cells] of Object.entries(p.sheets)){
  const s=wb.worksheets.getItem(name);apply(s,cells);s.showGridLines=false;
  s.getUsedRange().format.font.name='Malgun Gothic';
  if(name.startsWith('샘플별')){
    for(let j=0;j<p.formats.length;j++)if(p.formats[j])s.getRangeByIndexes(1,j,46,1).setNumberFormat(p.formats[j]);
    s.getRange('A2:AP47').format.rowHeight=20;
    s.getRange('A2:AP47').format.font={name:'Malgun Gothic',color:'#000000',italic:false,bold:false};
    s.getRange('C:C').format.columnWidth=28;
    s.getRange('C2:C47').format.wrapText=true;
    s.getRange('P:P').format.columnWidth=42;
    s.getRange('P2:P47').format.wrapText=true;
  }
}
const sm=wb.worksheets.getItem('요약');
sm.getRange('A3:E3').format.rowHeight=40;sm.getRange('A2:E2').format.rowHeight=38;
sm.getRange('A2:E2').format.wrapText=true;sm.getRange('E4:E39').format.wrapText=true;
sm.getRange('B6:C10').setNumberFormat('0.00%');
sm.getRange('B17:C17').format.wrapText=true;sm.getRange('A17:E17').format.rowHeight=72;
sm.getRange('A4:A39').format.wrapText=true;sm.getRange('A4:E39').format.rowHeight=32;
sm.getRange('A17:E17').format.rowHeight=72;
sm.getRange('C44:D70').setNumberFormat('0.00%');
const cost=wb.worksheets.getItem('비용 분석');cost.getRange('D6:D19').format.wrapText=true;cost.getRange('D6:D19').format.columnWidth=45;
cost.getRange('A6:D19').format.rowHeight=42;
cost.getRange('A6:D19').format.verticalAlignment='center';
cost.getRange('A6:A19').format.wrapText=true;
cost.getRange('A7').values=[['전력량요금 (시나리오 가정)']];
cost.getRange('A9').values=[['연료비조정요금 (가정)']];
cost.getRange('A21:D23').format.rowHeight=40;
cost.getRange('A21:D23').format.wrapText=true;
cost.getRange('B13').format.fill='#FFF2CC';
const env=wb.worksheets.getItem('환경·가정·출처');env.getRange('B3:C22').format.wrapText=true;env.getRange('A3:C22').format.rowHeight=38;env.getRange('A14:C14').format.rowHeight=100;
env.getRange('C1').format.wrapText=true;env.getRange('A1:C1').format.rowHeight=56;
env.getRange('C2').copyFrom(env.getRange('B2'),'all');env.getRange('C2').values=[['발화만']];
const seg=wb.worksheets.getItem('저신뢰 구간');seg.getRange(`C2:C${p.segmentCount+1}`).setNumberFormat('0.000');
wb.worksheets.getItem('오류 사례').getRange('D3:E12').setNumberFormat('0.0%');
wb.recalculate();
const expected=JSON.parse(await fs.readFile(root+'/results/measurement_summary.json','utf8'));
console.log('Summary keys',Object.keys(expected));
console.log((await wb.inspect({kind:'region',sheetId:'요약',range:'B4:C10',maxChars:2000})).ndjson);
await (await SpreadsheetFile.exportXlsx(wb)).save(root+'/deliverables/results_share.xlsx');
const oldWatt=cost.getRange('B13').values[0][0],oldCost=cost.getRange('B22').values[0][0];
cost.getRange('B13').values=[[oldWatt*2]];wb.recalculate();const newCost=cost.getRange('B22').values[0][0];
if(Math.abs(newCost/oldCost-2)>1e-9)throw Error('Power scenario recalculation failed');
cost.getRange('B13').values=[[oldWatt]];wb.recalculate();
for(const [name,range] of [['요약','A1:E41'],['비용 분석','A4:D23'],['샘플별 결과','A1:J9'],['오류 사례','A1:E12'],['환경·가정·출처','A1:C22']]){
  const img=await wb.render({sheetName:name,range,scale:1,format:'png'});await fs.writeFile(out+'/'+name+'.png',new Uint8Array(await img.arrayBuffer()));
}
for(const [name,cells] of Object.entries(p.private)){
  const s=wb.worksheets.getItem(name);for(const [a,v] of Object.entries(cells))s.getRange(a).values=[[v]];
  if(name.startsWith('샘플별'))s.getRange('AQ:AS').format.columnWidth=50;
}
wb.recalculate();await (await SpreadsheetFile.exportXlsx(wb)).save(root+'/deliverables/results.xlsx');
await fs.rename(root+'/deliverables/results.xlsx.inspect.ndjson',out+'/private-workbook-inspect.ndjson').catch(()=>{});
await fs.rename(root+'/deliverables/results_share.xlsx.inspect.ndjson',out+'/share-workbook-inspect.ndjson').catch(()=>{});
console.log('Exported shared/private workbooks. Input recalculation passed.');
