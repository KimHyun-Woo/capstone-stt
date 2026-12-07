import { $, json, poll, message, bytes, timestamp, badge, retranscriptionApplied, showEstimatedCost, localSttLabel, llmLabel } from "./common.js";
import { audioProgress } from "./audio-review.js";
import { initUploads } from "./uploads.js";

function engineBadges(job) {
  const labels = [localSttLabel(job.local_stt_provider)];
  if (job.audio_review_mode === "vertex_audio") labels.push("Vertex Gemini 음성 검수");
  if (job.audio_review_mode === "recorded_response") labels.push("Gemini 음성 검수 · 모의");
  if (job.llm_provider && job.llm_provider !== "none") labels.push(llmLabel(job.llm_provider));
  if (job.cloud_stt_provider === "clova") labels.push(job.budget_ratio === 0 ? "CLOVA · 예산 0%" : "CLOVA Speech");
  return labels.map(label => {
    const element = document.createElement("span");
    element.className = "job-engine";
    element.textContent = label;
    return element;
  });
}

export function initJobs() {
  const pageSize = 20;
  function viewFromUrl() {
    const params = new URLSearchParams(location.search);
    const page = Number(params.get("page"));
    const query = (params.get("q") || "").trim().slice(0, $("jobs-query").maxLength);
    $("jobs-query").value = query;
    $("jobs-status-filter").value = params.get("status") || "";
    if ($("jobs-status-filter").selectedIndex < 0) $("jobs-status-filter").value = "";
    const id = params.get("locate") || history.state?.recentJob;
    const locate = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(id) ? id : null;
    return { locate, page: page >= 1 && Number.isSafeInteger(page) && Number.isSafeInteger(page * pageSize) ? page - 1 : 0, query, status: $("jobs-status-filter").value };
  }
  function searchString(view) {
    const params = new URLSearchParams();
    if (view.query) params.set("q", view.query);
    if (view.status) params.set("status", view.status);
    if (view.page) params.set("page", view.page + 1);
    return params.size ? `?${params}` : "";
  }
  let requested = viewFromUrl(), displayed = requested, lastPage = 0, pushHistory = false;
  const rows = new Map(), cancelling = new Set();
  const uploads = initUploads(() => { list.refresh(); queue.refresh(); });
  const queue = poll(async signal => {
    const state = await json("/v1/queue", { signal });
    if (signal.aborted) return;
    $("queue-summary").textContent = `대기 ${state.queued_count}건 · 접수 중 ${state.reserved_count}건 / 합계 최대 ${state.limits.max_pending_jobs}건 · 처리 중 ${state.running_count}건 · 업로드 ${state.active_uploads} / ${state.limits.max_concurrent_uploads}건`;
    $("queue-storage").textContent = `저장 ${bytes(state.stored_bytes)} + 작업 공간 예약 ${bytes(state.reserved_bytes)} / 한도 ${bytes(state.limits.max_stored_bytes)} · 디스크 여유 ${bytes(state.free_disk_bytes)} (최소 ${bytes(state.limits.min_free_disk_bytes)})`;
    $("queue-notice").textContent = state.accepting_jobs ? "접수 완료 순서로 처리합니다. 다른 탭·PC의 작업이 사이에 들어올 수 있습니다." : "신규 접수가 제한 중입니다. 목록을 유지하며 대기 중인 작업을 취소할 수 있습니다. 기존 요청 확인·재전송에도 수신 자원 한도는 적용합니다.";
    uploads.setQueue(state); message("queue-error");
  }, error => message("queue-error", `접수 현황을 갱신하지 못했습니다. ${error.message}`));
  function pagination(busy) {
    $("previous-page").disabled = busy || displayed.page === 0;
    $("next-page").disabled = busy || displayed.page >= lastPage;
  }
  const list = poll(async (signal) => {
    const view = requested;
    const params = new URLSearchParams({ limit: pageSize, offset: view.page * pageSize });
    if (view.query) params.set("q", view.query);
    if (view.status) params.set("status", view.status);
    if (view.locate) params.set("locate", view.locate);
    const collection = await json(`/v1/jobs?${params}`, { signal });
    if (signal.aborted || requested !== view) return;
    const end = Math.max(0, Math.ceil(collection.total / pageSize) - 1);
    const page = view.locate ? Math.floor(collection.offset / pageSize) : view.page;
    if (page > end) {
      navigate(end, view, pushHistory);
      return;
    }
    const resolved = { ...view, page, locate: null };
    const search = searchString(resolved);
    if (location.search !== search || view.locate) {
      if (pushHistory) history.pushState(null, "", "/" + search);
      else history.replaceState(null, "", "/" + search);
    }
    pushHistory = false;
    const items = collection.items, ids = new Set(items.map(x => x.job_id));
    for (const [id, row] of rows) if (!ids.has(id)) { row.remove(); rows.delete(id); }
    items.forEach((job, index) => {
      let row = rows.get(job.job_id);
      if (!row) {
        row = $("job-row-template").content.firstElementChild.cloneNode(true);
        row.querySelector('[data-field="engines"]').append(...engineBadges(job));
        row.querySelector('[data-field="filename"]').addEventListener("click", event => {
          if (event.button === 0 && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
            history.replaceState({ ...history.state, recentJob: job.job_id }, "", location.href);
          }
        });
        rows.set(job.job_id, row);
      }
      const field = (name) => row.querySelector(`[data-field="${name}"]`);
      field("filename").textContent = job.original_filename;
      field("filename").href = `/jobs/${encodeURIComponent(job.job_id)}${search}${search ? "&" : "?"}from=recent`;
      field("created").textContent = timestamp(job.created_at);
      badge(field("status"), job);
      const stage = job.status === "running" && job.timings?.stages?.findLast(s => s.status === "running");
      const progress = stage?.progress;
      const audioLabel = audioProgress(progress);
      const bar = field("progress");
      bar.hidden = !audioLabel;
      if (audioLabel) {
        bar.max = progress.total;
        bar.value = progress.completed;
        bar.setAttribute("aria-label", audioLabel);
      }
      const phase = job.audio_review_mode && stage && {local_transcription: "로컬 전사 중", audio_review: "Gemini 음성 검수 중", result_save: "저장 중"}[stage.stage];
      field("position").textContent = audioLabel || phase || (job.queue_position ? `대기 ${job.queue_position}번째` : "");
      const cancel = field("cancel");
      cancel.hidden = job.status !== "queued";
      cancel.disabled = cancelling.has(job.job_id);
      cancel.setAttribute("aria-label", `${job.original_filename} 대기 취소`);
      cancel.onclick = async () => {
        if (cancelling.has(job.job_id)) return;
        cancelling.add(job.job_id); cancel.disabled = true;
        try { await json(`/v1/jobs/${job.job_id}/cancel`, { method: "POST" }); message("jobs-action-error"); }
        catch (error) { message("jobs-action-error", `${error.message} 목록에서 현재 상태를 확인해 주세요.`); }
        finally { cancelling.delete(job.job_id); list.refresh(); queue.refresh(); }
      };
      field("ratio").textContent = retranscriptionApplied(job);
      showEstimatedCost(field("cost"), job.estimated_cost);
      const current = $("jobs-body").children[index];
      if (current !== row) $("jobs-body").insertBefore(row, current || null);
    });
    $("jobs-loading").hidden = true;
    $("jobs-empty").hidden = items.length !== 0;
    $("jobs-table-wrapper").hidden = items.length === 0;
    const filtered = !!(view.query || view.status);
    $("jobs-empty-title").textContent = filtered ? "조건에 맞는 작업이 없습니다." : "아직 제출한 작업이 없습니다.";
    $("jobs-empty-help").textContent = filtered ? "검색어 또는 상태 조건을 바꿔 보세요." : "음성 파일을 선택해 첫 작업을 시작하세요.";
    const total = collection.overall_total.toLocaleString("ko-KR");
    const count = filtered ? `검색 결과 ${collection.total.toLocaleString("ko-KR")}건 · 전체 ${total}건` : `총 ${total}건`;
    if ($("jobs-count").textContent !== count) message("jobs-count", count);
    displayed = requested = resolved;
    lastPage = end;
    pagination(false);
    $("page-label").textContent = `${displayed.page + 1} 페이지`;
    message("jobs-error");
    if (view.locate) {
      const target = rows.get(view.locate)?.querySelector('[data-field="filename"]') || $("jobs-heading");
      target.focus({preventScroll:true});
      target.scrollIntoView({block:"nearest"});
    }
  }, (error) => {
    if (!requested.locate) requested = displayed;
    pagination(false);
    $("jobs-loading").hidden = true;
    message("jobs-error", `목록을 갱신하지 못했습니다. ${error.message}`);
  });
  function navigate(page, filters = displayed, push = true) {
    requested = { ...filters, page };
    pushHistory = push;
    pagination(true);
    list.refresh();
  }
  function applyFilters() {
    navigate(0, { query: $("jobs-query").value.trim(), status: $("jobs-status-filter").value });
  }
  $("jobs-filters").addEventListener("submit", event => { event.preventDefault(); applyFilters(); });
  $("jobs-status-filter").addEventListener("change", applyFilters);
  $("reset-jobs-filters").addEventListener("click", () => { $("jobs-filters").reset(); applyFilters(); });
  $("refresh-jobs").addEventListener("click", list.refresh);
  window.addEventListener("pageshow", event => {
    if (event.persisted) requested = viewFromUrl();
  });
  window.addEventListener("popstate", () => {
    const view = viewFromUrl();
    navigate(view.page, view, false);
  });
  $("previous-page").addEventListener("click", () => { if (displayed.page > 0) navigate(displayed.page - 1); });
  $("next-page").addEventListener("click", () => { if (displayed.page < lastPage) navigate(displayed.page + 1); });
}
