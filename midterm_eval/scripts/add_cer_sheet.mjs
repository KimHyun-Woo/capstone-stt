import fs from 'node:fs/promises';
import path from 'node:path';
import os from 'node:os';
import {createRequire} from 'node:module';
import {fileURLToPath,pathToFileURL} from 'node:url';
const ROOT=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..').replaceAll('\\','/');
const WORK=ROOT+'/results/runs/cer_analysis';
const require=createRequire(path.join(os.homedir(),'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/artifact-task.cjs'));
const {SpreadsheetFile,FileBlob}=await import(pathToFileURL(require.resolve('@oai/artifact-tool')).href);
const file=ROOT+'/deliverables/results_share.xlsx';
await fs.mkdir(WORK,{recursive:true});
try{await fs.access(WORK+'/results_share_before.xlsx')}catch{await fs.copyFile(file,WORK+'/results_share_before.xlsx');}
const wb=await SpreadsheetFile.importXlsx(await FileBlob.load(file));
await fs.writeFile(WORK+'/source-summary.png',new Uint8Array(await (await wb.render({sheetName:'요약',range:'A1:E8',scale:1.5})).arrayBuffer()));
const cells=JSON.parse(await fs.readFile(WORK+'/sheet_plan.json','utf8'));
let s;try{s=wb.worksheets.getItem('CER 분석')}catch{s=wb.worksheets.add('CER 분석');}
if(!s)s=wb.worksheets.add('CER 분석');
s.getRange('A1:D69').clear({applyTo:'contents'});
const matrix=Array.from({length:69},()=>Array(4).fill(null));const formulas=[];
for(const [address,value] of Object.entries(cells)){
 const [,col,row]=address.match(/([A-D])(\d+)/);
 if(typeof value==='string'&&value.startsWith('='))formulas.push([address,value]);else matrix[+row-1][col.charCodeAt(0)-65]=value;
}
s.getRange('A1:D69').values=matrix;
for(const [address,f] of formulas)s.getRange(address).formulas=[[f]];
s.showGridLines=false;s.getRange('A1:D69').format.font={name:'Malgun Gothic',size:11,color:'#1B2A2F'};
s.getRange('A:A').format.columnWidth=44;s.getRange('B:C').format.columnWidth=17;s.getRange('D:D').format.columnWidth=66;
s.getRange('A1:D69').format.rowHeight=24;s.getRange('A1:D69').format.verticalAlignment='center';
s.getRange('A1:D1').format.font={name:'Malgun Gothic',size:15,bold:true,color:'#0E4D4A'};s.getRange('A1:D1').format.rowHeight=32;
s.getRange('A2:D2').format.fill='#0E4D4A';s.getRange('A2:D2').format.font={name:'Malgun Gothic',size:11,bold:true,color:'#FFFFFF'};
s.getRange('A2:D2').format.horizontalAlignment='center';s.getRange('B3:C69').format.horizontalAlignment='right';s.getRange('B3:C69').setNumberFormat('#,##0');
s.getRange('D3:D69').format.wrapText=true;s.getRange('D3:D69').format.verticalAlignment='top';
for(const r of [4,7,9,25,34,45,57,58,63,67,69])s.getRange(`A${r}:D${r}`).format.rowHeight=44;
for(const r of [7,8,48,49,54,55])s.getRange(`B${r}:C${r}`).setNumberFormat('0.00%');
for(const r of [67,68])s.getRange(`B${r}:C${r}`).setNumberFormat('0.0%');
for(const r of [9,17,21,25,29,37,40,43])s.getRange(`B${r}:C${r}`).setNumberFormat('+#,##0;-#,##0;0');
for(const r of [5,6,9,17,25])s.getRange(`A${r}:C${r}`).format.fill='#EEF5F3';
s.getRange('A58:D58').format.fill='#EEF5F3';s.getRange('A58:D58').format.font.bold=true;
wb.recalculate();
for(const [cell,value] of [['B4',19076],['B5',2189],['B6',2214],['B15',36],['B16',61],['B25',54],['B31',0],['B32',0],['C31',0],['C32',0],['B51',14041],['B65',637],['B66',648],['B69',11]]){
 if(s.getRange(cell).values[0][0]!==value)throw new Error('CER sheet mismatch: '+cell);
}
const before=s.getRange('B25').values[0][0];s.getRange('B24').values=[[1491]];wb.recalculate();
if(s.getRange('B25').values[0][0]!==before+1)throw new Error('CER delta formula did not recalculate');
s.getRange('B24').values=[[1490]];wb.recalculate();
await fs.writeFile(WORK+'/cer-top.png',new Uint8Array(await (await wb.render({sheetName:'CER 분석',range:'A1:D29',scale:1.25})).arrayBuffer()));
await fs.writeFile(WORK+'/cer-bottom.png',new Uint8Array(await (await wb.render({sheetName:'CER 분석',range:'A30:D57',scale:1.25})).arrayBuffer()));
await fs.writeFile(WORK+'/cer-spaces.png',new Uint8Array(await (await wb.render({sheetName:'CER 분석',range:'A58:D69',scale:1.5})).arrayBuffer()));
await (await SpreadsheetFile.exportXlsx(wb)).save(file);
const inspect=file+'.inspect.ndjson';try{await fs.rename(inspect,WORK+'/results_share.inspect.ndjson')}catch{}
console.log('Added CER analysis to the shareable workbook; existing measurements preserved');
