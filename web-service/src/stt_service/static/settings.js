import { $, json, message, bytes, durationLimit, llmLabel, showMode, scaleBudget } from "./common.js";
import { initConnections } from "./connections.js";
import { initConnectionGuide } from "./connection-guide.js";

const CLOVA_PRESETS = [
  { id: "clova-basic", label: "CLOVA Speech 장문 인식 Basic · 음성 인식 (5원 / 15초 · 기본)", krw: "5" },
  { id: "clova-basic-diarization", label: "CLOVA Speech Basic + 화자 인식 (7원 / 15초)", krw: "7" },
];

const VERTEX_PRESETS = [
  { id: "gemini-3.8-flash-intro", model: "gemini-3.8-flash", label: "Gemini 3.8 Flash · 프로모션 (~2026-12-31, $0.75 / $3.75)", inUsd: "0.75", outUsd: "3.75" },
  { id: "gemini-3.8-flash-std", model: "gemini-3.8-flash", label: "Gemini 3.8 Flash · 기본 요금 (2027-01-01~, $1.50 / $7.50)", inUsd: "1.50", outUsd: "7.50" },
  { id: "gemini-2.5-flash", model: "gemini-2.5-flash", label: "Gemini 2.5 Flash ($0.30 / $2.50)", inUsd: "0.30", outUsd: "2.50" },
  { id: "gemini-2.5-flash-lite", model: "gemini-2.5-flash-lite", label: "Gemini 2.5 Flash-Lite ($0.10 / $0.40)", inUsd: "0.10", outUsd: "0.40" },
  { id: "gemini-2.5-pro", model: "gemini-2.5-pro", label: "Gemini 2.5 Pro · 200K 이하 ($1.25 / $10.00)", inUsd: "1.25", outUsd: "10.00" },
  { id: "gemini-3.1-pro", model: "gemini-3.1-pro", label: "Gemini 3.1 Pro · 200K 이하 ($2.00 / $12.00)", inUsd: "2.00", outUsd: "12.00" },
  { id: "none", model: "", label: "Vertex 미사용 (입력칸 비우기)", inUsd: "", outUsd: "" },
];

const krwNumber = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 2 });

function todayDateValue() {
  const now = new Date();
  const offset = now.getTimezoneOffset() * 60000;
  return new Date(now.getTime() - offset).toISOString().slice(0, 10);
}

