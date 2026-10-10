// 8단계: results/deck_numbers.json(= results.xlsx 값) + charts/*.png → deliverables/midterm.pptx, speaker_notes.md
//
//   NODE_PATH=<pptxgenjs가 있는 node_modules> node make_deck.js
//
// 숫자는 전부 deck_numbers.json의 display 문자열에서 가져온다. 측정 전이면 TBD로 나온다.
// 슬라이드 7은 결과에 따라 결론형/분석형을 자동으로 고른다 (측정 전이면 분석형 틀 + TBD).
const fs = require("fs");
const path = require("path");
const pptxgen = require("pptxgenjs");

const EVAL = path.resolve(__dirname, "..");
// 테스트용 덮어쓰기: DECK_NUMBERS, DECK_OUT, DECK_CHARTS
const N = JSON.parse(fs.readFileSync(process.env.DECK_NUMBERS || path.join(EVAL, "results", "deck_numbers.json"), "utf8"));
const OUT = process.env.DECK_OUT || path.join(EVAL, "deliverables");
const chart = (name) => {
  const p = path.join(process.env.DECK_CHARTS || path.join(EVAL, "charts"), name);
  return fs.existsSync(p) ? p : null;
};
const d = (k) => N[k].display;
const num = (k) => (typeof N[k].value === "number" ? N[k].value : null);
const HAS = N.has_data;

// ---------- 테마 ----------
const THEME = {
  name: "Local STT",
  headFontFace: "Malgun Gothic",
  bodyFontFace: "Malgun Gothic",
  colors: {
    dk1: "1B2A2F", lt1: "FFFFFF", dk2: "0E4D4A", lt2: "EEF5F3",
    accent1: "0E7C6B", accent2: "E8833A", accent3: "2A78D6", accent4: "8C8B86", accent5: "1BAF7A", accent6: "C24E3A",
    hlink: "0E7C6B", folHlink: "0E4D4A",
  },
};
const HEX = THEME.colors;
const pres = new pptxgen();
pres.layout = "LAYOUT_16x9"; // 10 x 5.625 in
pres.theme = { headFontFace: THEME.headFontFace, bodyFontFace: THEME.bodyFontFace };
pres.title = "캡스톤 5조 중간발표 — 저비용 로컬 개인화 STT";
pres.author = "캡스톤 5조";
// 색은 직접 hex로 지정 → 테마 적용 도구 없이 어느 PC에서 만들어도 같은 색
const C = { text1: HEX.dk1, text2: HEX.dk2, background1: HEX.lt1, background2: HEX.lt2, accent1: HEX.accent1 };

pres.defineSlideMaster({
  title: "DARK",
  background: { color: HEX.dk2 },
  objects: [{ placeholder: { options: { name: "title", type: "title", x: 0.6, y: 1.0, w: 8.8, h: 1.2, fontSize: 36, bold: true, color: C.background1, valign: "bottom", align: "left", margin: 0 }, text: "" } },
            { placeholder: { options: { name: "body", type: "body", x: 0.6, y: 2.3, w: 8.8, h: 0.8, fontSize: 16, color: C.background2, valign: "top", align: "left", margin: 0 }, text: "" } }],
});
pres.defineSlideMaster({
  title: "CONTENT",
  background: { color: HEX.lt1 },
  objects: [
    { placeholder: { options: { name: "title", type: "title", x: 0.5, y: 0.3, w: 9.0, h: 0.85, fontSize: 24, bold: true, color: C.text2, valign: "top", align: "left", margin: 0 }, text: "" } },
    { text: { text: "캡스톤 5조 · 중간발표", options: { x: 0.5, y: 5.25, w: 4, h: 0.25, fontSize: 9, color: HEX.accent4, margin: 0 } } },
  ],
  slideNumber: { x: 9.0, y: 5.25, w: 0.5, h: 0.25, fontSize: 9, color: HEX.accent4, align: "right" },
});

const notes = []; // speaker_notes.md 용
function addNotes(slide, n) {
  slide.addNotes([`핵심: ${n.message}`, "", n.script, "", ...(n.qa || []).map(([q, a]) => `Q. ${q}\nA. ${a}`)].join("\n"));
  notes.push(n);
}

// 공통 조각
const card = (slide, x, y, w, h, fill) =>
  slide.addShape(pres.shapes.ROUNDED_RECTANGLE, { x, y, w, h, rectRadius: 0.08, fill: { color: fill || HEX.lt2 }, line: { color: fill || HEX.lt2 } });
function stat(slide, x, y, w, value, label, color) {
  card(slide, x, y, w, 1.15);
  slide.addText(value, { x: x + 0.15, y: y + 0.1, w: w - 0.3, h: 0.6, fontSize: value.length > 9 ? 20 : 28, bold: true, color: color || C.accent1, margin: 0, isTextBox: true, fit: "shrink" });
  slide.addText(label, { x: x + 0.15, y: y + 0.72, w: w - 0.3, h: 0.36, fontSize: 11, color: C.text1, margin: 0, isTextBox: true });
}
function placeholderBox(slide, x, y, w, h, text) {
  slide.addShape(pres.shapes.RECTANGLE, { x, y, w, h, fill: { color: "F7F7F5" }, line: { color: HEX.accent4, dashType: "dash", width: 1 } });
  slide.addText(text, { x, y, w, h, fontSize: 13, color: HEX.accent4, align: "center", valign: "middle", isTextBox: true });
}
function image(slide, file, x, y, w, h, fallback) {
  if (file) slide.addImage({ path: file, x, y, w, h, sizing: { type: "contain", w, h } });
  else placeholderBox(slide, x, y, w, h, fallback);
}

