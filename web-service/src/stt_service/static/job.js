import { $, api, json, poll, message, badge, duration, llmLabel, localSttLabel, timestamp, timecode, percent, retranscriptionApplied, showEstimatedCost, workerAvailable, showMode } from "./common.js";
import { audioProgress, audioScope, fallbackLabel, reviewLabel, reviewState } from "./audio-review.js";
import { initResume } from "./resume.js";
import { initHybridSummary } from "./hybrid-summary.js";
import { initComparison } from "./comparison.js";
import { initLocalAudio } from "./local-audio.js";
import { initTimeline } from "./timeline.js";
import { initTranscriptReview } from "./transcript-review.js";
import { renderTextDiff } from "./text-diff.js";
import { filterPureFillers } from "./filler-filter.js";

const legacyExclusionLabels = {
  offset_not_integer: "위치 값이 정수가 아님",
  offset_out_of_bounds: "원문 범위를 벗어남",
  offset_empty_or_reversed: "시작·끝 위치가 같거나 역전됨",
};
const spanTextExclusionLabels = {
  offset_not_integer: "문자열이 아닌 위치 값",
  offset_out_of_bounds: "원문에서 찾을 수 없음",
  offset_empty_or_reversed: "빈 위치 문구",
};
const exclusionLabel = (code, policyVersion) =>
  (policyVersion === "span-text-filter-v2" ? spanTextExclusionLabels : legacyExclusionLabels)[code] || "위치 오류";
const excludedCount = (reasons) => reasons.reduce((total, item) => total + item.count, 0);
const clovaLabels = {
  replaced: "CLOVA 결과 채택", empty: "CLOVA 결과 없음 · 원문 유지",
  failed: "CLOVA 호출 실패 · 원문 유지", mapping_failed: "시간 매핑 실패 · 원문 유지",
  not_sent: "CLOVA 미전송 · 원문 유지", unconfirmed: "CLOVA 응답 미확정 · 원문 유지",
};
const stageLabels = {
  input_check: "입력 확인", audio_normalization: "음성 변환", local_transcription: "로컬 전사",
  audio_review: "Gemini 음성 검수", llm_risk: "LLM 위험도 판별", clova_retranscription: "CLOVA 구간 재전사", mock_pipeline: "Mock 처리",
  result_validation: "결과 검증", result_save: "결과 파일·DB 저장",
};

const WINDOWS_RESERVED_NAME = /^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$/i;