function initPricing() {
  const form = $("pricing-form");
  if (!form) return { syncActiveModel() {} };
  const fieldIds = [
    "pricing-clova-preset",
    "pricing-vertex-preset",
    "pricing-currency",
    "pricing-date",
    "pricing-clova-price",
    "pricing-vertex-unit",
    "pricing-vertex-input",
    "pricing-vertex-output",
    "pricing-fx-rate",
  ];
  let state = null, busy = false, fetchingFx = false, fxNote = "", recommendedModel = "";

  function populatePresets() {
    $("pricing-clova-preset").replaceChildren(
      ...CLOVA_PRESETS.map(preset => {
        const option = document.createElement("option");
        option.value = preset.id;
        option.textContent = preset.label;
        return option;
      })
    );
    $("pricing-vertex-preset").replaceChildren(
      ...VERTEX_PRESETS.map(preset => {
        const option = document.createElement("option");
        option.value = preset.id;
        option.textContent = preset.label;
        return option;
      })
    );
  }
  populatePresets();

  function useUsdFx() {
    return $("pricing-currency").value === "KRW" && $("pricing-vertex-unit").value === "usd_fx";
  }

  function validationError() {
    const hasIn = $("pricing-vertex-input").value.trim() !== "";
    const hasOut = $("pricing-vertex-output").value.trim() !== "";
    if (hasIn !== hasOut) {
      return "Vertex 입력 단가와 출력·추론 단가는 함께 입력하거나 둘 다 비워 두세요.";
    }
    if (useUsdFx() && hasIn && hasOut) {
      const fx = $("pricing-fx-rate").valueAsNumber;
      if (!Number.isFinite(fx) || fx <= 0) {
        return "Vertex USD 단가를 원화로 환산하려면 적용 환율(1 USD당 원화)을 입력하거나 ‘현재 환율 불러오기’를 눌러 주세요.";
      }
    }
    return "";
  }

  function updateLabelsAndPreview() {
    const currency = $("pricing-currency").value;
    const isKrw = currency === "KRW";
    const fxMode = useUsdFx();
    $("pricing-vertex-unit-wrap").hidden = !isKrw;
    $("pricing-fx-wrap").hidden = !fxMode;
    $("pricing-clova-label").textContent = `CLOVA Speech 15초당 단가 (${isKrw ? "KRW · 원" : currency})`;
    const unitLabel = fxMode ? "USD" : isKrw ? "KRW · 원" : currency;
    $("pricing-vertex-input-label").textContent = `Vertex 입력 단가 (${unitLabel} / 100만 토큰 · 선택)`;
    $("pricing-vertex-output-label").textContent = `Vertex 출력·추론 단가 (${unitLabel} / 100만 토큰 · 선택)`;
    $("pricing-vertex-input").placeholder = fxMode ? "예: 0.75 (미입력 시 미산정)" : "미입력 시 Vertex 미산정";
    $("pricing-vertex-output").placeholder = fxMode ? "예: 3.75 (미입력 시 미산정)" : "미입력 시 Vertex 미산정";

    if (!fxMode) {
      $("pricing-fx-preview").textContent = "";
      return;
    }
    const inVal = $("pricing-vertex-input").valueAsNumber;
    const outVal = $("pricing-vertex-output").valueAsNumber;
    const fxVal = $("pricing-fx-rate").valueAsNumber;
    const parts = [];
    if (Number.isFinite(inVal) && Number.isFinite(outVal) && Number.isFinite(fxVal) && fxVal > 0) {
      parts.push(
        `환산 적용액(100만 토큰당): 입력 ${krwNumber.format(inVal * fxVal)}원 · 출력·추론 ${krwNumber.format(outVal * fxVal)}원`
      );
    } else if ($("pricing-vertex-input").value.trim() !== "" || $("pricing-vertex-output").value.trim() !== "") {
      parts.push("환율을 입력하거나 ‘현재 환율 불러오기’를 누르면 원화 환산액이 표시됩니다.");
    } else {
      parts.push("Vertex 단가를 비워 두면 환율 없이 CLOVA 단가만 저장할 수 있습니다.");
    }
    if (fxNote) parts.push(fxNote);
    $("pricing-fx-preview").textContent = parts.join(" · ");
  }

  function payload() {
    const currency = $("pricing-currency").value;
    const clova = $("pricing-clova-price").value.trim();
    const vIn = $("pricing-vertex-input").value.trim();
    const vOut = $("pricing-vertex-output").value.trim();
    const fx = $("pricing-fx-rate").value.trim();
    if (useUsdFx() && vIn !== "" && vOut !== "") {
      return {
        currency,
        effective_date: $("pricing-date").value,
        clova_unit_ms: 15000,
        clova_unit_price: clova,
        vertex_input_usd_per_1m: vIn,
        vertex_output_usd_per_1m: vOut,
        usd_krw_rate: fx,
      };
    }
    return {
      currency,
      effective_date: $("pricing-date").value,
      clova_unit_ms: 15000,
      clova_unit_price: clova,
      vertex_input_per_1m: vIn === "" ? null : vIn,
      vertex_output_per_1m: vOut === "" ? null : vOut,
    };
  }

  function controls() {
    updateLabelsAndPreview();
    for (const id of fieldIds) $(id).disabled = busy || !state;
    const error = validationError();
    $("pricing-vertex-output").setCustomValidity(
      $("pricing-vertex-input").value.trim() !== "" !== ($("pricing-vertex-output").value.trim() !== "") ? error : ""
    );
    $("pricing-fx-rate").setCustomValidity(
      useUsdFx() && $("pricing-vertex-input").value.trim() !== "" && $("pricing-vertex-output").value.trim() !== "" && error
        ? error
        : ""
    );
    $("apply-pricing-preset").disabled = busy || !state || !["KRW", "USD"].includes($("pricing-currency").value);
    $("fetch-fx-rate").disabled = busy || fetchingFx || !state || !useUsdFx();
    $("fetch-fx-rate").textContent = fetchingFx ? "환율 조회 중…" : "현재 환율 불러오기";
    $("save-pricing").disabled = busy || fetchingFx || !state || Boolean(error) || !form.checkValidity();
    $("reset-pricing").disabled = busy || fetchingFx || !state || (!state.configured && !state.error);
  }

  function render(data) {
    state = data;
    const badge = $("pricing-state");
    badge.className = "badge" + (data.configured ? " success" : data.error ? " failure" : "");
    badge.textContent = data.configured ? "설정됨" : data.error ? "형식 오류" : "미설정";
    const p = data.pricing;
    if (p?.currency && ![...$("pricing-currency").options].some(opt => opt.value === p.currency)) {
      const opt = document.createElement("option");
      opt.value = p.currency;
      opt.textContent = p.currency;
      $("pricing-currency").append(opt);
    }
    $("pricing-currency").value = p?.currency || "KRW";
    $("pricing-date").value = p?.effective_date || todayDateValue();
    $("pricing-clova-price").value = p?.clova_unit_price != null ? String(p.clova_unit_price) : "";
    const hasUsdFx = p?.currency === "KRW" && p?.usd_krw_rate != null && p?.vertex_input_usd_per_1m != null && p?.vertex_output_usd_per_1m != null;
    if (hasUsdFx) {
      $("pricing-vertex-unit").value = "usd_fx";
      $("pricing-vertex-input").value = String(p.vertex_input_usd_per_1m);
      $("pricing-vertex-output").value = String(p.vertex_output_usd_per_1m);
      $("pricing-fx-rate").value = String(p.usd_krw_rate);
    } else if (p?.currency === "KRW" && p?.vertex_input_per_1m != null) {
      $("pricing-vertex-unit").value = "direct";
      $("pricing-vertex-input").value = String(p.vertex_input_per_1m);
      $("pricing-vertex-output").value = String(p.vertex_output_per_1m);
      $("pricing-fx-rate").value = "";
    } else {
      $("pricing-vertex-unit").value = "usd_fx";
      $("pricing-vertex-input").value = p?.vertex_input_per_1m != null ? String(p.vertex_input_per_1m) : "";
      $("pricing-vertex-output").value = p?.vertex_output_per_1m != null ? String(p.vertex_output_per_1m) : "";
      $("pricing-fx-rate").value = "";
    }
    message("pricing-error", data.error || "");
  }

  async function load() {
    if (busy) return;
    busy = true; controls(); message("pricing-success");
    try { render(await json("/v1/admin/settings/pricing")); }
    catch (error) { message("pricing-error", error.message); }
    finally { busy = false; controls(); }
  }

  $("apply-pricing-preset").addEventListener("click", () => {
    if (busy || !state) return;
    const clovaPreset = CLOVA_PRESETS.find(item => item.id === $("pricing-clova-preset").value);
    const vertexPreset = VERTEX_PRESETS.find(item => item.id === $("pricing-vertex-preset").value);
    const currency = $("pricing-currency").value;
    if (currency === "KRW") {
      if (clovaPreset) $("pricing-clova-price").value = clovaPreset.krw;
      $("pricing-vertex-unit").value = "usd_fx";
    }
    if (vertexPreset) {
      $("pricing-vertex-input").value = vertexPreset.inUsd;
      $("pricing-vertex-output").value = vertexPreset.outUsd;
    }
    if (!$("pricing-date").value) $("pricing-date").value = todayDateValue();
    const needsFx = useUsdFx() && $("pricing-vertex-input").value.trim() !== "" && !$("pricing-fx-rate").value.trim();
    message("pricing-error", needsFx ? "" : validationError());
    message(
      "pricing-success",
      needsFx
        ? "공식 요금표 참고값을 채웠습니다. ‘현재 환율 불러오기’를 누르거나 적용 환율을 입력한 뒤 ‘단가 저장’을 눌러 주세요."
        : currency === "KRW"
          ? "공식 요금표 참고값을 입력칸에 채웠습니다. 환율과 공식 요금표를 확인한 뒤 ‘단가 저장’을 누르세요."
          : "Vertex USD 참고값을 채웠습니다. CLOVA 단가는 현재 통화에 맞춰 입력한 뒤 ‘단가 저장’을 누르세요."
    );
    controls();
    if (needsFx) $("pricing-fx-rate").focus();
  });

  $("fetch-fx-rate").addEventListener("click", async () => {
    if (busy || fetchingFx || !state || !useUsdFx()) return;
    fetchingFx = true; controls(); message("pricing-success"); message("pricing-error");
    try {
      const quote = await json("/v1/admin/settings/pricing/exchange-rate");
      $("pricing-fx-rate").value = String(quote.rate);
      fxNote = `${quote.source} (${quote.as_of} 기준)`;
      message("pricing-error", validationError());
      message("pricing-success", `기준 환율(1 USD = ${krwNumber.format(Number(quote.rate))}원 · ${quote.as_of})을 입력칸에 반영했습니다. ‘단가 저장’을 눌러 적용하세요.`);
    } catch (error) {
      message("pricing-error", error.message);
    } finally {
      fetchingFx = false;
      controls();
    }
  });

  form.addEventListener("input", (event) => {
    if (event.target?.id === "pricing-fx-rate") fxNote = "";
    message("pricing-success");
    message("pricing-error", validationError());
    controls();
  });
  form.addEventListener("change", (event) => {
    const currencyChanged = event.target.id === "pricing-currency";
    if (currencyChanged || event.target.id === "pricing-vertex-unit") {
      if (currencyChanged) $("pricing-clova-price").value = "";
      $("pricing-vertex-input").value = "";
      $("pricing-vertex-output").value = "";
      $("pricing-fx-rate").value = "";
      fxNote = "";
      message("pricing-success", currencyChanged
        ? "비교 통화를 변경했습니다. 새 통화 기준으로 단가를 입력해 주세요."
        : "Vertex 입력 단위를 변경했습니다. 새 단위 기준으로 Vertex 단가를 입력해 주세요.");
    }
    message("pricing-error", validationError());
    controls();
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const error = validationError();
    if (error) { message("pricing-error", error); controls(); return; }
    if (busy || fetchingFx || !state || !form.reportValidity()) return;
    busy = true; controls(); message("pricing-success");
    try {
      const data = await json("/v1/admin/settings/pricing", {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload()),
      });
      render(data);
      message("pricing-success", "서버 기본 단가를 저장했습니다. 완료 작업의 비용·품질 비교 화면에서 바로 확인할 수 있습니다.");
    } catch (err) {
      message("pricing-error", err.message);
    } finally { busy = false; controls(); }
  });
  $("reset-pricing").addEventListener("click", async () => {
    if (busy || fetchingFx || !state) return;
    busy = true; controls(); message("pricing-success");
    try {
      fxNote = "";
      const data = await json("/v1/admin/settings/pricing", { method: "DELETE" });
      render(data);
      message("pricing-success", "서버 기본 단가를 초기화했습니다.");
    } catch (error) {
      message("pricing-error", error.message);
    } finally { busy = false; controls(); }
  });
  load();
  return {
    syncActiveModel(modelName) {
      if (!modelName || modelName === recommendedModel) return;
      recommendedModel = modelName;
      const match = VERTEX_PRESETS
        .filter(item => item.model && (modelName === item.model || modelName.startsWith(item.model + "-")))
        .sort((a, b) => b.model.length - a.model.length)[0];
      if (match) {
        $("pricing-vertex-preset").value = match.id;
        $("pricing-preset-hint").textContent =
          `현재 연결된 Vertex 모델(${modelName})에 맞는 참고 프리셋을 선택했습니다. 버튼으로 채운 뒤 공식 요금표와 환율을 확인해 저장하세요. (2026-11-28 확인 · VAT 별도)`;
      }
    },
  };
}