// ---------- 1. 주제 리마인드 ----------
{
  const s = pres.addSlide({ masterName: "DARK" });
  s.addText("내 PC 안에서 끝나는 받아쓰기", { placeholder: "title" });
  s.addText("로컬 STT로 받아쓰고, 틀렸을 것 같은 구간만 로컬 LLM으로 고친다", { placeholder: "body" });
  const steps = [["앱", "WAV 선택·비교·저장"], ["로컬 STT", "Whisper large-v3-turbo"], ["저신뢰 구간", "구간별 NLL로 선별"], ["로컬 LLM 교정", "Gemma 4 E4B + 용어 목록"]];
  steps.forEach(([h, sub], i) => {
    const x = 0.6 + i * 2.25;
    s.addShape(pres.shapes.ROUNDED_RECTANGLE, { x, y: 3.25, w: 1.9, h: 0.95, rectRadius: 0.1, fill: { color: i === 3 ? HEX.accent2 : HEX.accent1 }, line: { color: i === 3 ? HEX.accent2 : HEX.accent1 } });
    s.addText([{ text: h, options: { bold: true, fontSize: 14, breakLine: true } }, { text: sub, options: { fontSize: 10 } }],
      { x, y: 3.25, w: 1.9, h: 0.95, color: HEX.lt1, align: "center", valign: "middle", isTextBox: true });
    if (i < 3) s.addShape(pres.shapes.RIGHT_ARROW, { x: x + 1.95, y: 3.6, w: 0.25, h: 0.25, fill: { color: HEX.lt2 }, line: { color: HEX.lt2 } });
  });
  s.addText("클로바노트 대비: 오디오가 PC 밖으로 나가지 않고, 월 무료 시간 제한 없이, 강의·회의 전문용어를 교정에 반영",
    { x: 0.6, y: 4.5, w: 8.8, h: 0.5, fontSize: 13, color: HEX.lt2, margin: 0, isTextBox: true });
  addNotes(s, {
    title: "1. 주제 리마인드", seconds: 60,
    message: "프로포절의 목표는 '클라우드 없이 내 PC에서, 의심 구간만 고치는 저비용 STT'였다.",
    script: "안녕하세요, 캡스톤 5조입니다. 저희 주제를 다시 짚고 시작하겠습니다. 저희는 녹음 파일을 내 PC 안에서만 받아쓰는 서비스를 만들고 있습니다. "
      + "먼저 로컬 STT인 Whisper가 전체를 받아쓰고, 그중 모델이 자신 없어 한 구간만 골라서 로컬 LLM인 Gemma가 앞뒤 문맥과 용어 목록을 보고 고칩니다. "
      + "전부 다시 고치지 않고 의심 구간만 고치기 때문에 계산량이 줄고, 클라우드를 쓰지 않으니 사용 시간에 따라 돈이 나가지 않습니다. "
      + "클로바노트 같은 서비스와 비교하면, 오디오가 밖으로 나가지 않고 월 무료 시간 제한이 없다는 점이 저희 포지션입니다. "
      + "오늘은 지금까지 만든 것, 어떻게 테스트했는지, 그리고 가장 중요한 비용 비교를 말씀드리겠습니다.",
    qa: [["왜 Whisper와 Gemma인가?", "Whisper large-v3-turbo는 한국어를 지원하는 공개 모델 중 크기 대비 정확도가 좋고, Gemma 4 E4B는 양자화하면 GPU 없는 노트북에서도 돌아가는 크기라서 '일반 PC' 조건에 맞습니다."]],
  });
}

