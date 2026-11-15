import { $, api, json, poll, message, badge, duration, llmLabel, timestamp, timecode, percent, cost, workerAvailable, showMode } from "./common.js";

export function initJob() {
  const id = document.body.dataset.jobId, path = `/v1/jobs/${encodeURIComponent(id)}`;
  let currentJob, resultReady = false, downloading = false, timingRetries = 0;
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
    const names = { input_check: "입력 확인", audio_normalization: "음성 변환", local_transcription: "로컬 전사", llm_risk: "LLM 위험도 판별", mock_pipeline: "Mock 처리", result_validation: "결과 검증", result_save: "결과 파일·DB 저장" };
    const states = { running: "진행 중", completed: "완료", failed: "실패", interrupted: "중단", unavailable: "기록 미완료" };
    const fragment = document.createDocumentFragment();
    for (const stage of report?.stages || []) {
      const row = document.createElement("tr");
      for (const text of [names[stage.stage] || stage.stage, states[stage.status] || stage.status, stage.started_at, stage.completed_at || "—", elapsed(stage.elapsed_ms)]) {
        const cell = document.createElement("td"); cell.textContent = text; row.append(cell);
      }
      fragment.append(row);
    }
    $("timings-body").replaceChildren(fragment);
    $("timings-table").hidden = !report?.stages.length;
  }
  function timingPending(job) {
    return job.timings?.worker_started_at && !job.timings.worker_completed_at && !job.timings.interrupted && timingRetries++ < 2;
  }
  function waiting() {
    if (currentJob?.status !== "queued") return;
    $("processing-title").textContent = "처리 순서를 기다리고 있습니다";
    $("processing-description").textContent = workerAvailable === false
      ? "처리기가 연결되어 있지 않습니다. 서버에서 별도 워커를 실행하면 순서대로 처리합니다."
      : "다른 작업이 끝나면 별도 처리기가 전사를 시작합니다.";
  }
  window.addEventListener("worker-status-change", waiting);
  function renderJob(job) {
    currentJob = job;
    renderTimings(job);
    showMode(job.pipeline_mode);
    document.title = `${job.original_filename} · Capstone STT`;
    $("job-filename").textContent = job.original_filename;
    $("job-duration").textContent = duration(job.duration_ms);
    $("job-created").textContent = timestamp(job.created_at);
    $("job-llm-mode").textContent = llmLabel(job.llm_provider || "none");
    badge($("job-state"), job);
    const usage = job.cost.llm_usage;
    $("job-llm-usage").hidden = !usage;
    if (usage) {
      const reported = usage.requests.filter(request => request.total_tokens != null);
      const tokens = reported.reduce((sum, request) => sum + request.total_tokens, 0);
      $("job-llm-usage").textContent = `Vertex 요청 시도 ${usage.requests.length}회 · 보고된 총 토큰 ${reported.length ? tokens : "미보고"}${reported.length && reported.length !== usage.requests.length ? " (일부 응답)" : ""} · 금액·크레딧 적용은 Google Cloud 결제 내역에서 확인`;
    }
    $("job-processing").hidden = job.status === "completed";
    $("job-failure").hidden = true;
    $("job-partial").hidden = job.outcome !== "partial_success";
    if (job.status === "queued") {
      $("processing-progress").value = 0;
      waiting();
    } else if (job.status === "running") {
      $("processing-title").textContent = job.pipeline_mode === "local" ? "로컬 전사를 처리하고 있습니다" : "모의 전사를 처리하고 있습니다";
      $("processing-description").textContent = "진행 상태를 자동으로 확인합니다. 이 페이지를 닫아도 서버의 작업은 계속됩니다.";
      if (job.progress_percent == null) $("processing-progress").removeAttribute("value");
      else $("processing-progress").value = job.progress_percent;
    }
    if (job.outcome === "failure") {
      message("job-failure", `처리에 실패했습니다. ${job.error?.message || "작업을 다시 제출해 주세요."}`);
      $("job-result").hidden = true;
      $("download-txt").hidden = true;
    }
  }
  function renderSegments(segments) {
    const fragment = document.createDocumentFragment();
    const sources = { local: ["로컬", ""], retranscribed: ["재전사", "working"], retranscription_failed: ["재전사 실패 · 원문 유지", "partial"] };
    for (const segment of segments) {
      const item = document.createElement("li"); item.className = "segment";
      const header = document.createElement("div"); header.className = "segment-header";
      const time = document.createElement("span"); time.className = "segment-time";
      time.textContent = `${timecode(segment.start_ms)} – ${timecode(segment.end_ms)}`;
      const source = document.createElement("span"), display = sources[segment.source] || ["출처 미확인", ""];
      source.className = `badge ${display[1]}`; source.textContent = display[0];
      header.append(time, source);
      const text = document.createElement("p"); text.textContent = segment.text;
      item.append(header, text);
      if (segment.llm_assessment) {
        const details = document.createElement("details"), summary = document.createElement("summary");
        summary.textContent = `LLM 의심 위치 · ${segment.llm_assessment.spans.length}곳`;
        details.append(summary);
        for (const span of segment.llm_assessment.spans) {
          const description = document.createElement("p"); description.className = "muted small";
          const original = Array.from(segment.local_text).slice(span.start_char, span.end_char).join("");
          description.textContent = `“${original}” · 위험도 ${span.risk_score.toFixed(2)} · ${span.reasons.join(", ")}`;
          details.append(description);
        }
        item.append(details);
      }
      if (segment.original_text !== segment.text || segment.local_text !== segment.original_text) {
        const details = document.createElement("details"), summary = document.createElement("summary"), original = document.createElement("p");
        summary.textContent = "로컬 원문 보기"; original.textContent = segment.local_text;
        details.append(summary, original); item.append(details);
      }
      if (segment.error) {
        const error = document.createElement("p"); error.className = "muted small";
        error.textContent = segment.error.message; item.append(error);
      }
      fragment.append(item);
    }
    $("segments-list").replaceChildren(fragment);
    $("segment-count").textContent = `${segments.length}개`;
  }
  const watcher = poll(async (signal) => {
    const job = await json(path, { signal });
    if (signal.aborted) return;
    renderJob(job); message("job-fetch-error");
    if (job.status !== "completed") return;
    if (job.outcome === "failure") return timingPending(job) ? undefined : false;
    const [transcript, collection] = await Promise.all([
      json(`${path}/transcript`, { signal }), json(`${path}/segments`, { signal }),
    ]);
    if (signal.aborted) return;
    $("transcript-text").textContent = transcript.text;
    $("result-mode-tag").textContent = job.pipeline_mode === "local" ? "LOCAL" : "MOCK";
    $("result-note").textContent = job.pipeline_mode === "local" ? "설정한 v1 실행체의 로컬 전사 원문입니다. 외부 재전사·LLM 교정은 적용하지 않았습니다." : "Mock 예시 구간으로 생성한 결과이며 전체 음성을 인식한 전사문이 아닙니다.";
    if (collection.llm) $("result-note").textContent = `로컬 전사 원문입니다. ${collection.llm.model}의 의심 위치·위험도를 구간 상세에서 확인할 수 있습니다. 문장 교정·외부 재전사는 적용하지 않았습니다.`;
    if (!transcript.text) $("result-note").textContent = "로컬 실행체가 빈 전사 결과를 반환했습니다. 무음일 수 있습니다.";
    $("job-ratio").textContent = percent(job.metrics.retranscription_ratio);
    $("job-failed-count").textContent = `${job.metrics.failed_window_count}건`;
    $("job-cost").textContent = cost(job.cost);
    $("job-billing").textContent = job.cost.estimated_billable_seconds == null ? "미설정" : duration(job.cost.estimated_billable_seconds * 1000);
    renderSegments(collection.segments);
    $("job-result").hidden = false; $("download-txt").hidden = false;
    resultReady = true;
    message("job-fetch-error");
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
  $("retry-job").addEventListener("click", () => { timingRetries = 0; watcher.refresh(); });
  $("download-timings").addEventListener("click", () => {
    if (!currentJob?.timings) return;
    const body = { job_id: id, created_at: currentJob.created_at, started_at: currentJob.started_at, completed_at: currentJob.completed_at, timings: currentJob.timings };
    const url = URL.createObjectURL(new Blob([JSON.stringify(body, null, 2)], { type: "application/json" }));
    const link = document.createElement("a"); link.href = url; link.download = `${id}.timings.json`;
    document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
  $("download-txt").addEventListener("click", async () => {
    if (!resultReady || downloading) return;
    downloading = true; $("download-txt").disabled = true;
    try {
      const response = await api(`${path}/transcript?format=txt`), blob = await response.blob();
      const url = URL.createObjectURL(blob), link = document.createElement("a");
      link.href = url; link.download = `${id}.${currentJob.pipeline_mode}.txt`;
      document.body.append(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      message("job-fetch-error");
    } catch (error) { message("job-fetch-error", `TXT를 저장하지 못했습니다. ${error.message}`); }
    finally { downloading = false; $("download-txt").disabled = false; }
  });
}
