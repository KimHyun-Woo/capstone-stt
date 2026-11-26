import { $, json, message, bytes, durationLimit, llmLabel, showMode, scaleBudget } from "./common.js";
import { initConnections } from "./connections.js";
import { initConnectionGuide } from "./connection-guide.js";

export function initSettings() {
  const providers = { local_stt_provider: "local-provider", llm_provider: "llm-provider", cloud_stt_provider: "cloud-provider" };
  let loaded, baselinePercent, busy = false, conflict = false;
  function changes() {
    const patch = {};
    if (!loaded) return patch;
    for (const [key, id] of Object.entries(providers)) if ($(id).value !== loaded[key]) patch[key] = $(id).value;
    const budgetPercent = $("budget-percent").valueAsNumber;
    if (Number.isFinite(budgetPercent) && budgetPercent !== baselinePercent) patch.budget_ratio = scaleBudget(budgetPercent, -2);
    return patch;
  }
  function controls() {
    for (const id of [...Object.values(providers), "budget-percent"]) $(id).disabled = busy || !loaded;
    const local = ["v1", "resident", "v2"].includes($("local-provider").value);
    if (loaded) {
      if (!local) $("llm-provider").value = "none";
      $("llm-provider").disabled = busy || !local;
      $("llm-mode-summary").textContent = `${$("llm-provider").value === loaded.llm_provider ? "새 작업 LLM" : "저장 후 적용할 LLM"}: ${llmLabel($("llm-provider").value)}`;
      $("llm-mode-help").textContent = !local
        ? "LLM 판별은 로컬 STT를 선택한 뒤 사용할 수 있습니다. Mock에서는 호출하지 않습니다."
        : "준비된 모드만 선택할 수 있습니다. 서버 파일 변경은 재시작 후, 웹 Vertex 연결 변경은 신규 작업부터 적용합니다. LLM은 원문을 교정하지 않고 의심 위치·위험도를 판별합니다.";
      if ($("llm-provider").value === "vertex_gemini") {
        $("llm-mode-help").textContent += " Vertex Gemini는 전사 텍스트와 주변 문맥을 Google Cloud로 전송합니다.";
      }
      const cloud = $("cloud-provider");
      const clovaEngineSelected = ["resident", "v2"].includes($("local-provider").value);
      const clovaEngineAvailable = loaded.supported_providers.local_stt.some(provider => ["resident", "v2"].includes(provider));
      const clovaConnectionReady = loaded.supported_providers.cloud_stt.includes("clova");
      const clovaReady = clovaEngineSelected && clovaConnectionReady;
      for (const option of cloud.options) {
        option.disabled = (option.value === "mock" && local) || (option.value === "clova" && !clovaReady);
      }
      if (!local) cloud.value = "mock";
      else if (!clovaReady || cloud.value !== "clova") cloud.value = "none";
      cloud.disabled = busy || !clovaReady;
      const clovaSelected = cloud.value === "clova";
      const budget = $("budget-percent");
      budget.disabled = busy || (local && !clovaSelected);
      if (!clovaEngineAvailable) $("provider-note").textContent = "CLOVA 구간 재전사를 사용하려면 서버에 v2 또는 상주 워커 실행체를 먼저 설정하세요.";
      else if (!clovaEngineSelected) $("provider-note").textContent = "CLOVA 구간 재전사를 사용하려면 로컬 STT에서 v2 또는 상주 워커를 선택하세요.";
      else if (!clovaConnectionReady) $("provider-note").textContent = "외부 서비스 연결에서 작업 음성 전송을 허용한 CLOVA 연결 버전을 등록하고 적용하세요.";
      else $("provider-note").textContent = "제출자가 전송을 확인한 작업의 선택 음성 구간을 CLOVA에 보낼 수 있습니다.";
      message("clova-budget-warning", clovaSelected && budget.valueAsNumber === 0
        ? "예산이 0%면 CLOVA를 호출하지 않습니다. 재전사를 사용하려면 0%보다 큰 예산을 입력하세요."
        : "");
      if (clovaSelected) {
        $("budget-help").textContent = "전체 오디오의 CLOVA 예상 비용 대비 상한입니다. 15초 단위로 추정하며 실제 청구액은 별도입니다.";
      } else {
        $("budget-help").textContent = local ? "외부 STT를 선택하면 예산이 적용됩니다. Vertex LLM 비용은 별도입니다." : "Mock 재전사에 사용하는 모의 예산입니다.";
      }
    }
    $("save-settings").disabled = busy || conflict || !loaded || !$("settings-form").checkValidity() || !Object.keys(changes()).length;
    $("reload-settings").disabled = busy;
  }
  function render(value) {
    loaded = value; conflict = false;
    for (const [key, id] of Object.entries(providers)) {
      const role = key.replace("_provider", "");
      const choices = role === "llm" && value.llm_options?.length
        ? value.llm_options : value.supported_providers[role].map(provider => ({ provider, selectable: true }));
      const options = choices.map(choice => {
        const provider = choice.provider;
        const option = document.createElement("option");
        option.value = provider; option.textContent = provider === "none" ? "사용 안 함" : provider === "mock" ? "Mock · 모의 제공사" : provider === "v1" ? "로컬 STT · v1 실행체" : provider === "v2" ? "로컬 STT · v2 실행체" : provider === "resident" ? "로컬 STT · 상주 워커" : provider === "ollama" ? `로컬 LLM · ${value.llm_models.ollama}` : provider === "vertex_gemini" ? `Vertex Gemini · ${value.llm_models.vertex_gemini}` : provider;
        if (provider === "clova") option.textContent = "CLOVA Speech · 구간 재전사";
        if (role === "llm") {
          option.textContent = `${choice.label || llmLabel(provider)}${choice.model ? ` · ${choice.model}` : ""}${choice.selectable ? "" : " · 준비 필요"}`;
          option.disabled = !choice.selectable;
        }
        return option;
      });
      if (!options.some(option => option.value === value[key])) {
        const unavailable = document.createElement("option"); unavailable.value = value[key]; unavailable.textContent = "현재 제공사 · 실행체 설정 없음"; unavailable.disabled = true; options.push(unavailable);
      }
      $(id).replaceChildren(...options); $(id).value = value[key];
    }
    $("budget-percent").value = String(scaleBudget(value.budget_ratio, 2));
    baselinePercent = $("budget-percent").valueAsNumber;
    showMode(value);
    $("settings-mode-tag").textContent = value.pipeline_mode === "local" ? "LOCAL" : "MOCK";
    const availability = (value.llm_options || []).filter(choice => choice.provider !== "none").map(choice => {
      const item = document.createElement("li");
      item.textContent = `${choice.label}: ${choice.reason}`;
      return item;
    });
    $("llm-availability").replaceChildren(...availability);
    $("settings-formats").textContent = value.limits.supported_extensions.map(x => x.slice(1).toUpperCase()).join(" · ");
    $("settings-size").textContent = `최대 ${bytes(value.limits.max_file_bytes)}`;
    $("settings-duration").textContent = `최대 ${durationLimit(value.limits.max_duration_ms)}`;
  }
  async function load() {
    if (busy) return;
    busy = true; controls(); message("settings-success");
    try { render(await json("/v1/admin/settings")); message("settings-error"); }
    catch (error) { message("settings-error", error.message); }
    finally { busy = false; controls(); }
  }
  $("settings-form").addEventListener("input", () => { message("settings-success"); controls(); });
  $("settings-form").addEventListener("change", controls);
  $("reload-settings").addEventListener("click", load);
  $("settings-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const patch = changes();
    if (busy || conflict || !loaded || !Object.keys(patch).length || !$("settings-form").reportValidity()) return;
    busy = true; controls(); message("settings-success");
    try {
      const value = await json("/v1/admin/settings", {
        method: "PATCH", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...patch, expected_revision: loaded.revision }),
      });
      render(value); message("settings-error");
      const noClovaCalls = value.cloud_stt_provider === "clova" && value.budget_ratio === 0;
      message("settings-success", `설정을 저장했습니다. 새로 접수하는 작업부터 적용됩니다.${noClovaCalls ? " 예산이 0%여서 CLOVA는 호출하지 않습니다." : ""}`);
    } catch (error) {
      conflict = error.status === 409;
      message("settings-error", conflict ? "다른 화면에서 설정이 변경되었습니다. 입력값을 확인한 후 ‘다시 불러오기’로 최신 설정을 불러와 주세요." : error.message);
    } finally { busy = false; controls(); }
  });
  window.addEventListener("connections-changed", () => {
    if (!busy && !Object.keys(changes()).length) load();
    else { conflict = true; message("settings-error", "연결 설정이 변경됐습니다. 편집값은 유지하며 다시 불러온 뒤 전사 설정을 저장해 주세요."); controls(); }
  });
  initConnectionGuide(initConnections());
  load();
}