// ---------- 2. 계획 vs 진행 ----------
{
  const s = pres.addSlide({ masterName: "CONTENT" });
  s.addText("세 파트 MVP는 완성 — 실제 모델끼리의 연결이 남은 핵심 과제", { placeholder: "title" });
  const H = (t) => ({ text: t, options: { bold: true, color: HEX.lt1, fill: { color: HEX.dk2 }, fontSize: 11 } });
  const cell = (t, opt = {}) => ({ text: t, options: { fontSize: 10, color: HEX.dk1, ...opt } });
  const rows = [
    [H("파트"), H("계획 (프로포절)"), H("완료"), H("진행 중"), H("미착수")],
    [cell("앱", { bold: true }), cell("데스크톱 앱: 파일 → 전사 → 교정 비교 → 저장"), cell("Mock 파이프라인 UI, 비교·검토·JSON 저장·TXT 내보내기, 파트 연동 어댑터"), cell("실제 STT·교정 연결"), cell("DB 저장소, 클라우드 모드")],
    [cell("STT", { bold: true }), cell("로컬 STT + 구간 신뢰도"), cell("Whisper turbo 전사, 구간·단어 NLL, 저신뢰 구간 표시, 단위 테스트 통과"), cell("앱 연동 형식, 병합 기능"), cell("—")],
    [cell("교정", { bold: true }), cell("로컬 LLM 교정 + 용어 목록"), cell("Gemma 교정 진입점, 프롬프트 개선, 용어 목록, CER 평가 도구"), cell("실제 녹음 CER 측정"), cell("PDF 용어 자동 추출")],
    [cell("통합", { bold: true }), cell("세 파트를 하나의 흐름으로"), cell("세 브랜치 병합 (텍스트 충돌 없음), 앱↔교정 요청 형식 통일"), cell("STT 출력의 앱 형식 변환"), cell("—")],
  ];
  s.addTable(rows, { x: 0.5, y: 1.25, w: 6.75, colW: [0.6, 1.45, 2.2, 1.35, 1.15], border: { type: "solid", color: "D9DDDC", pt: 0.75 },
    fill: { color: HEX.lt1 }, valign: "middle", margin: 0.05, rowH: [0.35, 0.8, 0.8, 0.8, 0.8] });
  placeholderBox(s, 7.45, 1.25, 2.05, 3.55, "[스크린샷: 앱 메인 화면]\n\n팀이 Windows에서 캡처해 넣기");
  s.addText("근거: midterm_eval/01_repo_status.md (저장소 현황 조사)", { x: 0.5, y: 4.85, w: 9, h: 0.25, fontSize: 10, color: HEX.accent4, margin: 0, isTextBox: true });
  addNotes(s, {
    title: "2. 프로포절 계획 vs 중간 진행", seconds: 80,
    message: "각 파트는 혼자서 돌아가는 수준까지 왔고, 남은 핵심은 실제 모델끼리의 연결이다.",
    script: "프로포절 때 계획과 지금 상태를 파트별로 비교했습니다. 앱은 파일을 가져와서 전사하고, 교정 전후를 비교해 저장하는 화면까지 완성됐습니다. 다만 지금은 가짜 데이터로 도는 상태이고, 실제 모델을 부르는 연결 코드는 만들어져 테스트까지 마쳤습니다. "
      + "STT는 Whisper로 받아쓰면서 구간마다 모델이 얼마나 자신 있는지를 NLL이라는 값으로 계산하고, 상대적으로 자신 없는 구간을 표시합니다. "
      + "교정은 Gemma로 그 구간을 고치는 진입점과, 정확도를 재는 평가 도구까지 있습니다. "
      + "세 파트 코드를 한 브랜치로 합쳤을 때 코드 충돌은 없었고, 앱과 교정이 주고받는 요청 형식이 달랐던 부분은 교정 쪽을 앱 형식에 맞춰 통일했습니다. "
      + "STT 출력을 앱 형식으로 바꾸는 부분은 아직 남아 있어서, 평가는 이를 변환해 주는 어댑터로 진행했습니다.",
    qa: [["지금 앱에서 실제로 전사가 되나?", "아직은 앱 기본 실행이 Mock입니다. 실제 모델 연결용 어댑터는 구현·테스트됐고, 형식 통일 후 연결합니다. 정확도·속도 측정은 앱을 거치지 않고 같은 STT·교정 코드를 직접 호출해서 했습니다."]],
  });
}

// ---------- 3. 테스트 설계 ----------
const ATTRIBUTION = "본 결과는 한국지능정보사회진흥원(NIA) AI 허브의 「방송콘텐츠 대화체 음성인식 데이터」를 활용함";
{
  const s = pres.addSlide({ masterName: "CONTENT" });
  s.addText("정답과 전문용어 표시가 있는 방송 발화로 정확도·속도·비용을 같은 기준에서 잰다", { placeholder: "title" });
  const cols = [
    ["데이터", ["AI Hub 방송콘텐츠 대화체 음성인식 데이터", "정답 전사 + 전문용어 위치 표시, 지식교육·시사 분야", "같은 구간을 두 방식으로: 넓게(배경음 포함) / 발화만", `구간 ${d("n_samples")}개, 넓게 ${d("audio_min")}`]],
    ["지표", ["CER(글자 오류율) 교정 전·후 — 주 지표", "전문용어 정확도 교정 전·후", "개선·동일·악화 샘플 비율", "RTF·피크 RAM·VRAM"]],
    ["비용 기준", ["오디오 1시간 전사당 비용(원)", "클라우드: 공개 단가로 추정", "로컬: 처리 시간 × 소비전력 × 전기요금", "하이브리드: 로컬 STT + 저신뢰 구간만 클라우드"]],
  ];
  cols.forEach(([h, items], i) => {
    const x = 0.5 + i * 3.05;
    card(s, x, 1.3, 2.85, 3.0);
    s.addText(h, { x: x + 0.2, y: 1.45, w: 2.45, h: 0.4, fontSize: 16, bold: true, color: C.accent1, margin: 0, isTextBox: true });
    s.addText(items.map((t, k) => ({ text: t, options: { bullet: true, breakLine: k < items.length - 1 } })),
      { x: x + 0.2, y: 1.95, w: 2.5, h: 2.25, fontSize: 13, color: HEX.dk1, valign: "top", paraSpaceAfter: 6, margin: 0, isTextBox: true });
  });
  s.addText("정답·출력에 같은 정규화: 문장부호·잡음 태그·간투어 제거, 숫자는 한글 수사로, 비식별 처리 발화는 제외",
    { x: 0.5, y: 4.42, w: 9, h: 0.3, fontSize: 11, color: HEX.accent4, margin: 0, isTextBox: true });
  s.addText(ATTRIBUTION, { x: 0.5, y: 4.75, w: 9, h: 0.3, fontSize: 10, italic: true, color: HEX.accent4, margin: 0, isTextBox: true });
  addNotes(s, {
    title: "3. 테스트 설계와 이유", seconds: 70,
    message: "정답 전사와 전문용어 표시가 있는 실제 방송 발화로, 정확도·속도·비용을 같은 단위에서 비교했다.",
    script: "테스트는 AI 허브의 방송콘텐츠 대화체 음성인식 데이터로 했습니다. 사람이 직접 받아쓴 정답이 있어서 오류율을 객관적으로 잴 수 있고, 여러 화자와 배경 잡음이 섞여 있습니다. 특히 전문용어가 어디에 나오는지 표시돼 있어서, 저희 교정의 핵심인 용어 보정 효과를 직접 잴 수 있습니다. "
      + `분야는 강의·회의와 가장 가까운 지식교육과 시사를 골랐습니다. 방송에서 ${d("n_samples")}개 구간을 뽑아, 같은 구간을 두 가지로 잘랐습니다. 실제 녹음처럼 배경음과 쉬는 구간까지 통째로 넣은 '넓게' 버전과, 말한 부분만 이어 붙인 '발화만' 버전입니다. 넓게 버전은 총 ${d("audio_min")} 분량입니다. `
      + "지표는 글자 오류율 CER을 주로 봤습니다. 한국어는 띄어쓰기가 사람마다 달라 어절보다 글자 단위가 공정합니다. 여기에 전문용어가 정확히 받아적혔는지 비율을 따로 쟀습니다. "
      + "속도는 처리 시간을 오디오 길이로 나눈 RTF로, 비용은 모든 방식을 '오디오 1시간 받아쓰는 데 드는 돈'으로 맞췄습니다.",
    qa: [["실제 타깃은 강의·회의인데 왜 방송 데이터인가? 한계는?", "강의·회의 녹음은 정답 전사를 직접 만들어야 해서 중간 단계에서 충분한 양을 확보하기 어려웠습니다. 이 데이터는 정답과 전문용어 표시가 있고, 그중 강의·회의와 가장 가까운 지식교육·시사 분야를 골랐습니다. 한계는 방송 발화가 실제 강의실 녹음보다 음질이 좋고 발음이 또렷하다는 점입니다. 최종 발표에서는 팀이 직접 녹음한 강의 샘플과 용어 목록으로 추가 검증합니다."],
         ["왜 두 가지로 잘랐나?", "실제 강의 녹음에는 쉬는 구간·배경음이 섞여 있어서 넓게 자른 버전이 실사용에 가깝습니다. 다만 그 사이에 전사 안 된 소리가 섞이면 오류로 잡힐 수 있어서, 같은 구간에서 말한 부분만 이어 붙인 버전도 함께 측정해 차이를 확인했습니다."],
         ["정규화는 결과를 유리하게 만들지 않나?", "같은 함수를 정답·STT 출력·교정 출력에 똑같이 적용해서 교정 전후 비교에는 영향이 없습니다. 이름이 가려진 비식별 발화는 음성과 정답이 달라 공정하지 않아서 제외했고, 제외 개수는 기록했습니다."]],
  });
}

