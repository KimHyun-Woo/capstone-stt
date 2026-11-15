import { $, json, poll, message, bytes, durationLimit, llmLabel, timestamp, badge, percent, cost } from "./common.js";

export function initJobs() {
  let limits, selected, uploading = false, loadingConfig = false, page = 0, displayedPage = 0, hasNext = false;
  const rows = new Map();
  function controls() {
    $("submit-upload").disabled = uploading || loadingConfig || !selected || !limits;
    $("choose-file").disabled = uploading;
    $("remove-file").disabled = uploading;
    $("audio-file").disabled = uploading;
    $("retry-upload-config").disabled = loadingConfig;
  }
  async function loadLimits() {
    if (loadingConfig) return;
    loadingConfig = true; controls();
    try {
      const settings = await json("/v1/admin/settings");
      limits = settings.limits;
      $("upload-limits").textContent = `${limits.supported_extensions.map(x => x.slice(1).toUpperCase()).join(" · ")} / 최대 ${bytes(limits.max_file_bytes)} · 최대 ${durationLimit(limits.max_duration_ms)}`;
      $("upload-llm").textContent = `새 작업 LLM: ${llmLabel(settings.llm_provider)}`;
      $("audio-file").accept = limits.supported_extensions.join(",");
      $("retry-upload-config").hidden = true;
      message("upload-error");
    } catch (error) {
      message("upload-error", error.message);
      $("upload-limits").textContent = "업로드 제한을 확인하지 못했습니다.";
      $("upload-llm").textContent = "LLM 모드를 확인하지 못했습니다.";
      $("retry-upload-config").hidden = false;
    } finally { loadingConfig = false; controls(); }
  }
  function choose(files) {
    if (uploading) return;
    selected = null;
    message("upload-error");
    if (files.length !== 1) {
      if (files.length) message("upload-error", "파일 하나만 선택해 주세요.");
    } else if (!limits) {
      message("upload-error", "업로드 설정을 먼저 확인해 주세요.");
    } else {
      const file = files[0], extension = "." + file.name.split(".").pop().toLowerCase();
      if (!limits.supported_extensions.includes(extension)) message("upload-error", "지원하지 않는 파일 형식입니다.");
      else if (file.size === 0) message("upload-error", "빈 파일은 제출할 수 없습니다.");
      else if (file.size > limits.max_file_bytes) message("upload-error", `파일 크기는 ${bytes(limits.max_file_bytes)} 이하여야 합니다.`);
      else selected = file;
    }
    $("selected-file").hidden = !selected;
    $("selected-name").textContent = selected?.name || "";
    $("selected-size").textContent = selected ? bytes(selected.size) : "";
    controls();
  }
  $("retry-upload-config").addEventListener("click", loadLimits);
  $("choose-file").addEventListener("click", () => $("audio-file").click());
  $("audio-file").addEventListener("change", (event) => choose(event.target.files));
  $("remove-file").addEventListener("click", () => { $("audio-file").value = ""; choose([]); });
  for (const type of ["dragover", "dragenter"]) $("dropzone").addEventListener(type, (event) => {
    event.preventDefault();
    if (!uploading) $("dropzone").classList.add("is-dragging");
  });
  for (const type of ["dragleave", "drop"]) $("dropzone").addEventListener(type, (event) => {
    event.preventDefault(); $("dropzone").classList.remove("is-dragging");
    if (type === "drop") { $("audio-file").value = ""; choose(event.dataTransfer.files); }
  });
  $("upload-form").addEventListener("submit", (event) => {
    event.preventDefault();
    if (uploading || loadingConfig || !selected || !limits) return;
    uploading = true; controls(); message("upload-error");
    $("upload-progress-area").hidden = false;
    $("upload-progress").removeAttribute("value");
    $("upload-progress-label").textContent = "파일 전송 중…";
    const xhr = new XMLHttpRequest(), form = new FormData();
    form.append("file", selected);
    xhr.open("POST", "/v1/jobs");
    xhr.upload.addEventListener("progress", (event) => {
      if (event.lengthComputable) {
        const progress = Math.round(event.loaded / event.total * 100);
        $("upload-progress").value = progress;
        $("upload-progress-label").textContent = `파일 전송 중 ${progress}%`;
      }
    });
    xhr.upload.addEventListener("load", () => {
      $("upload-progress").removeAttribute("value");
      $("upload-progress-label").textContent = "파일을 확인하고 작업을 접수하고 있습니다…";
    });
    function fail(text) {
      uploading = false; controls(); $("upload-progress-area").hidden = true;
      message("upload-error", text); list.refresh();
    }
    xhr.addEventListener("load", () => {
      let body;
      try { body = JSON.parse(xhr.responseText); } catch { /* show a recoverable error below */ }
      if ((xhr.status === 201 || xhr.status === 202) && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(body?.job_id || "")) {
        window.location.assign(`/jobs/${body.job_id}`);
      } else fail(body?.error?.message || "접수 결과를 확인할 수 없습니다. 작업 목록을 먼저 확인한 뒤 다시 제출해 주세요.");
    });
    xhr.addEventListener("error", () => fail("연결이 끊겨 접수 여부를 확인할 수 없습니다. 중복 제출을 피하려면 작업 목록을 먼저 확인해 주세요."));
    xhr.send(form);
  });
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
  window.addEventListener("pageshow", () => { if (!uploading) loadLimits(); });
  document.addEventListener("visibilitychange", () => { if (!document.hidden && !uploading) loadLimits(); });
  loadLimits();
}
