import { $, json, message, timestamp } from "./common.js";

export function initConnections() {
  const root = "/v1/admin/connections", providers = { vertex: "vertex_gemini", clova: "clova" };
  let csrf = null, busy = false, data = null, lastAction = null;
  const listeners = new Set();
  const selected = prefix => data?.connections.find(x => x.provider === providers[prefix]);
  const version = prefix => selected(prefix)?.versions.find(x => x.version_id === $(`${prefix}-version`).value);
  function inputConfig(prefix) {
    return prefix === "vertex" ? {
      auth_mode: $("vertex-auth").value, project_id: $("vertex-auth").value === "adc" ? $("vertex-project").value : null,
      location: $("vertex-auth").value === "adc" ? $("vertex-location").value : "global", model: $("vertex-model").value,
      max_requests_per_job: Number($("vertex-max-requests").value), max_output_tokens: Number($("vertex-max-output").value), allow_text_export: $("vertex-export").checked,
    } : { language: $("clova-language").value, allow_audio_export: $("clova-export").checked, allow_job_audio_export: $("clova-job-export").checked };
  }
  function stored(prefix) {
    const row = version(prefix);
    return !!row && !row.revoked && row.credential_configured && !$(`${prefix}-secret`).value &&
      (prefix !== "clova" || !$("clova-url").value) &&
      Object.entries(inputConfig(prefix)).every(([key, value]) => row.config[key] === value);
  }
  function controls() {
    for (const prefix of Object.keys(providers)) {
      const row = version(prefix), enabled = !!row && !row.revoked;
      $(`${prefix}-fields`).disabled = busy || !data;
      $(`${prefix}-save`).disabled = busy || !data || !data.secret_storage_available;
      for (const action of ["check", "publish"]) $(`${prefix}-${action}`).disabled = busy || !enabled;
      $(`${prefix}-disable`).disabled = busy || !selected(prefix);
      $(`${prefix}-version`).disabled = busy || !selected(prefix)?.versions.length;
      $(`${prefix}-probe`).disabled = busy || !enabled || !$(`${prefix}-probe-export`).checked || !$(`${prefix}-probe-cost`).checked;
      $(`${prefix}-new-probe`).disabled = busy || !enabled;
      $(`${prefix}-revoke`).disabled = busy || !enabled || !$(`${prefix}-revoke-consent`).checked;
    }
    const keyMode = $("vertex-auth").value === "api_key";
    $("vertex-secret").disabled = busy || !keyMode;
    $("vertex-project").disabled = busy || keyMode;
    $("vertex-location").disabled = busy || keyMode;
    $("reload-connections").disabled = busy;
    for (const listener of listeners) listener();
  }
  function clearSecrets() { for (const id of ["vertex-secret", "clova-secret", "clova-url"]) $(id).value = ""; }
  function show(prefix) {
    const connection = selected(prefix), row = version(prefix), config = row?.config;
    clearSecrets();
    if (config) {
      if (prefix === "vertex") {
        $("vertex-auth").value = config.auth_mode;
        $("vertex-project").value = config.project_id || "";
        $("vertex-location").value = config.location;
        $("vertex-model").value = config.model;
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
    const state = { registered: "등록·미검증", local_ready: "로컬 준비 확인 · 권한 미검증", error: "설정 재확인 필요" };
    $(`${prefix}-connection-state`).textContent = `${row ? `${row.revoked ? "폐기됨" : state[row.check_state]} · 등록 ${timestamp(row.created_at)}` : "등록된 웹 연결 없음"} · ${connection?.active_version ? "신규 적용 버전 있음" : connection?.legacy_configured ? "기존 서버 파일 설정 사용" : "신규 적용 중지/미설정"}${prefix === "clova" ? (connection?.pipeline_ready ? " · 상주 워커 설정에서 CLOVA 선택 가능" : " · 상주 워커 또는 작업 음성 전송 허용 설정 필요") : connection?.pipeline_ready ? " · 적용 후 전사 설정에서 Vertex 선택 가능" : " · 로컬 STT 실행체 설정 필요"}`;
    const probe = connection?.probes.find(x => x.version_id === row?.version_id);
    $(`${prefix}-probe-state`).textContent = probe ? `마지막 시험: ${probe.state} · ${timestamp(probe.created_at)}${probe.report?.code ? ` · ${probe.report.code}` : ""}. 이 버전의 과거 시험이며 현재 가용성·무료 적용을 보장하지 않습니다.` : "이 버전의 실제 시험 기록 없음";
    controls();
  }
  function render(value, newPrefix = null) {
    data = value;
    for (const prefix of Object.keys(providers)) {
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
  async function action(prefix, kind) {
    if (busy || !data || !csrf) return;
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
      else { render(await json(root, { headers: { "X-STT-CSRF": csrf } })); message("connections-message", kind === "check" ? `설정 검사: ${result.state}. 모델 호출·권한 검증은 수행하지 않았습니다.` : `시험 결과: ${result.state}. ${result.report?.code || "사용량·금액은 제공사 기록에서도 확인하세요."}`); }
      lastAction = { prefix, kind, ok: true, versionId: version(prefix)?.version_id, result };
      if (["publish", "disable", "revoke"].includes(kind)) window.dispatchEvent(new Event("connections-changed"));
    } catch (error) { lastAction = { prefix, kind, ok: false, code: error.code }; message("connections-error", `${error.message} 저장 응답이 불명확하면 다시 불러와 버전을 확인하세요. 자동 재전송하지 않습니다.`); }
    finally { clearSecrets(); busy = false; controls(); }
  }
  for (const prefix of Object.keys(providers)) {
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
