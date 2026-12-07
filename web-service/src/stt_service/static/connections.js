import { $, json, message, timestamp } from "./common.js";

export function initConnections() {
  const root = "/v1/admin/connections", providers = { vertex: "vertex_gemini", clova: "clova" };
  const prefixes = Object.keys(providers);
  let csrf = null, busy = false, data = null, lastAction = null;
  const listeners = new Set();
  const selected = prefix => data?.connections.find(x => x.provider === providers[prefix]);
  const version = prefix => selected(prefix)?.versions.find(x => x.version_id === $(`${prefix}-version`).value);
  function selectTab(prefix) {
    for (const name of prefixes) {
      const active = name === prefix;
      const tab = $(`${name}-tab`);
      tab.setAttribute("aria-selected", String(active));
      tab.tabIndex = active ? 0 : -1;
      $(`${name}-panel`).hidden = !active;
    }
  }
  function inputConfig(prefix) {
    return prefix === "vertex" ? {
      auth_mode: $("vertex-auth").value, project_id: $("vertex-auth").value === "adc" ? $("vertex-project").value : null,
      location: $("vertex-auth").value === "adc" ? $("vertex-location").value : "global", model: $("vertex-model").value,
      audio_max_hedge_calls: Number($("vertex-audio-hedges").value),
      audio_max_requests_per_job: Number($("vertex-audio-max").value), allow_job_audio_export: $("vertex-audio-export").checked,
      max_requests_per_job: Number($("vertex-max-requests").value), max_output_tokens: Number($("vertex-max-output").value), allow_text_export: $("vertex-export").checked,
    } : { language: $("clova-language").value, allow_audio_export: $("clova-export").checked, allow_job_audio_export: $("clova-job-export").checked };
  }
  function stored(prefix) {
    const row = version(prefix);
    if (!row) return false;
    const config = prefix === "vertex" ? {allow_job_audio_export: false, audio_max_requests_per_job: 160, audio_max_hedge_calls: 0, ...row.config} : row.config;
    return !row.revoked && row.credential_configured && !$(`${prefix}-secret`).value &&
      (prefix !== "clova" || !$("clova-url").value) &&
      Object.entries(inputConfig(prefix)).every(([key, value]) => config[key] === value);
  }
  function controls() {
    for (const prefix of prefixes) {
      const row = version(prefix), enabled = !!row && !row.revoked;
      const matchesVersion = stored(prefix);
      $(`${prefix}-fields`).disabled = busy || !data;
      $(`${prefix}-save`).disabled = busy || !data || !data.secret_storage_available;
      for (const action of ["check", "publish"]) $(`${prefix}-${action}`).disabled = busy || !matchesVersion;
      $(`${prefix}-disable`).disabled = busy || !selected(prefix);
      $(`${prefix}-version`).disabled = busy || !selected(prefix)?.versions.length;
      $(`${prefix}-probe`).disabled = busy || !matchesVersion || !$(`${prefix}-probe-export`).checked || !$(`${prefix}-probe-cost`).checked;
      $(`${prefix}-new-probe`).disabled = busy || !enabled;
      $(`${prefix}-revoke`).disabled = busy || !enabled || !$(`${prefix}-revoke-consent`).checked;
      let target = "";
      if (enabled) {
        const config = row.config;
        const scope = prefix === "vertex" ? "전사 텍스트" : "작업 음성";
        const allowed = prefix === "vertex" ? config.allow_text_export : config.allow_job_audio_export;
        const model = prefix === "vertex" ? config.model : "CLOVA Speech";
        target = matchesVersion
          ? `적용 대상 · ${row.version_id.slice(0, 8)} · ${model} · ${scope} 전송 ${allowed ? "허용" : "차단"}${prefix === "vertex" ? " · 음성 검수 " + (config.allow_job_audio_export ? "허용" : "차단") : ""}`
          : "입력값이 등록한 버전과 다릅니다. ‘새 버전 등록’ 후 적용하세요.";
      }
      message(`${prefix}-apply-target`, target);
    }
    const keyMode = $("vertex-auth").value === "api_key";
    $("vertex-secret").disabled = busy || !keyMode;
    $("vertex-project").disabled = busy || keyMode;
    $("vertex-location").disabled = busy || keyMode;
    $("reload-connections").disabled = busy;
    for (const listener of listeners) listener();
  }
  function clearSecrets() { for (const id of ["vertex-secret", "clova-secret", "clova-url"]) $(id).value = ""; }
  function clovaAvailability(connection) {
    if (connection.pipeline_ready) return "전사 설정에서 v2 또는 상주 워커와 CLOVA를 선택할 수 있습니다.";
    const active = connection.versions.find(row => row.version_id === connection.active_version);
    if (!active) return "일반 작업에 사용하려면 작업 음성 전송을 허용한 연결 버전을 적용하세요.";
    if (!active.config.allow_job_audio_export) return "일반 작업에서 CLOVA를 사용하려면 작업 음성 전송을 허용한 버전을 등록하고 적용하세요.";
    return "CLOVA 재전사에는 v2 또는 상주 워커 실행체 설정이 필요합니다.";
  }
  function show(prefix) {
    const connection = selected(prefix), row = version(prefix), config = row?.config;
    clearSecrets();
    if (config) {
      if (prefix === "vertex") {
        $("vertex-auth").value = config.auth_mode;
        $("vertex-project").value = config.project_id || "";
        $("vertex-location").value = config.location;
        $("vertex-model").value = config.model;
        $("vertex-audio-hedges").value = config.audio_max_hedge_calls ?? 0;
        $("vertex-audio-max").value = config.audio_max_requests_per_job ?? 160;
        $("vertex-audio-export").checked = !!config.allow_job_audio_export;
        $("vertex-max-requests").value = config.max_requests_per_job;
        $("vertex-max-output").value = config.max_output_tokens;
        $("vertex-export").checked = config.allow_text_export;
      } else {
        $("clova-language").value = config.language;
        $("clova-export").checked = config.allow_audio_export;
        $("clova-job-export").checked = config.allow_job_audio_export ?? false;
      }
    }
    $(`${prefix}-reuse`).checked = false;
    const state = { registered: "등록·미검증", local_ready: "로컬 검사 통과", error: "설정 재확인 필요" };
    const checkBadge = $(`${prefix}-check-state`);
    checkBadge.textContent = row ? row.revoked ? "폐기됨" : state[row.check_state] : "등록된 웹 연결 없음";
    checkBadge.className = `badge${row?.revoked || row?.check_state === "error" ? " partial" : ""}`;
    const applied = connection.active_version
      ? connection.active_version === row?.version_id ? "이 버전 적용 중" : "다른 버전 적용 중"
      : connection.legacy_configured ? "기존 서버 파일 설정 사용" : "적용한 연결 버전 없음";
    message(`${prefix}-apply-state`, applied);
    $(`${prefix}-apply-state`).className = connection.active_version ? "badge success" : "badge";
    const availability = prefix === "clova" ? clovaAvailability(connection) : connection.pipeline_ready ? "연결을 적용한 뒤 전사 설정에서 Vertex를 선택하세요." : "로컬 STT 실행체 설정이 필요합니다.";
    message(`${prefix}-connection-hint`, availability);
    const probe = connection?.probes.find(x => x.version_id === row?.version_id);
    $(`${prefix}-probe-state`).textContent = probe ? `마지막 시험: ${probe.state} · ${timestamp(probe.created_at)}${probe.report?.code ? ` · ${probe.report.code}` : ""}. 이 버전의 과거 시험이며 현재 가용성·무료 적용을 보장하지 않습니다.` : "이 버전의 실제 시험 기록 없음";
    controls();
  }
  function render(value, newPrefix = null) {
    data = value;
    for (const prefix of prefixes) {
      const connection = selected(prefix), dropdown = $(`${prefix}-version`), previous = dropdown.value;
      dropdown.replaceChildren(...connection.versions.map(row => {
        const option = document.createElement("option"); option.value = row.version_id;
        option.textContent = `${timestamp(row.created_at)} · ${row.version_id.slice(0, 8)}${row.revoked ? " · 폐기" : row.version_id === connection.active_version ? " · 적용 중" : ""}`;
        return option;
      }));
      dropdown.value = (prefix !== newPrefix && connection.versions.some(x => x.version_id === previous) ? previous : null) || connection.draft_version || connection.active_version || connection.versions[0]?.version_id || "";
      show(prefix);
    }
  }
  async function load() {
    if (busy) return;
    busy = true; controls(); message("connections-error");
    try {
      csrf = (await json(`${root}/session`)).csrf_token;
      render(await json(root, { headers: { "X-STT-CSRF": csrf } }));
      message("connections-message", "저장·설정 검사는 모델을 호출하지 않습니다. 실제 시험과 신규 작업 적용은 별도입니다.");
    } catch (error) { message("connections-error", error.message); }
    finally { busy = false; controls(); }
  }
  async function post(path, body, key) {
    return json(root + path, { method: "POST", headers: { "Content-Type": "application/json", "X-STT-CSRF": csrf, ...(key ? { "Idempotency-Key": key } : {}) }, body: body == null ? undefined : JSON.stringify(body) });
  }
  function actionFeedback(prefix, kind, result) {
    const label = prefix === "clova" ? "CLOVA Speech" : "Vertex Gemini";
    if (kind === "save") {
      const next = prefix === "clova" && !version(prefix)?.config.allow_job_audio_export
        ? " 일반 작업에서 사용하려면 작업 음성 전송을 허용한 버전을 등록하세요." : "";
      return `${label} 연결 버전을 등록했습니다. 설정 검사를 진행하세요.${next}`;
    }
    if (kind === "check") return result.state === "local_ready"
      ? "로컬 설정 검사를 통과했습니다. 제공사 권한 검증은 수행하지 않았습니다. 준비가 됐다면 연결 버전을 적용하세요."
      : `로컬 설정 검사에 실패했습니다. ${result.code ? `${result.code} · ` : ""}인증 준비와 입력값을 확인하세요.`;
    if (kind === "publish") {
      if (prefix === "clova") return `${label} 연결 버전을 적용했습니다. ${clovaAvailability(selected(prefix))}`;
      if (version(prefix)?.config.allow_job_audio_export) return `${label} 연결 버전을 적용했습니다. 로컬 v2와 Vertex 음성 검수를 선택할 수 있습니다.`;
      if (!version(prefix)?.config.allow_text_export) return `${label} 연결 버전을 적용했습니다. 전사에 사용하려면 텍스트 전송을 허용한 버전을 등록하고 적용하세요.`;
      return `${label} 연결 버전을 적용했습니다. ${selected(prefix).pipeline_ready ? "전사 설정에서 Vertex Gemini를 선택하고 저장하세요." : "전사에 사용하려면 로컬 STT 실행체를 설정하세요."}`;
    }
    if (kind === "disable") return `${label} 연결 사용을 중지했습니다. 다시 사용하려면 연결 버전을 적용하세요.`;
    if (kind === "revoke") return `${label} 인증 버전을 폐기했습니다.`;
    return `시험 결과 · ${result.state}. ${result.report?.code || "사용량과 금액은 제공사 기록에서 확인하세요."}`;
  }
  async function action(prefix, kind) {
    if (busy || !data || !csrf) return;
    if (["publish", "check", "probe"].includes(kind) && !stored(prefix)) return;
    const connection = selected(prefix), row = version(prefix), base = `/${providers[prefix]}`;
    let path, payload, key;
    if (kind === "save") {
      const config = inputConfig(prefix);
      payload = { expected_revision: connection.revision, config, secret: $(`${prefix}-secret`).value || null, invoke_url: prefix === "clova" ? $("clova-url").value || null : null, reuse_version: $(`${prefix}-reuse`).checked ? row?.version_id : null };
      path = base;
    } else if (kind === "probe") {
      if (!$(`${prefix}-probe-export`).checked || !$(`${prefix}-probe-cost`).checked || !row) return;
      const storage = `capstone.stt.connection-probe.${prefix}`;
      let pending;
      try { pending = JSON.parse(sessionStorage.getItem(storage)); } catch { /* Generate only on an explicit test click. */ }
      if (!pending || pending.version !== row.version_id) { pending = { version: row.version_id, key: crypto.randomUUID() }; try { sessionStorage.setItem(storage, JSON.stringify(pending)); } catch { message("connections-error", "시험 요청 ID를 저장하지 못했습니다. 중복 시험을 피하려면 이 페이지를 유지해 주세요."); return; } }
      path = `${base}/${row.version_id}/probe`; key = pending.key; payload = { confirm_export: true, confirm_cost: true };
    } else {
      path = kind === "disable" ? `${base}/disable` : `${base}/${row?.version_id}/${kind}`;
      payload = kind === "check" ? null : { expected_revision: connection.revision, confirm_invalidate_resume: $(`${prefix}-revoke-consent`).checked };
    }
    busy = true; controls(); message("connections-error");
    try {
      const result = await post(path, payload, key);
      if (result.connections) render(result, kind === "save" ? prefix : null);
      else render(await json(root, { headers: { "X-STT-CSRF": csrf } }));
      message("connections-message", actionFeedback(prefix, kind, result));
      lastAction = { prefix, kind, ok: true, versionId: version(prefix)?.version_id, result };
      if (["publish", "disable", "revoke"].includes(kind)) window.dispatchEvent(new Event("connections-changed"));
    } catch (error) { lastAction = { prefix, kind, ok: false, code: error.code }; message("connections-error", `${error.message} 저장 응답이 불명확하면 다시 불러와 버전을 확인하세요. 자동 재전송하지 않습니다.`); }
    finally { clearSecrets(); busy = false; controls(); }
  }
  for (const [index, prefix] of prefixes.entries()) {
    const tab = $(`${prefix}-tab`);
    tab.addEventListener("click", () => selectTab(prefix));
    tab.addEventListener("keydown", event => {
      const offset = { ArrowLeft: -1, ArrowRight: 1, Home: -index, End: prefixes.length - 1 - index }[event.key];
      if (offset === undefined) return;
      event.preventDefault();
      const target = prefixes[(index + offset + prefixes.length) % prefixes.length];
      selectTab(target);
      $(`${target}-tab`).focus();
    });
    for (const kind of ["save", "check", "publish", "disable", "probe", "revoke"]) $(`${prefix}-${kind}`).addEventListener("click", () => action(prefix, kind));
    for (const field of ["probe-export", "probe-cost", "revoke-consent"]) $(`${prefix}-${field}`).addEventListener("change", controls);
    $(`${prefix}-version`).addEventListener("change", () => show(prefix));
    $(`${prefix}-new-probe`).addEventListener("click", () => { if (busy) return; try { sessionStorage.removeItem(`capstone.stt.connection-probe.${prefix}`); } catch { return; } $(`${prefix}-probe-export`).checked = false; $(`${prefix}-probe-cost`).checked = false; controls(); message("connections-message", "새 시험은 다시 전송·과금 확인 후 시작합니다. 이전 시험 요청을 취소하지 않습니다."); });
  }
  $("vertex-auth").addEventListener("change", () => { $("vertex-secret").value = ""; $("vertex-reuse").checked = false; controls(); });
  $("reload-connections").addEventListener("click", load);
  load();
  return {
    state: () => ({ busy, data, lastAction }), connection: selected, version, stored,
    inputConfig, clearSecrets, reload: load, refresh: controls,
    subscribe(listener) { listeners.add(listener); listener(); return () => listeners.delete(listener); },
  };
}