// ---------- 4. 결과① 정확도 ----------
{
  const s = pres.addSlide({ masterName: "CONTENT" });
  const better = HAS && num("cer_after") < num("cer_before");
  const title = !HAS ? `교정 효과: 측정 대기 — CER ${d("cer_before")} → ${d("cer_after")}, 전문용어 ${d("term_before")} → ${d("term_after")}`
    : better ? `로컬 LLM 교정으로 CER ${d("cer_before")} → ${d("cer_after")}, 전문용어 ${d("term_before")} → ${d("term_after")}`
    : `교정 후 CER ${d("cer_before")} → ${d("cer_after")}: 교정이 오류를 줄이지 못했다`;
  s.addText(title, { placeholder: "title" });
  image(s, chart("cer_before_after.png"), 0.5, 1.25, 5.6, 3.35, "[차트: 교정 전·후 CER — 측정 후 charts/cer_before_after.png]");
  stat(s, 6.4, 1.25, 3.1, `${d("term_before")} → ${d("term_after")}`, "전문용어 정확도 (교정 전 → 후)", HEX.accent1);
  const small = [["improved", "좋아진 샘플", HEX.accent1], ["same", "그대로", HEX.accent4], ["worse", "나빠진 샘플", HEX.accent2]];
  small.forEach(([k, label, color], i) => {
    const x = 6.4 + i * 1.05;
    card(s, x, 2.55, 1.0, 1.0);
    s.addText(d(k), { x: x + 0.05, y: 2.62, w: 0.9, h: 0.5, fontSize: 18, bold: true, color, align: "center", margin: 0, isTextBox: true, fit: "shrink" });
    s.addText(label, { x: x + 0.05, y: 3.12, w: 0.9, h: 0.35, fontSize: 10, color: HEX.dk1, align: "center", margin: 0, isTextBox: true });
  });
  card(s, 6.4, 3.7, 3.1, 0.9);
  s.addText([{ text: `참고선: 데이터셋 공식 CER ${d("baseline_cer")}`, options: { bold: true, breakLine: true } },
             { text: "이 데이터로 학습한 모델 기준. 우리는 학습 없는 범용 로컬 모델", options: {} }],
    { x: 6.55, y: 3.75, w: 2.85, h: 0.8, fontSize: 10, color: HEX.dk1, valign: "middle", margin: 0, isTextBox: true });
  s.addText(`넓게 자른 구간 기준 · 발화만 자른 구간: CER ${d("cer_before_utt")} → ${d("cer_after_utt")}, 전문용어 ${d("term_before_utt")} → ${d("term_after_utt")} · 띄어쓰기 무시 CER ${d("cer_ns_before")} → ${d("cer_ns_after")}`,
    { x: 0.5, y: 4.8, w: 9, h: 0.3, fontSize: 10, color: HEX.accent4, margin: 0, isTextBox: true, fit: "shrink" });
  addNotes(s, {
    title: "4. 결과① 정확도·교정 효과", seconds: 80,
    message: HAS ? `CER ${d("cer_before")} → ${d("cer_after")}, 전문용어 정확도 ${d("term_before")} → ${d("term_after")}.` : "정확도 결과는 측정 후 채운다 (현재 TBD).",
    script: `전체 샘플을 합쳐서 계산한 글자 오류율은 교정 전 ${d("cer_before")}, 교정 후 ${d("cer_after")}입니다. 변화량은 ${d("cer_delta")}입니다. `
      + `저희가 가장 보고 싶었던 전문용어 정확도는 교정 전 ${d("term_before")}에서 교정 후 ${d("term_after")}가 됐습니다. `
      + `샘플 단위로 보면 좋아진 샘플이 ${d("improved")}, 그대로가 ${d("same")}, 나빠진 샘플이 ${d("worse")}입니다. `
      + `참고로 이 데이터셋의 공식 기준 CER은 ${d("baseline_cer")}인데, 이건 이 데이터로 직접 학습시킨 모델의 성능입니다. 저희는 따로 학습하지 않은 범용 모델을 PC에서 그대로 돌린 결과라는 점을 감안해 주세요. `
      + `교정은 STT가 자신 없다고 표시한 ${d("lowconf_seg")}의 구간에만 적용됐습니다. `
      + `여기까지는 실제 녹음에 가까운 '넓게' 버전 결과이고, 말한 부분만 이어 붙인 버전에서는 CER이 ${d("cer_before_utt")}에서 ${d("cer_after_utt")}, 전문용어 정확도가 ${d("term_before_utt")}에서 ${d("term_after_utt")}였습니다.`,
    qa: [["클라우드 STT와 정확도 비교는 왜 없나?", "중간 단계에서는 실제 클라우드 호출 없이 공개 단가로 비용만 추정했습니다. 또 데이터 이용 조건상 이 데이터를 해외 서버의 클라우드 API로 보낼 수 없어서, 클라우드 정확도 비교는 직접 녹음한 강의 샘플로 클라우드 모드를 붙인 뒤 최종 발표에서 보여드립니다."],
         ["공식 기준 CER보다 높으면 성능이 나쁜 것 아닌가?", `공식 ${d("baseline_cer")}는 이 데이터셋 전체로 학습한 모델이라 같은 조건이 아닙니다. 저희 목표는 학습 없이 일반 PC에서 돌리면서, 의심 구간 교정과 용어 목록으로 오류를 줄이는 것입니다.`],
         ["나빠진 샘플은 왜 생기나?", "LLM이 맞는 문장을 다른 표현으로 바꾸는 과교정이 주원인으로 보고 있습니다. 슬라이드 7에서 실제 사례를 보여드립니다."]],
  });
}