export function initSettings() {
  const providers = { local_stt_provider: "local-provider", llm_provider: "llm-provider", cloud_stt_provider: "cloud-provider" };
  let loaded, baselinePercent, busy = false, conflict = false;
  const pricing = initPricing();
  function changes() {
    const patch = {};
    if (!loaded) return patch;
    if ($("audio-review-provider").value !== (loaded.audio_review_provider || "none")) {
      patch.audio_review_provider = $("audio-review-provider").value;
    }
    for (const [key, id] of Object.entries(providers)) if ($(id).value !== loaded[key]) patch[key] = $(id).value;
    const budgetPercent = $("budget-percent").valueAsNumber;
    if (Number.isFinite(budgetPercent) && budgetPercent !== baselinePercent) patch.budget_ratio = scaleBudget(budgetPercent, -2);
    return patch;
  }
  function controls() {
    for (const id of [...Object.values(providers), "budget-percent"]) $(id).disabled = busy || !loaded;
    const local = ["v1", "resident", "v2"].includes($("local-provider").value);
    if (loaded) {
      const audio = $("audio-review-provider");
      const audioAvailable = $("local-provider").value === "v2" && loaded.audio_review_ready;
      if ($("local-provider").value !== "v2") audio.value = "none";
      const liveAvailable = $("local-provider").value === "v2" && !!loaded.live_audio_profile;
      audio.querySelector('[value="vertex_gemini"]').disabled = !audioAvailable;
      audio.querySelector('[value="vertex_gemini_live"]').disabled = !liveAvailable;
      audio.disabled = busy || (!liveAvailable && !audioAvailable && audio.value === "none");
      const audioSelected = audio.value !== "none";
      if (!local || audioSelected) $("llm-provider").value = "none";
      $("llm-provider").disabled = busy || !local || audioSelected;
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
      const clovaReady = clovaEngineSelected && clovaConnectionReady && !audioSelected;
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
    $("audio-review-provider").value = value.audio_review_provider || "none";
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
    pricing.syncActiveModel(value.audio_review_provider === "vertex_gemini_live" ? value.live_audio_profile?.model || "" : value.llm_models?.vertex_gemini || "");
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
