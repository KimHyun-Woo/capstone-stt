import { $, percent } from "./common.js";

// Count each instant on the original timeline once, including reused attempts.
function attemptedCoverage(windows, duration) {
  if (!(duration > 0)) return null;
  const ranges = windows.filter(window => window.attempted).map(window => window.target);
  let covered = 0, end = 0;
  for (const target of ranges.sort((a, b) => a.start_ms - b.start_ms)) {
    if (!Number.isFinite(target.start_ms) || !Number.isFinite(target.end_ms) ||
        target.start_ms < 0 || target.start_ms >= target.end_ms) return null;
    const next = Math.min(target.end_ms, duration);
    covered += Math.max(0, next - Math.max(end, target.start_ms));
    end = Math.max(end, next);
  }
  return covered / duration;
}

export function initHybridSummary() {
  const panel = $("hybrid-summary"), list = $("segments-list");
  const buttons = panel.querySelectorAll("[data-summary-key]");
  const filters = $("review-filters");
  const chips = filters.querySelectorAll("[data-filter]");
  let groups = {}, active = "local";

  function filter(key, navigate, targetId) {
    active = key;
    const ids = groups[key];
    for (const item of list.children) item.hidden = !ids.has(item.dataset.segmentId);
    for (const button of buttons) button.setAttribute("aria-pressed", String(button.dataset.summaryKey === key));
    for (const chip of chips) chip.setAttribute("aria-pressed", String(chip.dataset.filter === key));
    const selected = filters.querySelector('[aria-pressed="true"]') || panel.querySelector('[aria-pressed="true"]');
    $("segment-count").textContent = key === "local" ? `${ids.size}개`
      : `${selected.querySelector("span").textContent} · ${ids.size}/${groups.local.size}개`;
    if (navigate) {
      list.closest("details").open = true;
      const target = targetId == null ? list.querySelector("li:not([hidden])")
        : Array.from(list.children).find(row => row.dataset.segmentId === String(targetId));
      target?.focus();
    }
  }
  for (const button of buttons) button.addEventListener("click", () => filter(button.dataset.summaryKey, true));
  for (const chip of chips) chip.addEventListener("click", () => filter(chip.dataset.filter, true));

  return (job, collection) => {
    const { segments, clova, llm } = collection;
    const windows = clova?.windows;
    const recorded = Array.isArray(windows);
    const attemptsKnown = recorded && windows.every(window => typeof window.attempted === "boolean");
    const mock = job.pipeline_mode === "mock";
    const riskWarning = (collection.warnings || []).some(warning => warning.stage === "llm_risk") ||
      job.warnings?.some(warning => warning.stage === "llm_risk");
    let cloudStatus = "기록 없음";
    if (mock || job.cloud_stt_provider === "none") cloudStatus = "사용 안 함";
    else if (riskWarning && !recorded) cloudStatus = "미실행";
    const assessed = segments.filter(segment => segment.llm_assessment);
    const suspectKnown = !!llm || (segments.length > 0 && assessed.length === segments.length);
    const provider = llm?.provider || job.llm_provider;
    const providerLabel = {ollama: "Ollama", vertex_gemini: "Vertex Gemini"}[provider] || (provider === "none" ? null : provider);
    const llmStatus = riskWarning ? "판별 실패" : mock || provider === "none" ? "사용 안 함" : "기록 없음";
    const windowIds = entries => new Set(entries.map(window => String(window.target.segment_id)));
    groups = {
      local: new Set(segments.map(segment => String(segment.segment_id))),
      changed: new Set(segments.filter(s => s.local_text !== s.text).map(s => String(s.segment_id))),
      failed: recorded ? windowIds(windows.filter(w => ["failed", "mapping_failed", "unconfirmed"].includes(w.state))) : null,
      selected: recorded ? windowIds(windows) : null,
      attempted: attemptsKnown ? windowIds(windows.filter(window => window.attempted)) : null,
      replaced: recorded ? windowIds(windows.filter(window => window.state === "replaced")) : null,
      suspect: suspectKnown ? new Set(assessed.filter(s => s.llm_assessment.spans.length).map(s => String(s.segment_id))) : null,
    };
    const brief = [];
    if (groups.changed.size) brief.push(`문장 변경 ${groups.changed.size}`);
    if (groups.suspect?.size) brief.push(`LLM 의심 ${groups.suspect.size}`);
    $("review-brief").textContent = brief.join(" · ");
    for (const button of buttons) {
      const key = button.dataset.summaryKey, ids = groups[key];
      if (key === "local") button.querySelector("span").textContent = mock ? "모의 전사" : "로컬 전사";
      if (key === "suspect") button.querySelector("span").textContent = providerLabel ? `${providerLabel} 의심` : "LLM 의심";
      button.querySelector("strong").textContent = ids ? `${ids.size}구간` : key === "suspect" ? llmStatus : cloudStatus;
      button.disabled = !ids?.size;
    }
    for (const chip of chips) {
      const key = chip.dataset.filter, ids = groups[key];
      chip.querySelector("strong").textContent = ids ? String(ids.size) : key === "suspect" ? llmStatus : cloudStatus;
      chip.disabled = !ids?.size;
    }
    filters.hidden = false;
    const warned = windowIds((windows || []).filter(w => ["failed", "mapping_failed", "unconfirmed", "not_sent"].includes(w.state)));
    for (const entry of llm?.position_filter?.segments || []) warned.add(String(entry.segment_id));
    const firstWarning = segments.find(s => warned.has(String(s.segment_id)) || s.source === "retranscription_failed");
    const jump = $("review-warning");
    jump.hidden = !firstWarning;
    jump.onclick = firstWarning ? () => {
      const id = String(firstWarning.segment_id);
      filter(groups.failed?.has(id) ? "failed" : "local", true, id);
    } : null;
    const coverage = attemptsKnown ? attemptedCoverage(windows, job.duration_ms) : null;
    $("hybrid-coverage").textContent = coverage == null ? cloudStatus : percent(coverage);
    const meter = $("hybrid-meter");
    meter.hidden = coverage == null;
    if (coverage != null) meter.value = coverage;
    const newAttempts = $("hybrid-new-attempts");
    newAttempts.hidden = !job.parent_job_id && clova?.transfer_mode !== "concatenated";
    if (!newAttempts.hidden) {
      const count = Number.isInteger(clova?.new_attempts) ? `${clova.new_attempts}회` : cloudStatus;
      newAttempts.textContent = clova?.transfer_mode === "concatenated"
        ? `선택 구간 연결 · 원본 ${windows.length}구간 · 이번 실행 요청 ${count} · 예상 ${clova.new_estimated_units}단위`
        : `이번 실행의 신규 CLOVA 시도 · ${count}`;
    }
    filter(groups[active]?.size ? active : "local", false);
    panel.hidden = false;
    return id => filter(groups[active].has(id) ? active : "local", true, id);
  };
}