// ---------- 5. 결과② 속도·리소스 ----------
{
  const s = pres.addSlide({ masterName: "CONTENT" });
  const rtf = num("rtf_total");
  const title = rtf === null ? `속도·메모리: 측정 대기 — RTF ${d("rtf_total")}, 피크 RAM ${d("ram_llm")}`
    : rtf < 1 ? `GPU 없는 PC에서도 오디오 길이보다 빠르게 처리 (RTF ${d("rtf_total")})`
    : `처리에 오디오 길이의 ${d("rtf_total")}배 시간 — 실시간보다 느리다`;
  s.addText(title, { placeholder: "title" });
  stat(s, 0.5, 1.25, 2.1, d("rtf_stt"), "RTF — STT");
  stat(s, 2.75, 1.25, 2.1, d("rtf_llm"), "RTF — LLM 교정");
  stat(s, 0.5, 2.55, 2.1, d("ram_stt"), "피크 RAM — STT");
  stat(s, 2.75, 2.55, 2.1, d("ram_llm"), "피크 RAM — LLM");
  stat(s, 0.5, 3.85, 2.1, d("vram_stt"), "피크 VRAM — STT");
  stat(s, 2.75, 3.85, 2.1, d("stt_load"), "모델 로딩 (1회)");
  image(s, chart("rtf_distribution.png"), 5.1, 1.25, 4.4, 3.75, "[차트: 샘플별 RTF 분포 — 측정 후 charts/rtf_distribution.png]");
  addNotes(s, {
    title: "5. 결과② 속도·리소스", seconds: 70,
    message: rtf === null ? "속도·메모리 결과는 측정 후 채운다 (현재 TBD)." : `RTF ${d("rtf_total")} — ${rtf < 1 ? "실시간보다 빠르다" : "실시간보다 느리다"}.`,
    script: `속도는 처리 시간을 오디오 길이로 나눈 RTF로 봤습니다. STT만 ${d("rtf_stt")}, LLM 교정까지 더하면 ${d("rtf_total")}입니다. `
      + (rtf === null ? "" : rtf < 1 ? "1보다 작으니 녹음 길이보다 빨리 끝난다는 뜻입니다. " : "1보다 크니 녹음 길이보다 오래 걸린다는 뜻이고, 이 부분이 개선 과제입니다. ")
      + `메모리는 STT 단계에서 최대 ${d("ram_stt")}, LLM 단계에서 최대 ${d("ram_llm")}를 썼습니다. `
      + `모델을 처음 올리는 데 STT ${d("stt_load")}, LLM ${d("llm_load")}가 한 번 걸리고, 이 시간은 샘플별 시간에 넣지 않았습니다. `
      + "측정한 PC 사양은 결과 시트의 환경 탭에 기록했습니다.",
    qa: [["측정 PC 사양은?", "결과 시트 '환경·가정·출처' 탭에 CPU, RAM, GPU, 모델 버전과 양자화까지 기록했습니다."],
         ["더 빠르게 할 수 있나?", "Whisper를 float16/양자화하거나 GPU를 쓰면 줄일 수 있고, 저신뢰 구간 비율을 낮추면 LLM 시간도 비례해서 줄어듭니다."]],
  });
}

