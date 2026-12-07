import { $, duration, json, money, showEstimatedCost, timecode } from "./common.js";
import { renderTextDiff } from "./text-diff.js";

const number = new Intl.NumberFormat("ko-KR", {maximumFractionDigits: 2});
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
    showEstimatedCost($("job-cost"), cost);
    const amount = value => money(value, cost.currency);
    const saving = Number(cost.savings);
    const audio = data.audio;
    const partialAmount = usage =>
      cost.source === "server" && cost.currency && usage && usage.amount == null && usage.known_amount != null && usage.incomplete_usage > 0;
    const hasPartialTotal = cost.savings == null && (partialAmount(audio?.cumulative) || (cost.known_hybrid != null && cost.currency));
    $("comparison-cost").textContent = cost.savings != null
      ? (saving < 0 ? "예상 추가 비용 " : "예상 절감액 ") + amount(Math.abs(saving))
      : hasPartialTotal
        ? "예상 비용 " + amount(cost.known_hybrid ?? audio.cumulative.known_amount) + " + α"
        : cost.reason;
    const partialNote = partialAmount(audio?.cumulative)
      ? `토큰 미확인 ${audio.cumulative.incomplete_usage}/${audio.cumulative.requests}회`
      : (hasPartialTotal ? cost.reason : "");
    $("comparison-cost-note").textContent = [
      cost.savings_ratio == null ? (cost.savings != null ? cost.reason : partialNote) :
        (saving < 0 ? "추가 비용률 " : "절감률 ") + ratio(Math.abs(cost.savings_ratio)),
      cost.effective_date ? "단가 기준 " + cost.effective_date : "",
      cost.source === "server" && cost.currency ? "서버 설정 단가" : cost.source === "job" ? "작업별 단가" : "",
    ].filter(Boolean).join(" · ");
    const vertexAmount = usage => {
      if (!cost.currency && usage.requests === 0 && Number(usage.amount) === 0 && usage.amount != null) {
        return "비용 없음 · 요청 0회";
      }
      if (partialAmount(usage)) return amount(usage.known_amount) + " + α";
      return amount(usage.amount);
    };
    const amounts = audio ? [["전체 CLOVA 예상액", amount(cost.full)],
      ["이번 실행 Vertex 예상액", vertexAmount(audio.current)],
      ["이전 시도 포함 누적 Vertex 예상액", vertexAmount(audio.cumulative)]]
      : [["전체 CLOVA 예상액", amount(cost.full)], ["하이브리드 예상액", amount(cost.hybrid)],
      ["선택 구간 CLOVA", amount(cost.clova)], ["유료 LLM", amount(cost.llm)], ["원본 음성", duration(job.duration_ms)]];
    if (audio) {
      const {current, cumulative} = audio;
      const known = key => {
        const value = cumulative[key];
        return value == null ? "미보고" : value.toLocaleString("ko-KR") + (cumulative.partial_token_fields?.includes(key) ? " (일부 응답)" : "");
      };
      const reuse = audio.reused_pieces == null ? "미기록" : `${audio.reused_pieces}개`;
      amounts.push(["이번 실행", `신규 요청 시도 ${current.requests}회 · 재사용 응답 ${reuse}${audio.reused_final ? " · 최종 결과 재사용" : ""}`],
        ["누적 요청", `총 ${cumulative.requests}회 · 응답 미확인 ${cumulative.unknown_responses}회 · 토큰 사용량 미확인 ${cumulative.incomplete_usage}회`],
        ["보고된 누적 입력 토큰", `${known("prompt_tokens")} · 이 중 오디오 ${known("audio_tokens")}`],
        ["보고된 누적 출력·추론 토큰", `${known("output_tokens")} · 추론 ${known("thoughts_tokens")}`]);
      if (cumulative.amount == null && cumulative.known_amount != null) amounts.push([cost.source === "job" ? "금액이 확인된 실행의 합계" : "확인된 토큰만의 예상액", amount(cumulative.known_amount)]);
      if (cumulative.reason && cumulative.reason !== cost.reason) amounts.push(["누적 예상액 산정 근거", cumulative.reason]);
    }
    if (!audio && job.metrics?.retranscription_ratio != null) amounts.push(["결과에 기록된 시도 구간", job.metrics.attempted_window_count + "개"]);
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
      const diff = renderTextDiff(s.local_text, s.text, "dd");
      for (const [name, dd] of [["로컬 원문", diff.left], ["최종문", diff.right]]) {
        const col = document.createElement("div"), dt = document.createElement("dt");
        dt.textContent = name; col.append(dt, dd); pair.append(col);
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
