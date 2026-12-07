import { $, message } from "./common.js";

// Reuse the connection manager's forms and requests; never duplicate credential fields.
export function initConnectionGuide(connections) {
  const dialog = $("connection-guide"), guideBody = dialog.querySelector(".guide-body"), cards = {}, anchors = {};
  let step = 1, provider = null, auth = null, processingAfterClose = false;
  const summaries = ["어떤 기능을 연결할지 선택해 주세요.", "계정 준비부터 인증 정보를 찾는 위치까지 안내합니다.", "등록만으로 외부 API를 호출하지 않습니다.", "로컬 검사와 외부 API 시험은 서로 다른 확인입니다.", "저장한 연결과 전사에 사용할 모드를 확인합니다."];
  for (const id of ["vertex-connection", "clova-connection", "connections-error", "connections-message"]) {
    const node = $(id), anchor = document.createComment(`${id} home`);
    node.before(anchor); anchors[id] = anchor; cards[id] = node;
  }
  function restore(id) { anchors[id].after(cards[id]); }
  function moveCard() {
    for (const prefix of ["vertex", "clova"]) {
      const id = `${prefix}-connection`;
      if (step >= 3 && provider === prefix) $("guide-card-slot").append(cards[id]);
      else restore(id);
    }
    $("guide-card-slot").hidden = step < 3;
  }
  function status() {
    const row = provider && connections.version(provider), head = provider && connections.connection(provider);
    const stored = !!row && connections.stored(provider) && (provider !== "vertex" || row.config.auth_mode === auth);
    const local = stored && row.check_state === "local_ready";
    const probe = head?.probes.find(record => record.version_id === row?.version_id);
    const tested = probe?.state === "response_received";
    return { row, head, stored, local, probe, tested, applied: stored && head?.active_version === row.version_id };
  }
  function helpFor(result, lastAction) {
    if (provider === "clova") return "입력한 값이 장문 인식 빌더의 설정 → 연동 정보에 있는 Invoke URL·Secret Key인지 확인하세요. 로컬 검사는 제공사의 키 유효성을 확인하지 않습니다. 실제 시험 실패 시 이용 신청·도메인 상태·키를 확인하고, 값을 바꿨다면 이전 단계에서 새 버전으로 등록하세요.";
    if (auth === "adc") return "ADC는 이 서버의 실행 계정에 준비해야 합니다. CLI 설치 → application-default login → 프로젝트·권한을 확인하세요. 등록 후 로그인 파일을 준비하거나 교체했다면 이전 단계에서 새 연결 버전으로 등록해야 합니다. 기존 버전의 인증은 자동 교체되지 않습니다.";
    const code = lastAction?.prefix === provider ? lastAction.result?.report?.code || lastAction.code : null;
    return `${code ? `최근 결과 코드: ${code}. ` : ""}Express에서 발급한 키·지원 모델·이용 조건을 확인하세요. 권한/모델/요금 오류는 키를 반복 호출해도 해결되지 않습니다. 응답 불명확 시 같은 시험 요청으로 기록을 확인하고, 재호출하려면 새 시험을 명시적으로 준비하세요.${result.probe?.state === "unknown" ? " 현재 결과가 불명확하므로 제공사 사용량 기록도 확인하세요." : ""}`;
  }
  function appliedHelp(s) {
    if (!s.applied) return "‘연결 버전 적용’을 누르면 다음 작업에 사용할 인증 버전이 지정됩니다.";
    if (provider === "clova") {
      if (!s.row.config.allow_job_audio_export) return "연결 버전을 적용했습니다. 일반 작업에서 CLOVA를 사용하려면 작업 음성 전송을 허용한 버전을 등록하고 적용하세요.";
      if (!s.head.pipeline_ready) return "연결 버전을 적용했습니다. 서버에 v2 또는 상주 워커 실행체를 설정한 뒤 전사 설정에서 CLOVA를 선택하세요.";
      return "연결 버전을 적용했습니다. 전사 설정에서 v2 또는 상주 워커와 CLOVA Speech를 선택하고 예산을 입력한 뒤 저장하세요.";
    }
    if (s.row.config.allow_job_audio_export) return "연결을 적용했습니다. 음성 검수는 전사 설정에서 로컬 v2와 Vertex Gemini 실제 음성 전송을 선택하세요.";
    if (!s.row.config.allow_text_export) return "연결을 적용했습니다. 전사 작업에서 Vertex를 사용하려면 텍스트 전송을 허용한 버전을 등록하고 적용하세요.";
    if (!s.head.pipeline_ready) return "연결을 적용했습니다. 로컬 STT 실행체 설정이 필요합니다. 준비한 뒤 전사 설정에서 Vertex Gemini를 선택하세요.";
    return "연결을 적용했습니다. 전사 설정에서 로컬 STT와 Vertex Gemini를 선택하고 변경 사항을 저장하세요.";
  }
  function render() {
    if (!dialog.open) return;
    const { busy, data, lastAction } = connections.state(), s = status();
    dialog.dataset.step = String(step);
    $("guide-summary").textContent = summaries[step - 1];
    for (const pane of dialog.querySelectorAll("[data-guide-pane]")) pane.hidden = Number(pane.dataset.guidePane) !== step;
    for (const item of dialog.querySelectorAll("[data-guide-progress]")) {
      if (Number(item.dataset.guideProgress) === step) item.setAttribute("aria-current", "step");
      else item.removeAttribute("aria-current");
    }
    $("guide-auth-choices").hidden = provider !== "vertex";
    $("guide-auth-prompt").hidden = provider !== "vertex" || !!auth;
    $("guide-google-cost").hidden = provider !== "vertex";
    const path = provider === "clova" ? "clova" : `vertex-${auth}`;
    for (const pane of dialog.querySelectorAll("[data-guide-path]")) pane.hidden = pane.dataset.guidePath !== path;
    $("guide-input-help").textContent = provider === "clova" ? "빌더에서 찾은 Invoke URL·Secret Key를 각각 입력하세요. 일반 작업도 연결하려면 작업 음성 전송을 따로 허용하세요." : auth === "adc" ? "서버 ADC 인증을 준비한 실행 계정에서 프로젝트 ID·지역·모델 ID를 등록하세요. 인증 JSON이나 로그인 토큰은 입력하지 않습니다." : "Google Cloud Express에서 발급한 API 키·모델 ID를 입력하세요. 프로젝트 ID·지역은 이 방식에 사용하지 않습니다.";
    $("guide-test-policy").textContent = "설정 검사는 필수이며 외부 호출이 없습니다. 실제 API 시험은 선택입니다. 시험하지 않고 진행하면 제공사 권한·실제 호출 성공 여부는 미확인입니다.";
    const checkFailed = s.row?.check_state === "error";
    $("guide-check-result").textContent = !s.stored ? "입력 또는 인증 방식이 등록한 버전과 다릅니다. 이전 단계에서 새 버전으로 등록해 주세요." : s.local ? `로컬 검사 통과 · 제공사 권한은 미검증.${s.tested ? " 이 버전의 실제 응답 수신 기록이 있습니다. 현재 가용성·요금은 별도입니다." : s.probe ? ` 최근 실제 시험: ${s.probe.state}. 실패·응답 불명확은 성공으로 처리하지 않습니다.` : " 실제 API 시험 기록이 없습니다."}` : checkFailed ? "로컬 검사 실패. 서버 인증 준비·등록 정보를 확인하고 다시 검사하세요." : "아래 ‘설정 검사’를 눌러 등록한 버전을 확인하세요. 모델은 호출하지 않습니다.";
    $("guide-trouble-text").textContent = helpFor(s, lastAction);
    $("guide-review").textContent = provider === "clova" ? "CLOVA Speech · 일반 작업은 로컬 STT에서 v2 또는 상주 워커를 선택하고 제출할 때 음성 전송을 확인해야 합니다." : `Vertex Gemini · ${auth === "adc" ? "서버 ADC" : "Express API 키"} · ${s.row?.config.model || "모델 미설정"}. 전사 텍스트·주변 문맥 전송 ${s.row?.config.allow_text_export ? "허용" : "미허용"}.`;
    if (provider === "vertex" && s.row?.config.allow_job_audio_export) $("guide-review").textContent += ` 음성 검수 허용 · 작업당 최대 ${s.row.config.audio_max_requests_per_job}회.`;
    $("guide-review").textContent += s.tested ? " 실제 API 시험: 이 버전의 과거 응답 수신 기록이며 현재 가용성·무료 사용은 보장하지 않습니다." : s.probe ? ` 실제 API 시험: ${s.probe.state}. 실제 호출 성공은 확인되지 않았습니다.` : " 이 버전의 실제 API 시험 기록 없음 · 제공사 권한·실제 호출 성공은 미확인입니다.";
    $("guide-apply-result").textContent = appliedHelp(s);
    $("guide-open-processing").hidden = !s.applied;
    $("guide-open-processing").disabled = busy;
    $("guide-back").disabled = busy || step === 1;
    $("close-connection-guide").disabled = busy;
    $("guide-reload").hidden = step < 3;
    $("guide-reload").disabled = busy;
    for (const radio of dialog.querySelectorAll('input[name="guide-provider"], input[name="guide-auth"]')) radio.disabled = busy;
    const canNext = step === 1 ? !!provider : step === 2 ? provider === "clova" || !!auth : step === 3 ? s.stored : step === 4 ? s.local : false;
    $("guide-next").hidden = step === 5;
    $("guide-next").disabled = busy || !canNext;
    $("guide-next").textContent = step === 2 ? "준비 완료 · 정보 입력" : step === 4 ? "적용 단계로" : "다음";
    $("guide-finish").hidden = step !== 5;
    $("guide-finish").disabled = busy || !s.local || !s.applied;
    $("guide-progress-note").textContent = busy ? "처리 중… 중복 실행하지 않고 기다려 주세요." : `${step} / 5${step === 3 && !s.stored ? " · 등록한 버전이 필요합니다" : ""}`;
    const unavailable = !data ? "연결 정보를 불러오지 못했거나 불러오는 중입니다. 정보 입력 단계에서 다시 불러올 수 있습니다." : !data.secret_storage_available ? "이 서버에서는 인증 정보 암호화 보관이 준비되지 않았습니다. 안내 확인은 가능하지만 새 버전 등록은 할 수 없습니다." : "";
    message("guide-notice", unavailable);
    if (provider && step >= 3) {
      $(`${provider}-check`).disabled = busy || !s.stored;
      $(`${provider}-publish`).disabled = busy || step !== 5 || !s.local || s.applied;
      $(`${provider}-probe`).disabled ||= !s.local;
    }
  }
  function setStep(value) {
    step = value; moveCard(); connections.refresh();
    $("guide-heading").focus({ preventScroll: true }); guideBody.scrollTop = 0;
  }
  function close() { if (!connections.state().busy) dialog.close(); }
  $("start-connection-guide").addEventListener("click", () => {
    step = 1; provider = null; auth = null; processingAfterClose = false;
    for (const radio of dialog.querySelectorAll('input[name="guide-provider"], input[name="guide-auth"]')) radio.checked = false;
    connections.clearSecrets();
    for (const prefix of ["vertex", "clova"]) {
      for (const field of ["probe-export", "probe-cost", "revoke-consent"]) $(`${prefix}-${field}`).checked = false;
      cards[`${prefix}-connection`].querySelector(".connection-probe").open = false;
    }
    for (const id of ["connections-error", "connections-message"]) $("guide-notifications").append(cards[id]);
    dialog.showModal(); setStep(1);
  });
  for (const radio of dialog.querySelectorAll('input[name="guide-provider"]')) radio.addEventListener("change", () => { provider = radio.value; render(); });
  for (const radio of dialog.querySelectorAll('input[name="guide-auth"]')) radio.addEventListener("change", () => { auth = radio.value; render(); });
  $("guide-next").addEventListener("click", () => {
    if ($("guide-next").disabled) return;
    if (step === 2 && provider === "vertex" && $("vertex-auth").value !== auth) {
      $("vertex-auth").value = auth; $("vertex-auth").dispatchEvent(new Event("change", { bubbles: true }));
    }
    setStep(step + 1);
  });
  $("guide-back").addEventListener("click", () => { if (!$("guide-back").disabled) setStep(step - 1); });
  $("close-connection-guide").addEventListener("click", close);
  $("guide-finish").addEventListener("click", close);
  $("guide-reload").addEventListener("click", () => connections.reload());
  dialog.addEventListener("cancel", event => { if (connections.state().busy) event.preventDefault(); });
  dialog.addEventListener("close", () => {
    connections.clearSecrets();
    for (const prefix of ["vertex", "clova"]) {
      for (const field of ["probe-export", "probe-cost", "revoke-consent"]) $(`${prefix}-${field}`).checked = false;
    }
    for (const id of Object.keys(cards)) restore(id);
    connections.refresh();
    if (processingAfterClose) {
      const form = $("settings-form"), cloud = $("cloud-provider"), local = $("local-provider");
      const field = provider === "clova" && !cloud.disabled ? cloud : local.disabled ? form : local;
      form.scrollIntoView({ block: "start" });
      field.focus({ preventScroll: true });
    } else $("start-connection-guide").focus();
  });
  for (const prefix of ["vertex", "clova"]) {
    cards[`${prefix}-connection`].addEventListener("input", () => connections.refresh());
    cards[`${prefix}-connection`].addEventListener("change", () => connections.refresh());
  }
  $("guide-copy-adc").addEventListener("click", async () => {
    try { await navigator.clipboard.writeText($("guide-adc-command").textContent); message("guide-copy-message", "명령을 복사했습니다. 프로젝트 ID를 바꾸고 서버 PC 터미널에서 실행하세요."); }
    catch { message("guide-copy-message", "자동 복사를 사용할 수 없습니다. 위 명령을 선택해 직접 복사하세요."); }
  });
  $("guide-open-processing").addEventListener("click", () => {
    processingAfterClose = true; close();
  });
  connections.subscribe(render);
}