// ---------- 6. 결과③ 비용 ----------
{
  const s = pres.addSlide({ masterName: "CONTENT" });
  const provs = N.providers.filter((k) => typeof N[k].value === "number");
  const maxK = provs.reduce((a, k) => (N[k].value > N[a].value ? k : a), provs[0]);
  s.addText(`클라우드는 1시간에 ${d("cloud_min")}~${d(maxK)}, 로컬은 전기요금뿐`, { placeholder: "title" });
  image(s, chart("cost_per_hour.png"), 0.5, 1.2, 5.5, 3.45, "[차트: 1시간당 비용 비교]");
  stat(s, 6.25, 1.2, 3.25, `RTF ${d("breakeven_min")} 이하`, "이면 로컬 전기요금이 최저가 클라우드보다 쌈", HEX.accent2);
  card(s, 6.25, 2.5, 3.25, 2.15);
  s.addText([
    { text: `월 ${d("hours_month")}시간 사용 시`, options: { bold: true, breakLine: true } },
    { text: `Google: ${d("cloud_month")}`, options: { bullet: true, breakLine: true } },
    { text: `최저가 클라우드: ${d("cloud_min_month")}`, options: { bullet: true, breakLine: true } },
    { text: `우리 로컬: ${d("local_month")}`, options: { bullet: true, breakLine: true } },
    { text: `하이브리드: ${d("hybrid_month")}`, options: { bullet: true } },
  ], { x: 6.4, y: 2.6, w: 3.0, h: 1.95, fontSize: 12, color: HEX.dk1, valign: "top", paraSpaceAfter: 4, margin: 0, isTextBox: true });
  s.addText(`하이브리드는 저신뢰 구간(${d("lowconf_time")})만 클라우드로 보내므로 클라우드 비용이 그 비율만큼만 든다. 하드웨어 구매비 제외`,
    { x: 0.5, y: 4.75, w: 9, h: 0.35, fontSize: 11, color: HEX.accent4, margin: 0, isTextBox: true });
  addNotes(s, {
    title: "6. 결과③ 비용 (시장성 핵심)", seconds: 80,
    message: `클라우드 STT는 오디오 1시간에 ${d("cloud_min")}~${d(maxK)}, 로컬은 전기요금만 든다.`,
    script: `이번 발표에서 가장 중요한 비용입니다. 모든 방식을 오디오 1시간 받아쓰는 비용으로 맞췄습니다. 클라우드 STT는 공개 단가 기준으로 가장 싼 곳이 ${d("cloud_min")}, 비싼 곳이 ${d(maxK)}입니다. 저희가 공식 페이지에서 단가를 직접 확인한 Google은 ${d("prov0")}입니다. `
      + `로컬은 처리하는 동안의 전기요금만 듭니다. 노트북 ${d("watt")}와트, 가정용 전기요금 kWh당 ${d("kwh")}로 계산하면 RTF가 1일 때 1시간에 ${d("per_rtf")}입니다. `
      + `거꾸로 말하면 처리 속도가 오디오 길이의 ${d("breakeven_min")}배보다 느려지지만 않으면 가장 싼 클라우드보다도 쌉니다. 실측한 저희 로컬 비용은 1시간에 ${d("cost_local")}입니다. `
      + `대학생이 강의를 월 ${d("hours_month")}시간 녹음한다고 하면 Google 기준 한 달 ${d("cloud_month")}, 저희 방식은 ${d("local_month")}입니다. `
      + `하이브리드는 STT는 로컬로 하고 자신 없는 구간만 클라우드에 보내는 방식입니다. 저신뢰 구간 비율이 ${d("lowconf_time")}이므로 클라우드 비용도 그만큼만 듭니다. 즉 저신뢰 구간을 잘 고를수록 비용이 바로 줄어드는 구조입니다.`,
    qa: [["하드웨어 비용은 왜 빠졌나?", "이미 가진 PC를 쓰는 사용자를 전제로 했기 때문입니다. 새로 사야 한다면 PC 가격을 사용 기간으로 나눈 감가상각을 더해야 하고, 그 경우 사용량이 적으면 클라우드가 유리할 수 있습니다. 이 가정은 결과 시트 비용 탭에 명시했습니다."],
         ["클로바노트는 무료인데 비교하면?", `클로바노트 개인 무료 제공은 월 ${d("clova_free")}분, 동의하면 ${d("clova_free_max")}분으로 알려져 있습니다(2차 출처). 월 ${d("hours_month")}시간이면 ${d("clova_need")}분이라 ${d("clova_over")}분이 넘고, 개인용 추가 구매가 없다고 안내돼 초과분은 다른 유료 서비스를 써야 합니다. 저희는 사용 시간 제한이 없고 오디오가 밖으로 나가지 않습니다.`],
         ["구간별로 보내면 손해 아닌가?", `맞습니다. AWS처럼 요청당 최소 15초를 과금하면 짧은 구간을 따로 보낼 때 손해가 커서 하이브리드 구간별 비용이 1시간에 ${d("hybrid_seg_aws")}가 됩니다. 그래서 구간을 묶어서 한 번에 보내는 방식을 기준으로 계산했습니다.`],
         ["단가는 믿을 만한가?", "Google은 공식 페이지에서 직접 확인했고, 나머지는 공식 페이지 인용이나 2차 출처라 결과 시트에 확인 수준과 URL, 조사일을 모두 적었습니다. CLOVA Speech는 단가가 콘솔에서만 공개돼 미확인으로 남겼습니다."]],
  });
}