function transcriptDownloadName(job, fallbackId, filtered = false) {
  const raw = (job?.original_filename || "").split(/[\\/]/).pop().trim();
  let stem = raw.replace(/\.(wav|flac|mp3|aac|m4a|ogg|opus|webm|mp4|wma|amr)$/i, "");
  if (stem === raw) stem = raw.replace(/\.[a-z][a-z0-9]{1,7}$/i, "");
  stem = stem.replace(/[\x00-\x1f\x7f<>:"/\\|?*]+/g, "_").replace(/\s+/g, " ").replace(/^[ .]+|[ .]+$/g, "");
  if (stem.length > 120) stem = stem.slice(0, 120).replace(/[ .]+$/, "");
  if (stem && WINDOWS_RESERVED_NAME.test(stem.split(".")[0])) stem = `${stem}_transcript`;
  return `${stem || fallbackId}${filtered ? "_망설임제외" : ""}.txt`;
}

function stageLabel(stage, llmProvider) {
  if (stage === "llm_risk" && llmProvider === "vertex_gemini") return "Vertex Gemini 판별";
  if (stage === "llm_risk" && llmProvider === "ollama") return "Ollama 판별";
  return stageLabels[stage] || stage;
}

function tokenUsage(requests, field) {
  const values = requests.map(request => request[field]).filter(value => value != null);
  if (!values.length) return "미보고";
  const sum = values.reduce((total, value) => total + value, 0).toLocaleString("ko-KR");
  return `${sum}${values.length < requests.length ? " (일부 응답)" : ""}`;
}

function waitingForResponse(p) {
  return p?.completed === 0 && (p.batches === 1 || (p.kind === "clova" && p.total === 1));
}

function progressDetail(p, running = true) {
  if (!p) return "";
  if (p.kind === "audio_review") return p.total ? `원래 청크 ${p.total}개 중 ${p.completed}개 검수 결과 확정` : "검수할 청크 없음";
  if (p.kind === "vad") return "말소리가 있는 구간을 찾고 있습니다.";
  const unit = p.kind === "clova" ? "묶음" : "구간";
  if (!p.total) return p.kind === "clova" ? "선택 구간 없음" : "처리할 대상 없음";
  const verb = {whisper: "전사", recheck: "검사", llm: "판별", clova: "처리"}[p.kind];
  const parts = [];
  if (p.kind === "clova") parts.push(`선택 ${p.segments}구간`);
  if (running && waitingForResponse(p)) {
    parts.push(`1묶음 · ${p.kind === "llm" ? p.total + "구간 " : ""}응답 대기 중`);
  } else {
    parts.push(`${p.total}${unit} 중 ${p.completed}${unit} ${verb} 완료`);
  }
  if (p.reused) parts.push(`${p.reused}묶음 재사용`);
  if (p.failed) parts.push(`실패·미확정 ${p.failed}묶음`);
  if (p.not_sent) parts.push(`미전송 ${p.not_sent}묶음`);
  return parts.join(" · ");
}

function highlightOriginal(text, spans) {
  const paragraph = document.createElement("p");
  const ranges = [];
  for (const span of [...spans].sort((a, b) => a.start_char - b.start_char)) {
    const last = ranges.at(-1);
    if (last && span.start_char <= last.end) last.end = Math.max(last.end, span.end_char);
    else ranges.push({ start: span.start_char, end: span.end_char });
  }
  let cursor = 0;
  for (const { start, end } of ranges) {
    paragraph.append(text.slice(cursor, start).join(""));
    const mark = document.createElement("mark");
    mark.textContent = text.slice(start, end).join("");
    paragraph.append(mark);
    cursor = end;
  }
  paragraph.append(text.slice(cursor).join(""));
  return paragraph;
}

function comparisonColumn(label, paragraph) {
  const column = document.createElement("div");
  const heading = document.createElement("h3"); heading.textContent = label;
  column.append(heading, paragraph);
  return column;
}

function qualityRows(metrics) {
  return metrics.map(metric => {
    const row = document.createElement("div");
    const label = document.createElement("dt");
    label.textContent = metric.label;
    const value = document.createElement("dd");
    if (metric.status === "measured") {
      value.textContent = String(metric.value);
      if (metric.unit) value.textContent += metric.unit === "%" ? "%" : ` ${metric.unit}`;
      if (metric.judgment) {
        value.textContent += ` · ${metric.judgment}`;
        row.dataset.judgment = { "경고": "warn", "실패": "fail", "발화 없음": "warn" }[metric.judgment] || "ok";
      }
    } else {
      value.textContent = metric.status === "unavailable" ? "계산 불가" : "미측정";
      if (metric.reason) value.textContent += ` · ${metric.reason}`;
    }
    row.append(label, value);
    return row;
  });
}

function renderQuality(report) {
  const fileMetrics = report?.file_metrics || [];
  const hasSegmentMetrics = !!report?.segment_metrics?.length;
  $("job-quality").hidden = fileMetrics.length === 0 && !hasSegmentMetrics;
  const note = $("quality-note");
  if (fileMetrics.some(metric => metric.key === "transcribed_ratio")) {
    note.textContent = "로컬 전사 기준 · 전사 비율 80% 이상 정상, 50~80% 경고, 50% 미만 실패 · 말소리가 5% 미만이면 발화 없음";
  } else if (fileMetrics.length) note.textContent = "로컬 전사 기준";
  else if (hasSegmentMetrics) note.textContent = "파일 단위 미측정 · 구간 상세에서 확인";
  else note.textContent = "미측정";
  const values = $("quality-values");
  values.replaceChildren(...qualityRows(fileMetrics));
  values.hidden = fileMetrics.length === 0;
}

export function initJob() {
  const id = document.body.dataset.jobId, path = `/v1/jobs/${encodeURIComponent(id)}`;
  const back = document.querySelector(".back-link"), query = new URLSearchParams(location.search);
  if (query.get("from") === "library") {
    query.delete("from"); query.set("locate", id);
    back.href = "/library?" + query;
    back.textContent = "← 전사 보관함으로";
  } else if (query.get("from") === "recent") {
    query.delete("from"); query.set("locate", id);
    back.href = "/?" + query;
  } else back.href = "/" + location.search;
  const resumer = initResume(id);
  const showHybridSummary = initHybridSummary();
  const review = initTranscriptReview();
  const timeline = initTimeline(path);
  let currentJob, resultReady = false, downloading = false, timingRetries = 0, cancelling = false;
  let refreshResults = true, segmentNote = "", segmentWarning = "", suppressResume = false;
  let rawTranscriptText = "", filteredTranscript = { text: "", removedCount: 0, fallbackToRaw: false };
  const updateAudio = initLocalAudio(() => currentJob);
  const bindComparison = initComparison(path, () => currentJob);
  function elapsed(ms) {
    if (ms == null) return "미확인";
    if (ms < 1000) return `${ms.toLocaleString("ko-KR", { maximumFractionDigits: 3 })} ms`;
    if (ms < 60000) return `${(ms / 1000).toFixed(3)}초`;
    return `${Math.floor(ms / 60000)}분 ${(ms % 60000 / 1000).toFixed(2)}초`;
  }
  function renderTimings(job) {
    const report = job.timings;
    $("download-timings").disabled = !report;
    $("timing-queue").textContent = elapsed(report?.queue_wait_ms);
    $("timing-worker").textContent = elapsed(report?.worker_elapsed_ms);
    $("timing-total").textContent = elapsed(report?.total_elapsed_ms);
    $("timings-note").textContent = !report ? "이전 작업에는 단계별 시간 기록이 없습니다." : report.interrupted ? "워커 중단 이전의 기록입니다. 측정을 끝내지 못한 시간은 미확인으로 표시합니다." : report.stages.length ? "실행한 단계만 기록합니다. 워커 처리에는 단계 사이의 검사·기록 시간도 포함됩니다." : job.status === "queued" ? "대기 중입니다. 워커가 시작하면 처리 시간을 기록합니다." : "실행된 워커 처리 단계가 없습니다.";
    const operations = report?.clova_operations || {};
    const labels = { render_wav: "WAV 생성", provider_call: "CLOVA 요청", assign_response: "응답 배정" };
    const breakdown = Object.entries(labels).filter(([key]) => operations[key]).map(([key, label]) =>
      `${label} ${operations[key].calls}회 · ${elapsed(operations[key].elapsed_ms)}`);
    if (report?.max_clova_wav_bytes != null) breakdown.push(`최대 WAV ${(report.max_clova_wav_bytes / 1_000_000).toFixed(2)} MB`);
    message("clova-operation-timings", breakdown.join(" / "));
    const states = { running: "진행 중", completed: "완료", failed: "실패", interrupted: "중단", unavailable: "기록 미완료" };
    const fragment = document.createDocumentFragment();
    for (const stage of report?.stages || []) {
      const row = document.createElement("tr");
      const detail = stage.progress?.kind === "vad" ? "" : progressDetail(stage.progress, stage.status === "running");
      const status = [states[stage.status] || stage.status, detail].filter(Boolean).join(" · ");
      for (const text of [stageLabel(stage.stage, job.llm_provider), status, timestamp(stage.started_at, true), timestamp(stage.completed_at, true), elapsed(stage.elapsed_ms)]) {
        const cell = document.createElement("td"); cell.textContent = text; row.append(cell);
      }
      fragment.append(row);
    }
    for (const unit of report?.reused_units || []) {
      const row = document.createElement("tr");
      for (const text of [`${stageLabel(unit.stage, job.llm_provider)} · ${unit.unit_id}`, "재사용", "—", "—", "실행 안 함"]) {
        const cell = document.createElement("td"); cell.textContent = text; row.append(cell);
      }
      fragment.append(row);
    }
    $("timings-body").replaceChildren(fragment);
    $("timings-table").hidden = !report?.stages.length && !report?.reused_units?.length;
  }
  function timingPending(job) {
    return job.timings?.worker_started_at && !job.timings.worker_completed_at && !job.timings.interrupted && timingRetries++ < 2;
  }
  function waiting() {
    if (currentJob?.status !== "queued") return;
    $("processing-title").textContent = "처리 순서를 기다리고 있습니다";
    $("processing-description").textContent = workerAvailable === false
      ? "처리기가 연결되어 있지 않습니다. 서버에서 별도 워커를 실행하면 순서대로 처리합니다."
      : `${currentJob.queue_position ? `현재 대기 ${currentJob.queue_position}번째입니다. ` : ""}접수 완료 순서로 처리하며 예상 시간은 제공하지 않습니다.`;
  }
  window.addEventListener("worker-status-change", waiting);
  function renderPartial(job) {
    const warning = job.warnings?.find(item => item.stage === "llm_risk");
    resumer.update(job, suppressResume);
    $("job-partial").hidden = !segmentWarning && job.outcome !== "partial_success";
    $("job-partial-text").textContent = segmentWarning || (warning
      ? `LLM 판별에 실패해 로컬 전사문을 유지했습니다. 외부 재전사는 수행하지 않았습니다. ${warning.error.message}`
      : "작업의 일부만 완료되었습니다. 저장된 전사문을 확인하거나 재개 계획을 조회할 수 있습니다.");
  }
  function renderJob(job) {
    currentJob = job;
    $("job-record-results").hidden = job.status !== "completed" || !["success","partial_success"].includes(job.outcome);
    renderPartial(job);
    renderTimings(job);
    showMode(job);
    document.title = `${job.original_filename} · Capstone STT`;
    $("job-filename").textContent = job.original_filename;
    $("job-duration").textContent = duration(job.duration_ms);
    $("job-created").textContent = timestamp(job.created_at);
    $("job-llm-mode").textContent = job.audio_review_mode
      ? `Gemini 음성 검수 · ${job.audio_review_mode === "vertex_audio" ? "Vertex" : "모의 실행"} · 누락 구간 추가 검수 ${job.enable_gap_slots ? "켬" : "끔"}`
      : llmLabel(job.llm_provider || "none");
    const scope = job.audio_review_mode === "vertex_audio"
      ? `접수 당시 전송 범위 · ${audioScope(job.enable_gap_slots)}(구간 안의 쉼과 앞뒤 최대 2초 포함), Whisper 초안과 앞뒤 문맥`
      : job.audio_review_mode ? "모의 음성 검수 · 외부 전송 없음" : "";
    message("job-audio-scope", scope);
    $("job-stt-mode").textContent = localSttLabel(job.local_stt_provider);
    $("job-lineage").hidden = !job.parent_job_id;
    if (job.parent_job_id) {
      $("job-parent").href = `/jobs/${job.parent_job_id}`;
      $("job-root").hidden = !job.root_job_id || job.root_job_id === job.parent_job_id;
      if (job.root_job_id) $("job-root").href = `/jobs/${job.root_job_id}`;
    }
    badge($("job-state"), job);
    const usage = job.cost.llm_usage;
    $("job-llm-usage").hidden = !usage;
    if (usage) {
      const requests = usage.requests;
      $("job-llm-usage").textContent = `Vertex Gemini · ${usage.model} · 요청 시도 ${requests.length}회 · 입력 토큰 ${tokenUsage(requests, "prompt_tokens")} · 추론 토큰 ${tokenUsage(requests, "thoughts_tokens")} · 출력 토큰 ${tokenUsage(requests, "output_tokens")} · 보고된 총 토큰 ${tokenUsage(requests, "total_tokens")} · 금액·크레딧 적용은 Google Cloud 결제 내역에서 확인`;
    }
    $("job-processing").hidden = ["completed", "cancelled"].includes(job.status);
    $("cancel-job").hidden = job.status !== "queued";
    $("cancel-job").disabled = cancelling;
    $("job-cancelled").hidden = job.status !== "cancelled";
    $("job-failure").hidden = true;
    if (job.status === "queued") {
      $("processing-progress").value = 0;
      $("processing-progress").removeAttribute("aria-valuetext");
      $("processing-percent").textContent = "";
      waiting();
    } else if (job.status === "running") {
      const activeStage = job.timings?.stages?.findLast(stage => stage.status === "running");
      const p = activeStage?.progress;
      const phaseName = {vad: "말소리 탐지 중", whisper: "Whisper 로컬 전사 중", recheck: "누락 의심 구간 재검사 중"}[p?.kind];
      const title = audioProgress(p) || phaseName || (activeStage ? `${stageLabel(activeStage.stage, job.llm_provider)} 진행 중` : "작업을 처리하고 있습니다");
      const description = progressDetail(p) || "진행 상태를 자동으로 확인합니다. 이 페이지를 닫아도 서버의 작업은 계속됩니다.";
      if ($("processing-title").textContent !== title) $("processing-title").textContent = title;
      if ($("processing-description").textContent !== description) $("processing-description").textContent = description;
      let percent = job.progress_percent;
      if (p) {
        percent = null;
        if (p.total && !waitingForResponse(p)) {
          percent = p.completed === p.total ? 100 : Math.min(99, Math.round(100 * p.completed / p.total));
        }
      }
      const bar = $("processing-progress");
      if (percent == null) bar.removeAttribute("value"); else bar.value = percent;
      bar.setAttribute("aria-valuetext", p ? description : title);
      const percentLabel = percent == null ? "" : `${percent}%`;
      if ($("processing-percent").textContent !== percentLabel) $("processing-percent").textContent = percentLabel;
    }
    if (job.status === "cancelled") {
      resultReady = false;
      $("job-result").hidden = true;
      $("download-txt").hidden = true;
    }
    if (job.outcome === "failure") {
      message("job-failure", `처리에 실패했습니다. ${job.error?.message || "작업을 다시 제출해 주세요."}`);
      $("job-result").hidden = true;
      $("download-txt").hidden = true;
    }
  }
  function renderSegments(segments, exclusions, clovaWindows, qualityBySegment, exclusionPolicyVersion = null) {
    const fragment = document.createDocumentFragment();
    const showHours = currentJob.duration_ms >= 3_600_000;
    const sources = {
      local: ["로컬", ""], retranscribed: ["재전사", "working"],
      retranscription_failed: ["재전사 실패 · 원문 유지", "partial"],
    };
    for (const segment of segments) {
      const item = document.createElement("li"); item.className = "segment";
      item.dataset.segmentId = segment.segment_id;
      item.tabIndex = -1;
      const header = document.createElement("div"); header.className = "segment-header";
      const time = document.createElement("button"); time.type = "button"; time.className = "segment-time";
      time.dataset.startMs = segment.start_ms;
      time.dataset.endMs = segment.end_ms;
      time.setAttribute("aria-pressed", "false");
      time.textContent = `${timecode(segment.start_ms, showHours)} – ${timecode(segment.end_ms, showHours)}`;
      const window = clovaWindows.get(segment.segment_id);
      const source = document.createElement("span");
      const display = window
        ? [clovaLabels[window.state], window.state === "replaced" ? "working" : window.error ? "partial" : ""]
        : currentJob.audio_review_mode ? [reviewLabel(segment), {failed: "partial", changed: "working", verified: ""}[reviewState(segment)]]
        : sources[segment.source] || ["출처 미확인", ""];
      source.className = `badge ${display[1]}`; source.textContent = display[0];
      header.append(time, source);
      item.append(header);
      if (segment.fallback_reason || segment.boundary_note) {
        const note = document.createElement("p"); note.className = "muted small";
        const boundaries = {boundary_review: "인접 구간 경계 확인 필요", boundary_realigned: "인접 구간에서 중복 어구 정리", boundary_realigned_and_review: "중복 어구 정리 · 인접 구간 경계 확인 필요"};
        note.textContent = [segment.fallback_reason && fallbackLabel(segment.fallback_reason), boundaries[segment.boundary_note]].filter(Boolean).join(" / ");
        item.append(note);
      }
      const spans = segment.llm_assessment?.spans || [];
      const original = Array.from(segment.local_text);
      const body = document.createElement("div");
      body.className = "segment-body"; item.append(body);
      if (window?.state === "replaced" || segment.text !== segment.local_text) {
        const comparison = document.createElement("div"); comparison.className = "segment-comparison";
        const diff = renderTextDiff(segment.local_text, segment.text);
        comparison.append(
          comparisonColumn(
            currentJob.pipeline_mode === "local" ? "Whisper 원문" : "로컬 원문",
            spans.length ? highlightOriginal(original, spans) : diff.left,
          ),
          comparisonColumn("최종문", diff.right),
        );
        body.append(comparison);
      } else {
        body.append(highlightOriginal(original, spans));
      }
      if (segment.llm_assessment) {
        const details = document.createElement("details"), summary = document.createElement("summary");
        const reasons = exclusions.get(segment.segment_id) || [];
        const removed = excludedCount(reasons);
        summary.textContent = removed
          ? spans.length
            ? `LLM 유효 위치 ${spans.length}곳 · 잘못된 위치 ${removed}곳 제외`
            : `반환된 위치를 모두 제외했습니다 · ${removed}곳`
          : spans.length ? `LLM 의심 위치 · ${spans.length}곳` : "의심 위치 없음";
        details.append(summary);
        for (const span of spans) {
          const description = document.createElement("p"); description.className = "muted small";
          const phrase = original.slice(span.start_char, span.end_char).join("");
          description.textContent = `“${phrase}” · 위험도 ${span.risk_score.toFixed(2)} · ${span.reasons.join(", ")}`;
          details.append(description);
        }
        for (const reason of reasons) {
          const description = document.createElement("p"); description.className = "muted small";
          description.textContent = `${exclusionLabel(reason.code, exclusionPolicyVersion)} · ${reason.count}곳`;
          details.append(description);
        }
        if (removed || spans.length) item.append(details);
        else {
          const empty = document.createElement("p"); empty.className = "muted small";
          empty.textContent = summary.textContent;
          item.append(empty);
        }
      }
      const quality = qualityBySegment.get(segment.word_start === 0 ? segment.original_id : segment.segment_id);
      if (quality) {
        const details = document.createElement("details");
        const summary = document.createElement("summary");
        summary.textContent = segment.original_id ? "원본 구간 전체 품질 · 로컬 전사 기준" : "구간 품질 지표 · 로컬 전사 기준";
        const values = document.createElement("dl");
        values.className = "quality-values";
        values.append(...qualityRows(quality));
        details.append(summary, values);
        item.append(details);
      }
      if (segment.error) {
        const error = document.createElement("p"); error.className = "muted small";
        error.textContent = segment.error.message; item.append(error);
      }
      fragment.append(item);
    }
    $("segments-list").replaceChildren(fragment);
    updateAudio();
    $("segment-count").textContent = `${segments.length}개`;
  }
  function fillersHidden() {
    return !!$("hide-pure-fillers")?.checked && filteredTranscript.removedCount > 0;
  }
  function showTranscriptNote() {
    if (!resultReady) return;
    $("result-note").textContent = !rawTranscriptText
      ? "전사 결과가 없습니다. 빈 결과만으로 음성 유무나 처리 중 제외된 구간을 판단할 수 없습니다."
      : segmentNote;
    const baseNote = !rawTranscriptText || currentJob.pipeline_mode === "mock" ? $("result-note").textContent : "";
    const filterNote = fillersHidden()
      ? `순수 망설임 ${filteredTranscript.removedCount.toLocaleString("ko-KR")}개를 화면·복사·TXT 저장에서만 숨겼습니다. 원본과 구간 검수(Diff)는 변경되지 않습니다.`
      : "";
    message("transcript-notice", [baseNote, filterNote].filter(Boolean).join(" "));
  }
  function applyTranscriptView() {
    const shown = fillersHidden() ? filteredTranscript.text : rawTranscriptText;
    $("transcript-text").textContent = shown;
    $("transcript-text").hidden = false;
    $("copy-transcript").disabled = !shown;
    showTranscriptNote();
  }
  function renderTranscript(transcript) {
    rawTranscriptText = transcript.text;
    filteredTranscript = filterPureFillers(rawTranscriptText);
    const bar = $("filler-filter-bar");
    if (bar) {
      bar.hidden = filteredTranscript.removedCount === 0;
      $("filler-filter-count").textContent = filteredTranscript.removedCount
        ? `(${filteredTranscript.removedCount.toLocaleString("ko-KR")}개 감지)`
        : "";
    }
    $("download-txt").hidden = false;
    resultReady = true;
    applyTranscriptView();
  }
  function renderCollection(collection) {
    const job = currentJob;
    const exclusions = new Map(
      (collection.llm?.position_filter?.segments || []).map(({ segment_id, reasons }) => [segment_id, reasons]),
    );
    const clova = collection.clova;
    const clovaWindows = new Map((clova?.windows || []).map(window => [window.target.segment_id, window]));
    const clovaIncomplete = [...clovaWindows.values()].some(window => !!window.error);
    suppressResume = exclusions.size > 0 && !clovaIncomplete;
    const warnings = [];
    if (collection.audio_review_error) warnings.push(`음성 검수 실패 · Whisper 원문 유지. ${collection.audio_review_error.message}`);
    if (collection.review_slots) {
      const failed = collection.review_slots.filter(s => s.fallback_reason).length;
      if (failed) warnings.push(`검수 구간 ${failed}곳에서 응답을 적용하지 못했습니다. Whisper 초안이 있는 범위는 원문을 유지했습니다.`);
    }
    const exclusionPolicyVersion = collection.llm?.position_filter?.policy_version || null;
    if (exclusions.size) {
      const kept = collection.segments.reduce((total, segment) => total + (segment.llm_assessment?.spans.length || 0), 0);
      const removed = [...exclusions.values()].reduce((total, reasons) => total + excludedCount(reasons), 0);
      const providerLabel = collection.llm?.provider === "vertex_gemini"
        ? "Gemini"
        : collection.llm?.provider === "ollama"
          ? "Ollama"
          : "LLM";
      warnings.push(`${providerLabel} 유효 위치 ${kept}곳 · 잘못된 위치 ${removed}곳 제외. 구간 상세에서 사유를 확인할 수 있습니다.`);
    }
    if (clovaIncomplete) {
      warnings.push("일부 CLOVA 구간의 Whisper 원문을 유지했습니다. 구간 상세에서 사유를 확인할 수 있습니다.");
    } else if (job.pipeline_mode === "mock" && collection.segments.some(s => s.source === "retranscription_failed")) {
      warnings.push("일부 구간의 재전사에 실패해 해당 구간의 로컬 원문을 유지했습니다. 구간 상세에서 확인할 수 있습니다.");
    }
    segmentWarning = warnings.join(" ");
    renderPartial(job);
    const summary = collection.v2_summary;
    message("v2-summary", summary
      ? `Whisper v2 원본 · VAD 구간 ${summary.vad_region_count.toLocaleString("ko-KR")}개 · 단어 ${summary.word_count.toLocaleString("ko-KR")}개`
      : "");
    segmentNote = job.pipeline_mode === "local" ? "로컬 전사 원문입니다." : "Mock 예시 구간으로 생성한 결과이며 전체 음성을 인식한 전사문이 아닙니다.";
    if (collection.audio_review_mode === "vertex_audio") segmentNote = "Vertex Gemini 음성 검수 결과입니다. 구간별로 Whisper 원문과 최종문을 비교할 수 있습니다.";
    if (collection.audio_review_mode === "recorded_response" && !collection.audio_review_error) {
      segmentNote = "모의 Gemini 음성 검수 결과입니다. 구간별로 Whisper 원문과 최종문을 비교할 수 있습니다.";
    }
    if (collection.llm) segmentNote = `로컬 전사 원문입니다. ${collection.llm.model}의 의심 위치·위험도를 구간 상세에서 확인할 수 있습니다. 문장 교정·외부 재전사는 적용하지 않았습니다.`;
    if (collection.llm?.reused_batch_count) segmentNote += ` 이전에 성공한 판별 ${collection.llm.reused_batch_count}개 배치를 재사용했습니다.`;
    if (clova) {
      const replaced = [...clovaWindows.values()].filter(window => window.state === "replaced").length;
      segmentNote = clovaWindows.size
        ? `CLOVA 결과를 ${replaced}개 구간의 최종문에 반영했습니다. 나머지는 Whisper 원문을 유지했습니다.`
        : "CLOVA로 전송한 구간이 없습니다. Whisper 원문을 저장했습니다.";
    }
    showTranscriptNote();
    renderQuality(collection.quality);
    const qualityBySegment = new Map(
      (collection.quality?.segment_metrics || []).map(({ segment_id, metrics }) => [segment_id, metrics]),
    );
    // Keep the original v2 rows in the API. Review, playback, filters and TXT use slot time order.
    const segments = collection.review_slots?.map(s => ({
      ...s, original_id: s.segment_id, segment_id: `slot-${s.chunk}-${s.slot_in_chunk}`,
      source: s.fallback_reason ? "review_fallback" : s.segment_id === null ? "review_gap" : "gemini_reviewed",
    })) ?? (collection.audio_review_error ? collection.segments.map(s => ({...s, fallback_reason: collection.audio_review_error.code})) : collection.segments);
    const displayed = {...collection, segments};
    renderSegments(segments, exclusions, clovaWindows, qualityBySegment, exclusionPolicyVersion);
    const navigate = showHybridSummary(job, displayed);
    bindComparison(navigate);
    timeline.load(job, displayed, clovaWindows, navigate);
    review.load(segments, !!job.audio_review_mode);
  }
  function resultReader(resource, label, render) {
    const retry = $(`retry-${resource}`);
    const reader = poll(async signal => {
      if (currentJob?.status !== "completed" || currentJob.outcome === "failure") return false;
      retry.disabled = true;
      const value = await json(`${path}/${resource}`, { signal });
      if (signal.aborted) return;
      render(value);
      message(`${resource}-error`);
      retry.hidden = true;
      return false;
    }, error => {
      message(`${resource}-error`, `${label} 조회 실패 · ${error.message}`);
      retry.hidden = false; retry.disabled = false;
      reader.halt();
    });
    retry.addEventListener("click", reader.refresh);
    return reader;
  }
  const transcriptReader = resultReader("transcript", "전사문", renderTranscript);
  const segmentsReader = resultReader("segments", "구간", renderCollection);
  const watcher = poll(async (signal) => {
    const job = await json(path, { signal });
    if (signal.aborted) return;
    renderJob(job); message("job-fetch-error");
    if (job.status === "cancelled") return false;
    if (job.status !== "completed") return;
    if (job.outcome === "failure") return timingPending(job) ? undefined : false;
    $("job-result").hidden = false;
    $("job-clova-metrics").hidden = !!job.audio_review_mode;
    $("result-mode-tag").textContent = job.audio_review_mode === "vertex_audio" ? "Whisper + Vertex" : job.audio_review_mode ? "음성 검수 · 모의" : job.pipeline_mode === "local" ? "LOCAL" : "MOCK";
    $("job-ratio").textContent = retranscriptionApplied(job);
    $("job-attempt-ratio").textContent = job.metrics.retranscription_ratio == null
      ? "기록 없음" : percent(job.metrics.retranscription_ratio);
    $("job-failed-count").textContent = job.metrics.retranscription_ratio == null && !job.metrics.failed_window_count
      ? "기록 없음" : `${job.metrics.failed_window_count}구간`;
    showEstimatedCost($("job-cost"), job.estimated_cost);
    $("job-billing").textContent = job.cost.estimated_billable_seconds == null ? "미설정" : duration(job.cost.estimated_billable_seconds * 1000);
    if (refreshResults) {
      refreshResults = false;
      transcriptReader.refresh();
      segmentsReader.refresh();
    }
    return timingPending(job) ? undefined : false;
  }, (error) => {
    if (error.status === 404) {
      $("job-filename").textContent = "작업을 찾을 수 없습니다";
      $("job-processing").hidden = true;
      $("job-state").textContent = "작업 없음";
    }
    message("job-fetch-error", `${error.message} ‘다시 조회’로 확인할 수 있습니다.`);
    // A terminal job must not repeatedly re-fetch missing/corrupt result files.
    if (currentJob?.status === "completed" || error.status === 404) watcher.halt();
  });
  $("retry-job").addEventListener("click", () => { timingRetries = 0; refreshResults = true; watcher.refresh(); });
  $("cancel-job").addEventListener("click", async () => {
    if (cancelling || currentJob?.status !== "queued") return;
    cancelling = true; $("cancel-job").disabled = true; message("job-cancel-error");
    try { renderJob(await json(`${path}/cancel`, { method: "POST" })); }
    catch (error) { message("job-cancel-error", `${error.message} 상태를 다시 확인합니다.`); }
    finally { cancelling = false; $("cancel-job").disabled = false; watcher.refresh(); }
  });
  $("download-timings").addEventListener("click", () => {
    if (!currentJob?.timings) return;
    const body = { job_id: id, created_at: currentJob.created_at, started_at: currentJob.started_at, completed_at: currentJob.completed_at, timings: currentJob.timings };
    const url = URL.createObjectURL(new Blob([JSON.stringify(body, null, 2)], { type: "application/json" }));
    const link = document.createElement("a"); link.href = url; link.download = `${id}.timings.json`;
    document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
  $("hide-pure-fillers")?.addEventListener("change", () => {
    if (resultReady) applyTranscriptView();
  });
  $("copy-transcript").addEventListener("click", async () => {
    const transcript = $("transcript-text");
    if (!resultReady || !transcript.textContent) return;
    try {
      await navigator.clipboard.writeText(transcript.textContent);
      message("copy-transcript-status", fillersHidden() ? "순수 망설임을 제외한 전사문을 복사했습니다." : "최종 전사문을 복사했습니다.");
    } catch {
      transcript.focus({ preventScroll: true });
      const selection = window.getSelection();
      if (!selection) {
        message("copy-transcript-status", "전사문을 직접 선택해 복사하세요.");
        return;
      }
      const range = document.createRange(); range.selectNodeContents(transcript);
      selection.removeAllRanges(); selection.addRange(range);
      message("copy-transcript-status", "전사문을 선택했습니다. Ctrl+C 또는 브라우저의 복사 메뉴를 사용하세요.");
    }
  });
  $("download-txt").addEventListener("click", async () => {
    if (!resultReady || downloading) return;
    downloading = true; $("download-txt").disabled = true;
    try {
      let blob, filename;
      if (fillersHidden()) {
        blob = new Blob([filteredTranscript.text], { type: "text/plain; charset=utf-8" });
        filename = transcriptDownloadName(currentJob, id, true);
      } else {
        const response = await api(`${path}/transcript?format=txt`);
        blob = await response.blob();
        filename = transcriptDownloadName(currentJob, id, false);
      }
      const url = URL.createObjectURL(blob), link = document.createElement("a");
      link.href = url; link.download = filename;
      document.body.append(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      message("job-fetch-error");
    } catch (error) { message("job-fetch-error", `TXT를 저장하지 못했습니다. ${error.message}`); }
    finally { downloading = false; $("download-txt").disabled = false; }
  });
}
