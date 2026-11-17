export const $ = (id) => document.getElementById(id);
export function message(id, text = "") {
  const element = $(id);
  element.textContent = text;
  element.hidden = !text;
}
export class ApiError extends Error {
  constructor(text, status = 0, details = {}) { super(text); this.status = status; this.code = details?.error?.code; this.existingJobId = details?.existing_job_id; }
}
export async function api(path, options = {}) {
  let response;
  try { response = await fetch(path, { credentials: "same-origin", ...options }); }
  catch (error) {
    if (error.name === "AbortError") throw error;
    throw new ApiError("서버에 연결할 수 없습니다. 연결 상태를 확인하고 다시 시도해 주세요.");
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new ApiError(body?.error?.message || `요청을 처리할 수 없습니다 (${response.status}).`, response.status, body);
  }
  return response;
}
export async function json(path, options) { return (await api(path, options)).json(); }

// One request chain at a time. Hidden/bfcache pages release reads; POST is never retried.
export function poll(task, onError, interval = 2000) {
  let timer, controller, busy = false, pending = false, terminal = false, disposed = false, frozen = false;
  const active = () => !disposed && !terminal && !frozen && !document.hidden;
  function schedule(delay = interval) {
    clearTimeout(timer);
    if (active()) timer = setTimeout(run, delay);
  }
  async function run() {
    if (!active() || busy) return;
    busy = true;
    pending = false;
    controller = new AbortController();
    try { if (await task(controller.signal) === false) terminal = true; }
    catch (error) { if (error.name !== "AbortError") onError(error); }
    finally {
      busy = false;
      controller = null;
      if (pending) terminal = false;
      schedule(pending ? 0 : interval);
    }
  }
  function refresh() {
    terminal = false;
    if (busy) { pending = true; controller?.abort(); }
    else schedule(0);
  }
  function visibility() {
    if (document.hidden) { clearTimeout(timer); controller?.abort(); }
    else if (!terminal) refresh();
  }
  function hide() { frozen = true; clearTimeout(timer); controller?.abort(); }
  function show() { frozen = false; if (!terminal) refresh(); }
  document.addEventListener("visibilitychange", visibility);
  window.addEventListener("pagehide", hide);
  window.addEventListener("pageshow", show);
  schedule(0);
  return { refresh, halt() {
    terminal = true; pending = false; clearTimeout(timer); controller?.abort();
  }, stop() {
    disposed = true; clearTimeout(timer); controller?.abort();
    document.removeEventListener("visibilitychange", visibility);
    window.removeEventListener("pagehide", hide);
    window.removeEventListener("pageshow", show);
  } };
}
export const percent = (value) => value == null ? "—" : `${(value * 100).toLocaleString("ko-KR", { maximumFractionDigits: 1 })}%`;
export function bytes(value) {
  const units = ["B", "KiB", "MiB", "GiB"];
  let index = 0;
  while (value >= 1024 && index < units.length - 1) { value /= 1024; index++; }
  return `${value.toLocaleString("ko-KR", { maximumFractionDigits: 1 })} ${units[index]}`;
}
export function duration(ms) {
  if (ms == null) return "미확인";
  const seconds = ms / 1000;
  if (seconds < 60) return `${seconds.toLocaleString("ko-KR", { maximumFractionDigits: 1 })}초`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}분 ${Math.floor(seconds % 60)}초`;
  return `${Math.floor(seconds / 3600)}시간 ${Math.floor(seconds % 3600 / 60)}분`;
}
export function durationLimit(ms) {
  if (ms != null && ms % 60000 === 0) return `${ms / 60000}분`;
  return duration(ms);
}
export function llmLabel(provider) {
  return { none: "사용 안 함", ollama: "로컬 LLM · Ollama", vertex_gemini: "외부 LLM · Vertex Gemini" }[provider] || "확인 중";
}
export function timestamp(value) {
  return new Intl.DateTimeFormat("ko-KR", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false }).format(new Date(value));
}
export function timecode(ms) {
  const seconds = Math.floor(ms / 1000);
  return `${String(Math.floor(seconds / 60)).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;
}
export function cost(value) {
  if (value?.hybrid_estimated_amount == null || !value.currency) return "미설정";
  return new Intl.NumberFormat("ko-KR", { style: "currency", currency: value.currency }).format(value.hybrid_estimated_amount);
}
export function badge(element, job) {
  const [label, style] = job.status === "cancelled" ? ["취소됨", ""] : job.status === "queued" ? ["대기", ""] : job.status === "running" ? ["처리 중", "working"] : ({
    success: ["성공", "success"], partial_success: ["부분 성공", "partial"], failure: ["실패", "failure"],
  }[job.outcome] || ["확인 중", ""]);
  element.textContent = label;
  element.className = `badge ${style}`;
}
export let workerAvailable = null;
export function showMode(mode) {
  $("mode-tag").textContent = mode === "local" ? "LOCAL" : "MOCK";
  $("mode-description").textContent = mode === "local" ? "로컬 전사 모드 · 설정한 v1 실행체를 사용하며 외부 STT를 호출하지 않습니다." : "모의 전사 모드 · 실제 음성 인식 결과가 아닙니다.";
}
export function initHealth() {
  poll(async (signal) => {
    const health = await json("/healthz", { signal });
    if (document.body.dataset.page !== "job") showMode(health.pipeline_mode);
    workerAvailable = health.worker_available;
    $("worker-status").className = `worker-status ${workerAvailable ? "is-online" : "is-offline"}`;
    $("worker-label").textContent = workerAvailable ? "처리기 연결됨" : "처리기 연결 안 됨";
    window.dispatchEvent(new Event("worker-status-change"));
  }, () => {
    workerAvailable = null;
    $("worker-status").className = "worker-status";
    $("worker-label").textContent = "처리기 상태 확인 불가";
    window.dispatchEvent(new Event("worker-status-change"));
  });
}
