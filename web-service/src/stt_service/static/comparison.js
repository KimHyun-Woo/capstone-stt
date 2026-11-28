import { $, duration, json, timecode } from "./common.js";

const number = new Intl.NumberFormat("ko-KR", {maximumFractionDigits: 2});
const preciseNumber = new Intl.NumberFormat("ko-KR", {maximumFractionDigits: 4});
const ratio = value => number.format(value * 100) + "%";

function rows(id, entries) {
  const list = $(id);
  list.replaceChildren();
  for (const [name, value] of entries) {
    const row = document.createElement("div"), term = document.createElement("dt"), detail = document.createElement("dd");
    term.textContent = name; detail.textContent = value;
    row.append(term, detail); list.append(row);
  }
}

export function initComparison(path, jobNow) {
  const entry = $("open-comparison"), view = $("comparison-view"), detail = $("job-detail-view");
  let position = 0, navigate, request = 0;
  function back() {
    request++;
    view.hidden = true;
    detail.hidden = false;
    entry.focus({preventScroll:true});
    window.scrollTo({top:position, behavior:"instant"});
  }
  $("comparison-back").onclick = back;

  function render(data, job) {
    const {cost, quality, changes} = data;
    const money = value => {
      if (value == null) return "미산정";
      const amount = Number(value);
      const formatter = cost.currency !== "KRW" && amount !== 0 && Math.abs(amount) < 0.01 ? preciseNumber : number;
      return formatter.format(amount) + (cost.currency === "KRW" ? "원" : " " + cost.currency);
    };
    const saving = Number(cost.savings);
    $("comparison-cost").textContent = cost.savings == null ? cost.reason
      : (saving < 0 ? "예상 추가 비용 " : "예상 절감액 ") + money(Math.abs(saving));
    $("comparison-cost-note").textContent = [
      cost.savings_ratio == null ? (cost.savings != null ? cost.reason : "") :
        (saving < 0 ? "추가 비용률 " : "절감률 ") + ratio(Math.abs(cost.savings_ratio)),
      cost.effective_date ? "단가 기준 " + cost.effective_date : "",
      cost.source === "server" && cost.currency ? "서버 설정 단가" : cost.source === "job" ? "작업별 단가" : "",
    ].filter(Boolean).join(" · ");
    const amounts = [["전체 CLOVA 예상액", money(cost.full)], ["하이브리드 예상액", money(cost.hybrid)],
      ["선택 구간 CLOVA", money(cost.clova)], ["유료 LLM", money(cost.llm)], ["원본 음성", duration(job.duration_ms)]];
    if (job.metrics?.retranscription_ratio != null) amounts.push(["결과에 기록된 시도 구간", job.metrics.attempted_window_count + "개"]);
    rows("comparison-amounts", amounts);
    const delta = quality.final_cer - quality.local_cer;
    $("comparison-quality").textContent = quality.reason || (delta === 0 ? "CER 변화 없음" :
      number.format(Math.abs(delta) * 100) + "%p " + (delta < 0 ? "감소" : "증가"));
    rows("comparison-cers", [["로컬 CER", quality.local_cer == null ? "미측정" : ratio(quality.local_cer)],
      ["최종 CER", quality.final_cer == null ? "미측정" : ratio(quality.final_cer)]]);
    $("comparison-count").textContent = changes.length + "개";
    $("comparison-empty").hidden = changes.length !== 0;
    const list = $("comparison-changes"), items = document.createDocumentFragment();
    for (const s of changes) {
      const row = document.createElement("li"), button = document.createElement("button");
      button.type = "button"; button.className = "button quiet small"; button.disabled = !navigate;
      button.textContent = timecode(s.start_ms) + " – " + timecode(s.end_ms) + " · 구간 열기";
      button.onclick = () => { back(); navigate(s.segment_id); };
      row.append(button);
      const pair = document.createElement("dl"); pair.className = "review-pair";
      for (const [name,text] of [["로컬 원문", s.local_text], ["최종문", s.text]]) {
        const col = document.createElement("div"), dt = document.createElement("dt"), dd = document.createElement("dd");
        dt.textContent = name; dd.textContent = text; col.append(dt, dd); pair.append(col);
      }
      row.append(pair); items.append(row);
    }
    list.replaceChildren(items);
  }
  async function load() {
    const token = ++request;
    $("comparison-notice").textContent = "비교 자료를 확인하고 있습니다.";
    $("comparison-retry").hidden = $("comparison-data").hidden = true;
    try {
      const data = await json(path + "/comparison");
      if (token !== request) return;
      render(data, jobNow());
      $("comparison-notice").textContent = "";
      $("comparison-data").hidden = false;
    } catch (error) {
      if (token !== request) return;
      $("comparison-notice").textContent = error.message;
      $("comparison-retry").hidden = false;
    }
  }
  entry.onclick = () => {
    const job = jobNow();
    position = window.scrollY;
    $("comparison-file").textContent = job.original_filename;
    $("comparison-state").textContent = $("job-state").textContent;
    $("comparison-scope").textContent = (job.pipeline_mode === "mock" ? " · 모의 예시" : "") + (job.parent_job_id ? " · 재개 포함" : "");
    detail.hidden = true; view.hidden = false;
    $("comparison-title").focus();
    view.scrollIntoView({block:"start"});
    load();
  };
  $("comparison-retry").onclick = load;
  return fn => {
    navigate = fn;
    $("comparison-changes").querySelectorAll("button").forEach(button => { button.disabled = false; });
  };
}
