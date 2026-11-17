import { $, json, poll, message, bytes, timestamp, badge, percent, cost } from "./common.js";
import { initUploads } from "./uploads.js";

export function initJobs() {
  let page = 0, displayedPage = 0, hasNext = false;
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
    $("previous-page").disabled = busy || displayedPage === 0;
    $("next-page").disabled = busy || !hasNext;
  }
  const list = poll(async (signal) => {
    const requestedPage = page;
    const collection = await json(`/v1/jobs?limit=21&offset=${requestedPage * 20}`, { signal });
    if (signal.aborted || page !== requestedPage) return;
    const items = collection.items.slice(0, 20), ids = new Set(items.map(x => x.job_id));
    for (const [id, row] of rows) if (!ids.has(id)) { row.remove(); rows.delete(id); }
    items.forEach((job, index) => {
      let row = rows.get(job.job_id);
      if (!row) { row = $("job-row-template").content.firstElementChild.cloneNode(true); rows.set(job.job_id, row); }
      const field = (name) => row.querySelector(`[data-field="${name}"]`);
      field("filename").textContent = job.original_filename;
      field("filename").href = `/jobs/${encodeURIComponent(job.job_id)}`;
      field("mode").textContent = job.pipeline_mode === "local" ? "LOCAL" : "MOCK";
      field("created").textContent = timestamp(job.created_at);
      badge(field("status"), job);
      field("position").textContent = job.queue_position ? `대기 ${job.queue_position}번째` : "";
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
      field("ratio").textContent = percent(job.metrics.retranscription_ratio);
      field("cost").textContent = cost(job.cost);
      const current = $("jobs-body").children[index];
      if (current !== row) $("jobs-body").insertBefore(row, current || null);
    });
    $("jobs-loading").hidden = true;
    $("jobs-empty").hidden = items.length !== 0;
    $("jobs-table-wrapper").hidden = items.length === 0;
    displayedPage = requestedPage;
    hasNext = collection.items.length > 20;
    pagination(false);
    $("page-label").textContent = `${page + 1} 페이지`;
    message("jobs-error");
  }, (error) => {
    page = displayedPage; pagination(false);
    $("jobs-loading").hidden = true;
    message("jobs-error", `목록을 갱신하지 못했습니다. ${error.message}`);
  });
  function navigate(target) { page = target; pagination(true); list.refresh(); }
  $("refresh-jobs").addEventListener("click", () => navigate(0));
  $("previous-page").addEventListener("click", () => { if (displayedPage > 0) navigate(displayedPage - 1); });
  $("next-page").addEventListener("click", () => { if (hasNext) navigate(displayedPage + 1); });
}