// ---------- 7. 결과에 따른 분기 ----------
{
  const s = pres.addSlide({ masterName: "CONTENT" });
  const ex = N.examples;
  const caseCard = (x, label, e, color) => {
    card(s, x, 1.25, 4.4, 3.35);
    s.addText(label, { x: x + 0.2, y: 1.35, w: 4.0, h: 0.35, fontSize: 14, bold: true, color, margin: 0, isTextBox: true });
    const body = e ? [
      { text: "정답(앞부분)  ", options: { bold: true } }, { text: e.ref, options: { breakLine: true } },
      { text: "STT 구간  ", options: { bold: true } }, { text: e.stt, options: { breakLine: true } },
      { text: "교정  ", options: { bold: true } }, { text: e.corrected },
    ] : [{ text: HAS ? "해당하는 샘플 없음" : "측정 후 '오류 사례' 시트에서 자동으로 채움 (TBD)" }];
    s.addText(body, { x: x + 0.2, y: 1.8, w: 4.0, h: 2.7, fontSize: 12, color: HEX.dk1, valign: "top", paraSpaceAfter: 6, margin: 0, isTextBox: true, fit: "shrink" });
  };
  let message, script, title;
  if (N.branch === "conclusion") {
    title = `핵심 성과: 교정이 개선 ${d("improved")} vs 악화 ${d("worse")}로 오류를 줄였다`;
    caseCard(0.5, "성공 사례", ex["개선"][0], HEX.accent1);
    caseCard(5.1, "실패 사례", ex["악화"][0], HEX.accent2);
    message = "결론형: 교정 후 CER이 내려갔고 개선 샘플이 악화보다 많다.";
    script = `정리하면, 교정 후 CER이 ${d("cer_before")}에서 ${d("cer_after")}로 내려갔고, 좋아진 샘플이 ${d("improved")}, 나빠진 샘플이 ${d("worse")}로 개선이 더 많았습니다. `
      + "왼쪽은 성공 사례로, STT가 비슷한 발음의 다른 말로 적은 부분을 문맥을 보고 바로잡았습니다. 오른쪽은 실패 사례로, 맞게 적힌 문장을 다른 표현으로 바꾼 과교정입니다. 이 실패 유형을 줄이는 것이 다음 과제입니다.";
  } else {
    title = N.branch === "analysis" ? "교정 효과가 아직 약하다 — 악화 원인과 개선 방향" : "교정 사례와 원인 분석 (측정 후 결론형/분석형 확정)";
    caseCard(0.5, "악화 사례", ex["악화"][0], HEX.accent2);
    card(s, 5.1, 1.25, 4.4, 3.35);
    s.addText("원인 가설 → 개선 방향", { x: 5.3, y: 1.35, w: 4.0, h: 0.35, fontSize: 14, bold: true, color: C.accent1, margin: 0, isTextBox: true });
    const items = ["저신뢰 기준이 파일 안 상대 순위 → 멀쩡한 구간도 교정 대상 → 절대 임계값 도입",
      "LLM 과교정(맞는 표현을 바꿈) → 바꾼 글자 수 제한, 후보만 제시",
      "문맥이 앞뒤 한 구간뿐 → 문맥 확대, 강의 자료 용어 목록"];
    s.addText(items.map((t, k) => ({ text: t, options: { bullet: true, breakLine: k < items.length - 1 } })),
      { x: 5.3, y: 1.8, w: 4.0, h: 2.7, fontSize: 12, color: HEX.dk1, valign: "top", paraSpaceAfter: 8, margin: 0, isTextBox: true });
    message = N.branch === "analysis" ? "분석형: 교정이 전체 오류를 줄이지 못했고, 원인을 가설로 정리했다." : "측정 전: 결과가 나오면 결론형(성과+사례) 또는 분석형(원인+방향)으로 확정한다.";
    script = `교정 후 CER은 ${d("cer_before")}에서 ${d("cer_after")}로, 좋아진 샘플 ${d("improved")}, 나빠진 샘플 ${d("worse")}입니다. `
      + "왼쪽은 교정이 오히려 나빠진 사례입니다. 원인을 세 가지로 보고 있습니다. 첫째, 지금 STT는 파일 안에서 상대적으로 자신 없는 절반을 무조건 교정 대상으로 고르기 때문에 멀쩡한 구간도 LLM에 들어갑니다. 둘째, LLM이 맞는 문장을 다른 표현으로 바꾸는 과교정이 있습니다. 셋째, 문맥이 앞뒤 한 구간뿐이라 판단 근거가 부족합니다. 각각 절대 임계값, 변경량 제한, 문맥과 용어 목록 확대로 개선하겠습니다.";
  }
  s.addText(title, { placeholder: "title" });
  addNotes(s, { title: "7. 결과에 따른 분기", seconds: 70, message, script,
    qa: [["상대 순위로 저신뢰를 고르는 이유는?", "파일마다 점수 분포가 달라 고정 임계값을 정하기 어려워서 1차 구현은 상대 순위로 했습니다. 측정 결과를 바탕으로 절대 임계값을 정하는 실험(평가 스크립트의 --nll-threshold 옵션)을 진행합니다."]] });
}

// ---------- 8. 향후 계획 ----------
{
  const s = pres.addSlide({ masterName: "CONTENT" });
  s.addText("다음 목표: 전문용어를 스스로 찾고, 클라우드와 실측으로 겨룬다", { placeholder: "title" });
  const steps = [
    ["중간발표 (10/16)", "MVP + 첫 실측", "세 파트 단독 동작, 정확도·속도·비용 측정"],
    ["다음 단계", "앱에서 실제 연결", "STT 출력 형식 통일, 앱이 실제 STT·교정 호출, 저신뢰 기준 개선"],
    ["그다음", "문서 기반 용어 추출", "강의 자료 PDF에서 용어·고유명사 자동 추출(RAG)"],
    ["최종 발표", "클라우드 모드 + 데모", "직접 녹음한 강의로 클라우드와 정확도·비용 실측 비교, 앱 시연"],
  ];
  s.addShape(pres.shapes.LINE, { x: 0.9, y: 2.05, w: 8.2, h: 0, line: { color: HEX.accent4, width: 1.5 } });
  steps.forEach(([when, what, detail], i) => {
    const x = 0.5 + i * 2.3;
    s.addShape(pres.shapes.OVAL, { x: x + 0.3, y: 1.9, w: 0.3, h: 0.3, fill: { color: i < 1 ? HEX.accent1 : HEX.accent2 }, line: { color: HEX.lt1, width: 2 } });
    s.addText(when, { x, y: 1.35, w: 2.1, h: 0.4, fontSize: 14, bold: true, color: C.text2, margin: 0, isTextBox: true });
    card(s, x, 2.45, 2.1, 2.1);
    s.addText([{ text: what, options: { bold: true, fontSize: 14, breakLine: true } }, { text: detail, options: { fontSize: 12 } }],
      { x: x + 0.15, y: 2.55, w: 1.8, h: 1.9, color: HEX.dk1, valign: "top", paraSpaceAfter: 6, margin: 0, isTextBox: true });
  });
  addNotes(s, {
    title: "8. 향후 계획", seconds: 50,
    message: "남은 일은 실제 연결, 문서 기반 용어 추출, 클라우드와의 실측 비교다.",
    script: "앞으로의 계획입니다. 오늘까지 세 파트가 각자 동작하고, 같은 기준으로 정확도·속도·비용을 처음 측정했습니다. "
      + "다음 단계는 앱에서 실제 STT와 교정을 부르도록 연결하는 것입니다. STT 출력 형식을 앱 형식으로 맞추고, 오늘 결과를 바탕으로 저신뢰 구간을 고르는 기준도 개선하겠습니다. "
      + "그다음에는 강의 자료 PDF에서 전문용어와 고유명사를 자동으로 뽑아 교정에 쓰는 기능을 만들고, "
      + "최종 발표에서는 클라우드 모드를 붙여 직접 녹음한 강의로 클라우드와 정확도·비용을 실제로 비교하고 앱을 시연하겠습니다. 감사합니다.",
    qa: [["최종 발표 일정은?", "최종 발표 날짜는 학과 일정 확정 후 반영합니다 (TBD)."]],
  });
}

// ---------- 9. Q&A ----------
{
  const s = pres.addSlide({ masterName: "DARK" });
  s.addText("질문 받겠습니다", { placeholder: "title" });
  s.addText("결과 시트: midterm_eval/deliverables/results.xlsx · 평가 코드: midterm_eval/scripts/", { placeholder: "body" });
  addNotes(s, { title: "9. Q&A", seconds: 0, message: "예상 질문은 각 슬라이드 메모 참고.", script: "질문 받겠습니다.", qa: [] });
}

// ---------- 저장 ----------
(async () => {
  fs.mkdirSync(OUT, { recursive: true });
  const file = path.join(OUT, "midterm.pptx");
  await pres.writeFile({ fileName: file });
  const skill = process.env.PPTX_SKILL_DIR;
  if (skill) {
    const { applyTheme } = require(path.join(skill, "scripts", "apply_theme.js"));
    await applyTheme(file, THEME);
  }
  // 발표자 메모 마크다운
  const total = notes.reduce((a, n) => a + n.seconds, 0);
  const md = [
    "# 발표자 메모 — 캡스톤 5조 중간발표", "",
    `> 숫자는 모두 \`results.xlsx\`에서 자동으로 가져왔다 (대조표: number_check.md). 측정 전 값은 TBD. 생성: make_deck.js`, "",
    "## 슬라이드별 예상 소요 시간", "", "| 슬라이드 | 시간 |", "|---|---|",
    ...notes.filter((n) => n.seconds).map((n) => `| ${n.title} | ${n.seconds}초 |`),
    `| **합계** | **${Math.floor(total / 60)}분 ${total % 60}초** (목표 8~12분) |`, "",
    ...notes.flatMap((n) => [
      `## ${n.title}${n.seconds ? ` (${n.seconds}초)` : ""}`, "", `**핵심 메시지**: ${n.message}`, "", "**대본**", "", n.script, "",
      ...(n.qa.length ? ["**예상 질문**", "", ...n.qa.flatMap(([q, a]) => [`- **Q. ${q}**`, `  A. ${a}`]), ""] : []),
    ]),
  ].join("\n");
  fs.writeFileSync(path.join(OUT, "speaker_notes.md"), md);
  console.log(`저장: ${file}, speaker_notes.md (분기: ${N.branch}, 발화 합계 ${total}초)`);
})();
