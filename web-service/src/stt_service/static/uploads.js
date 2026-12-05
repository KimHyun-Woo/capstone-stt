import { $, json, message, bytes, durationLimit, llmLabel, localSttLabel, scaleBudget } from "./common.js";

import { audioScope } from "./audio-review.js";

export function initUploads(onChange) {
  const storage = "capstone.stt.uploads.v2", legacy = "capstone.stt.pending-upload.v1";
  const validId = value => /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value || "");
  const statuses = new Set(["ready", "needs_file", "validating", "invalid", "sending", "accepted", "inspection_failed", "duplicate", "failed", "uncertain", "blocked"]);
  let items = [], limits, queue, active = false, loading = false, stop = false, targetId = null, clovaRequired = false;
  let geminiReview = false, liveProfile = null, settingsSnapshot = null, lastLimitsFetch = 0, blockerAction = null;
  try {
    const saved = JSON.parse(sessionStorage.getItem(storage));
    if (Array.isArray(saved)) items = saved.filter(x => validId(x.id) && validId(x.key) && typeof x.name === "string" && Number.isSafeInteger(x.size) && x.size >= 0 && ["reject", "create"].includes(x.policy) && statuses.has(x.status)).map(x => ({
      id: x.id, key: x.key, name: x.name, size: x.size, policy: x.policy,
      status: ["ready", "validating", "sending", "blocked", "uncertain"].includes(x.status) ? "needs_file"
        : x.status === "accepted" && x.error ? "inspection_failed" : x.status,
      attempted: !!x.attempted, jobId: validId(x.jobId) ? x.jobId : null, existingId: validId(x.existingId) ? x.existingId : null,
      clovaConsent: x.clovaConsent === true,
      vertexVersion: validId(x.vertexVersion) ? x.vertexVersion : null,
      geminiConsent: x.geminiConsent === true, gapSlots: x.gapSlots === true,
      audioReviewMode: x.audioReviewMode ?? (x.geminiConsent ? (x.vertexVersion ? "vertex_audio" : "recorded_response") : null),
      mode: ["mock", "local"].includes(x.mode) ? x.mode : null, llm: ["none", "ollama", "vertex_gemini"].includes(x.llm) ? x.llm : null, error: typeof x.error === "string" ? x.error : "", file: null,
    }));
    if (!items.length) {
      const old = JSON.parse(sessionStorage.getItem(legacy));
      if (old && validId(old.key) && ["reject", "create"].includes(old.policy) && typeof old.name === "string" && Number.isSafeInteger(old.size)) items.push({ id: crypto.randomUUID(), key: old.key, name: old.name, size: old.size, policy: old.policy, status: "needs_file", attempted: true, file: null, error: "이전 제출의 접수 여부를 같은 요청으로 확인해 주세요." });
    }
  } catch { /* In-memory requests still retain their keys. */ }
  function persist() {
    try {
      sessionStorage.setItem(storage, JSON.stringify(items.map(({ file, consentReason, ...record }) => record)));
      sessionStorage.removeItem(legacy);
    } catch { message("upload-error", "제출 기록을 브라우저에 저장하지 못했습니다. 확인할 때까지 이 페이지를 유지해 주세요."); }
  }
  function highlightRow(row) {
    if (!row) return;
    row.scrollIntoView({ behavior: "smooth", block: "center" });
    row.classList.remove("is-attention");
    void row.offsetWidth;
    row.classList.add("is-attention");
    setTimeout(() => row.classList.remove("is-attention"), 1800);
  }
  function syncSettingsLinks() {
    const keepFiles = items.some(x => x.file);
    const links = [$("open-mode-settings"), document.querySelector('aside.sidebar a[href="/settings"]')].filter(Boolean);
    for (const link of links) {
      if (keepFiles) { link.target = "_blank"; link.rel = "noopener"; }
      else { link.removeAttribute("target"); link.removeAttribute("rel"); }
    }
    const hint = $("settings-newtab-hint");
    if (hint) hint.hidden = !keepFiles;
  }
  const candidates = () => items.filter(x => ["ready", "blocked"].includes(x.status) && x.file);
  function controls() {
    const next = candidates()[0], single = items.length === 1;
    const requiresConsent = clovaRequired && next && !next.attempted;
    const pendingCandidates = candidates().filter(item => !item.attempted);
    const missingGemini = liveProfile ? pendingCandidates.filter(item => !item.geminiConsent) : [];
    const needsGeminiConsent = missingGemini.length > 0;
    const needsReselect = items.filter(x => x.status === "needs_file" || x.status === "uncertain");
    $("submit-upload").disabled = active || loading || !limits || !next || (queue?.accepting_jobs === false && !next.attempted) || (requiresConsent && !$("confirm-clova-audio").checked) || needsGeminiConsent;
    $("clova-upload-confirmation").hidden = !clovaRequired;
    $("confirm-clova-audio").disabled = active || loading;
    $("submit-upload").textContent = single && next?.attempted ? "같은 요청 확인·재전송" : single && next?.policy === "create" ? "처음부터 전사 시작 →" : "목록 순서로 제출 →";
    for (const id of ["choose-file", "audio-file", "remove-file"]) $(id).disabled = active;
    $("pause-uploads").disabled = !active || stop;
    $("retry-upload-config").disabled = loading;
    $("pending-upload").hidden = !needsReselect.length;
    syncSettingsLinks();
    const blocker = $("upload-blocker");
    blockerAction = null;
    if (blocker) {
      let label = "";
      if (!active && !loading && limits) {
        if (needsGeminiConsent) {
          label = pendingCandidates.length > 1
            ? `${pendingCandidates.length}개 중 ${missingGemini.length}개 파일의 전송 동의가 필요합니다`
            : "전송 동의가 필요합니다";
          const targetItem = missingGemini[0];
          blockerAction = () => {
            const row = $("upload-items").querySelector(`[data-item-id="${targetItem.id}"]`);
            highlightRow(row);
            row?.querySelector('input[data-consent="gemini"]')?.focus({ preventScroll: true });
          };
        } else if (requiresConsent && !$("confirm-clova-audio").checked) {
          label = "CLOVA Speech 음성 전송 동의가 필요합니다";
          blockerAction = () => {
            const box = $("confirm-clova-audio");
            box.scrollIntoView({ behavior: "smooth", block: "center" });
            box.focus({ preventScroll: true });
          };
        } else if (!next && needsReselect.length) {
          label = items.length > 1
            ? `${items.length}개 중 ${needsReselect.length}개 파일을 다시 선택해야 합니다`
            : "파일을 다시 선택해야 합니다";
          const targetItem = needsReselect[0];
          blockerAction = () => {
            const row = $("upload-items").querySelector(`[data-item-id="${targetItem.id}"]`);
            highlightRow(row);
            row?.querySelector('[data-action="reselect"]')?.focus({ preventScroll: true });
          };
        }
      }
      blocker.textContent = label;
      blocker.hidden = !label;
    }
  }
  function button(row, label, action, item) {
    const node = document.createElement("button"); node.type = "button"; node.className = "button quiet small";
    node.dataset.action = action; node.textContent = label; node.disabled = active;
    node.addEventListener("click", () => {
      if (active) return;
      const index = items.indexOf(item);
      if (action === "remove" || action === "rerun") $("confirm-clova-audio").checked = false;
      if (action === "remove") items = items.filter(x => x !== item);
      if (action === "reselect") { targetId = item.id; $("audio-file").multiple = false; $("audio-file").value = ""; $("audio-file").click(); return; }
      if (action === "retry") { item.status = item.file ? "ready" : "needs_file"; item.error = ""; }
      if (action === "rerun") { item.key = crypto.randomUUID(); item.policy = "create"; item.attempted = false; item.clovaConsent = false; item.geminiConsent = false; item.consentReason = null; item.gapSlots = false; item.vertexVersion = null; item.existingId = null; item.error = ""; item.status = item.file ? "ready" : "needs_file"; }
      persist(); render();
      if (action === "remove") {
        const remaining = $("upload-items").children;
        const adjacent = remaining[index] || remaining[index - 1];
        (adjacent?.querySelector('[data-action="remove"]') || $("choose-file")).focus();
      }
    });
    row.append(node);
  }
  function reviewOptions(item, row) {
    if (!geminiReview || item.attempted || !["ready", "blocked", "needs_file"].includes(item.status)) return;
    function checkbox(labelText, field) {
      const label = document.createElement("label"), box = document.createElement("input");
      label.className = "connection-check";
      box.type = "checkbox"; box.checked = item[field] === true;
      box.disabled = active || !item.file;
      box.addEventListener("change", () => { item[field] = box.checked; persist(); controls(); });
      label.append(box, labelText); row.append(label);
      return box;
    }
    const gaps = checkbox("놓친 말소리 구간도 추가 검수 (원거리·작은 소리 녹음 추천)", "gapSlots");
    const hint = document.createElement("p");
    hint.id = "gap-help-" + item.id; hint.className = "muted small upload-option-hint";
    hint.textContent = "마이크가 멀거나 목소리가 작아 말이 빠지기 쉬운 강의·회의에 추천합니다. 일반 녹음은 꺼 두셔도 되며, 켜면 초안에 빠진 4초 이상 구간도 다시 듣습니다.";
    if (liveProfile) hint.textContent += " 외부 전송량과 비용이 늘 수 있습니다.";
    gaps.setAttribute("aria-describedby", hint.id); row.append(hint);
    if (!liveProfile) return;
    const reasonNote = document.createElement("p");
    reasonNote.className = "consent-reason small";
    reasonNote.setAttribute("role", "status");
    const reasonMessages = {
      gap_changed: "추가 검수 옵션을 변경해 전송 범위를 다시 확인해 주세요.",
      settings_changed: "모드 설정이 변경되어 전송 동의를 다시 확인해 주세요.",
    };
    function syncReason() {
      const text = !item.geminiConsent && item.consentReason ? reasonMessages[item.consentReason] || "" : "";
      reasonNote.textContent = text;
      reasonNote.hidden = !text;
    }
    row.append(reasonNote);
    function consentLabel() {
      const scope = audioScope(item.gapSlots);
      return `${scope}(구간 안의 쉼과 앞뒤 최대 2초 포함), Whisper 초안, 앞뒤 문맥을 Vertex ${liveProfile.model} (${liveProfile.location})로 전송합니다. 재시도·재개 포함 최대 ${liveProfile.max_external_requests}회${liveProfile.max_hedge_calls ? ` (느린 요청 중복 전송 최대 ${liveProfile.max_hedge_calls}회 포함)` : ""} 과금 가능성에 동의합니다.`;
    }
    const caption = document.createTextNode(consentLabel());
    const consent = checkbox(caption, "geminiConsent");
    consent.dataset.consent = "gemini";
    syncReason();
    consent.addEventListener("change", () => {
      item.vertexVersion = consent.checked ? liveProfile?.connection_revision ?? null : null;
      if (consent.checked) item.consentReason = null;
      syncReason();
      persist();
      controls();
    });
    gaps.addEventListener("change", () => {
      const hadConsent = item.geminiConsent === true;
      item.vertexVersion = null;
      caption.textContent = consentLabel();
      consent.checked = item.geminiConsent = false;
      if (hadConsent) item.consentReason = "gap_changed";
      syncReason();
      persist();
      controls();
    });
  }
  function render() {
    const labels = { ready: "제출 준비", needs_file: "파일 다시 선택 필요", validating: "업로드 설정 확인 대기", invalid: "선택 오류", sending: "파일 전송·접수 중", accepted: "접수 완료", inspection_failed: "접수됨 · 음성 검사 실패", duplicate: "기존 작업 있음", failed: "접수 실패", uncertain: "접수 여부 확인 필요", blocked: "접수 한도 대기" };
    const fragment = document.createDocumentFragment();
    items.forEach((item, index) => {
      const row = document.createElement("li"); row.className = "upload-item"; row.dataset.itemId = item.id; row.dataset.status = item.status;
      const heading = document.createElement("div"); heading.className = "upload-item-heading";
      const name = document.createElement("strong"); name.className = "upload-item-name"; name.textContent = `${index + 1}. ${item.name}`;
      const badgeStyle = ["inspection_failed", "failed", "invalid"].includes(item.status) ? "failure"
        : ["needs_file", "uncertain", "blocked"].includes(item.status) ? "partial"
        : item.status === "accepted" ? "success"
        : item.status === "sending" ? "working" : "";
      const state = document.createElement("span"); state.className = badgeStyle ? `badge ${badgeStyle}` : "badge"; state.textContent = labels[item.status]; heading.append(name, state); row.append(heading);
      const meta = document.createElement("p"); meta.className = "muted small";
      const reviewLabel = item.audioReviewMode === "vertex_audio" ? "Vertex Gemini 음성 검수"
        : item.audioReviewMode === "recorded_response" ? "Gemini 음성 검수 · 모의" : `LLM ${item.llm ? llmLabel(item.llm) : "확인 필요"}`;
      meta.textContent = `${bytes(item.size)} · ${item.mode ? `${item.mode.toUpperCase()} · ${reviewLabel}` : "실행 모드는 접수 시 확정"}${item.policy === "create" ? " · 처음부터 새 전사" : ""}`; row.append(meta);
      if (item.error) { const error = document.createElement("p"); error.className = "small"; error.textContent = item.error; row.append(error); }
      reviewOptions(item, row);
      if (item.status === "sending") {
        const progress = document.createElement("progress"); progress.max = 100; progress.setAttribute("aria-label", `${item.name} 전송 진행률`);
        row.append(progress);
      }
      const actions = document.createElement("div"); actions.className = "upload-item-actions";
      const linkId = item.jobId || item.existingId;
      if (validId(linkId)) { const link = document.createElement("a"); link.href = `/jobs/${linkId}`; link.textContent = item.jobId ? "접수 작업 보기" : "기존 작업 보기"; actions.append(link); }
      if (["needs_file", "failed", "uncertain"].includes(item.status)) button(actions, "같은 파일 다시 선택", "reselect", item);
      if (["failed", "uncertain"].includes(item.status) && item.file) button(actions, "같은 요청 재시도 준비", "retry", item);
      if (item.status === "duplicate") {
        const note = document.createElement("p"); note.className = "small";
        note.textContent = geminiReview && !liveProfile
          ? "새 전사는 이전 결과를 보존하고 저장된 검수 응답을 사용합니다."
          : "새 전사는 이전 결과를 보존합니다. 외부 LLM이나 CLOVA Speech를 다시 호출하면 추가 비용이 발생할 수 있습니다.";
        row.append(note);
        button(actions, "처음부터 다시 전사 선택", "rerun", item);
      }
      button(actions, "목록에서 제거", "remove", item); row.append(actions); fragment.append(row);
    });
    $("upload-items").replaceChildren(fragment);
    $("upload-clear").hidden = items.length === 0;
    const batchSize = items.length > 1 ? ` · 합계 ${bytes(items.reduce((sum, item) => sum + item.size, 0))}` : "";
    message("upload-batch-summary", items.length
      ? `목록 ${items.length}개${batchSize} · 접수 완료 ${items.filter(x => x.status === "accepted").length}개 · 개별 확인 ${items.filter(x => ["invalid", "inspection_failed", "duplicate", "failed", "uncertain", "needs_file"].includes(x.status)).length}개`
      : "");
    controls();
  }
  function validate(file) {
    if (!limits.supported_extensions.includes("." + file.name.split(".").pop().toLowerCase())) return "지원하지 않는 파일 형식입니다.";
    if (!file.size) return "빈 파일은 제출할 수 없습니다.";
    if (file.size > limits.max_file_bytes) return `파일 크기는 ${bytes(limits.max_file_bytes)} 이하여야 합니다.`;
    return "";
  }
  function validateItem(item) {
    item.error = limits ? validate(item.file) : "";
    item.status = !limits ? "validating" : item.error ? "invalid" : "ready";
  }
  function choose(files) {
    if (active || !files.length) return;
    const target = items.find(item => item.id === targetId);
    targetId = null;
    if (target && (files.length !== 1 || target.name !== files[0].name || target.size !== files[0].size)) {
      message("upload-error", "기존 파일과 이름 또는 크기가 다릅니다. 다른 파일은 ‘파일 선택’으로 새로 추가해 주세요.");
      return;
    }
    message("upload-error");
    $("confirm-clova-audio").checked = false;
    for (const file of Array.from(files)) {
      let item = target || items.find(x => !x.file && ["needs_file", "failed"].includes(x.status) && x.name === file.name && x.size === file.size);
      if (!item) {
        item = { id: crypto.randomUUID(), key: crypto.randomUUID(), name: file.name, size: file.size, policy: "reject", attempted: false };
        items.push(item);
      }
      if (!item.attempted) { item.geminiConsent = false; item.consentReason = null; item.vertexVersion = null; }
      item.file = file;
      validateItem(item);
    }
    persist(); render();
  }
  async function loadLimits() {
    if (loading) return;
    loading = true; lastLimitsFetch = Date.now(); controls();
    try {
      const settings = await json("/v1/admin/settings"); limits = settings.limits;
      const profile = settings.audio_review_provider === "vertex_gemini_live" ? settings.live_audio_profile : null;
      if (settings.audio_review_provider === "vertex_gemini_live" && !profile?.connection_revision) throw new Error("Vertex 음성 전송 설정을 확인할 수 없습니다. 다시 조회해 주세요.");
      const reviewEnabled = settings.audio_review_provider === "vertex_gemini" || !!profile;
      const nextSnapshot = JSON.stringify({
        mode: settings.pipeline_mode, local: settings.local_stt_provider, llm: settings.llm_provider,
        cloud: settings.cloud_stt_provider, budget: settings.budget_ratio,
        review: settings.audio_review_provider, rev: profile?.connection_revision ?? null,
      });
      const modeChanged = geminiReview !== reviewEnabled || liveProfile?.connection_revision !== profile?.connection_revision;
      const settingsChanged = settingsSnapshot !== null && settingsSnapshot !== nextSnapshot;
      settingsSnapshot = nextSnapshot;
      liveProfile = profile;
      geminiReview = reviewEnabled;
      let consentResetCount = 0;
      for (const item of items) {
        if (item.attempted) continue;
        if (!profile || item.vertexVersion !== profile.connection_revision) {
          if (item.geminiConsent) {
            consentResetCount += 1;
            if (profile && settingsChanged) item.consentReason = "settings_changed";
          }
          item.geminiConsent = false;
          item.vertexVersion = null;
        }
        if (!reviewEnabled) { item.gapSlots = false; item.consentReason = null; }
      }
      clovaRequired = settings.cloud_stt_provider === "clova" && settings.budget_ratio > 0;
      if (!clovaRequired) $("confirm-clova-audio").checked = false;
      $("upload-limits").textContent = `${limits.supported_extensions.map(x => x.slice(1).toUpperCase()).join(" · ")} / 파일당 최대 ${bytes(limits.max_file_bytes)} · 최대 ${durationLimit(limits.max_duration_ms)}`;
      const clova = settings.cloud_stt_provider === "clova"
        ? `CLOVA Speech 예산 ${scaleBudget(settings.budget_ratio, 2)}%${clovaRequired ? "" : " · 재전사 미실행"}`
        : "CLOVA Speech 사용 안 함";
      $("upload-llm").textContent = `신규 작업 · ${localSttLabel(settings.local_stt_provider)} · LLM: ${llmLabel(settings.llm_provider)} · ${clova}`;
      $("audio-file").accept = limits.supported_extensions.join(","); $("retry-upload-config").hidden = true;
      message("upload-config-error");
      if (liveProfile) $("upload-llm").textContent = `Whisper v2 + Vertex ${liveProfile.model} · 음성 검수 · 작업당 최대 ${liveProfile.max_external_requests}회`;
      else if (reviewEnabled) $("upload-llm").textContent = "Whisper v2 + Gemini 음성 검수 · 모의 실행 · 외부 요청 0회";
      const transferBadge = $("upload-transfer-badge");
      if (transferBadge) {
        let text = "외부 전송 없음 · 로컬 전용", cls = "badge success";
        if (liveProfile) { text = "외부 전송 · 파일별 동의 필요"; cls = "badge working"; }
        else if (reviewEnabled) { text = "외부 전송 없음 · 모의 검수"; cls = "badge"; }
        else if (settings.pipeline_mode === "mock") { text = "외부 전송 없음 · 모의 전사"; cls = "badge"; }
        else if (settings.llm_provider === "vertex_gemini" || clovaRequired) { text = "외부 전송 포함"; cls = "badge working"; }
        transferBadge.textContent = text;
        transferBadge.className = cls;
      }
      if (settingsChanged && items.some(x => x.file)) {
        const needsReconfirm = consentResetCount > 0 || (liveProfile && candidates().some(x => !x.attempted && !x.geminiConsent)) || (clovaRequired && !$("confirm-clova-audio").checked);
        message("upload-settings-notice", needsReconfirm
          ? "변경된 모드 설정을 반영했습니다. 전송 동의가 필요한 파일은 다시 확인해 주세요."
          : "변경된 모드 설정을 반영했습니다.");
      }
      if (modeChanged || settingsChanged || items.some(item => item.status === "validating")) {
        for (const item of items) if (item.status === "validating") validateItem(item);
        persist(); render();
      }
    } catch (error) { limits = null; message("upload-config-error", error.message); $("retry-upload-config").hidden = false; }
    finally { loading = false; lastLimitsFetch = Date.now(); controls(); }
  }
  function send(item, progress) {
    return new Promise(resolve => {
      const xhr = new XMLHttpRequest(), form = new FormData();
      form.append("file", item.file); form.append("duplicate_policy", item.policy);
      if (item.clovaConsent) form.append("confirm_clova_audio", "true");
      if (item.geminiConsent) form.append("confirm_gemini_audio", "true");
      if (item.vertexVersion) form.append("confirm_vertex_version", item.vertexVersion);
      if (item.gapSlots) form.append("enable_gap_slots", "true");
      xhr.open("POST", "/v1/jobs"); xhr.setRequestHeader("Idempotency-Key", item.key);
      xhr.upload.addEventListener("progress", event => {
        if (event.lengthComputable && event.total > 0) progress.value = Math.round(event.loaded / event.total * 100);
        else progress.removeAttribute("value");
      });
      xhr.upload.addEventListener("load", () => progress.removeAttribute("value"));
      xhr.addEventListener("load", () => { let body; try { body = JSON.parse(xhr.responseText); } catch { /* An unreadable receipt remains uncertain. */ } resolve({ status: xhr.status, body }); });
      for (const event of ["error", "abort", "timeout"]) xhr.addEventListener(event, () => resolve({ status: 0 }));
      xhr.send(form);
    });
  }
  async function run() {
    if (active || loading || !limits || !candidates().length) return;
    active = true; stop = false; const single = items.length === 1;
    message("upload-error"); message("upload-pause-note"); message("upload-settings-notice");
    try {
      while (!stop) {
        const item = candidates()[0]; if (!item) break;
        if (!item.attempted) {
          if (liveProfile && !item.geminiConsent) break;
          if (clovaRequired && !$("confirm-clova-audio").checked) break;
          item.clovaConsent = clovaRequired && $("confirm-clova-audio").checked;
        }
        if (queue?.accepting_jobs === false && !item.attempted) { item.status = "blocked"; message("upload-pause-note", "접수 한도 때문에 제출을 멈췄습니다. 목록을 유지하며 한도 해제 후 계속 제출할 수 있습니다."); break; }
        item.status = "sending"; item.attempted = true; item.error = ""; persist(); render();
        const progress = $("upload-items").querySelector('[data-status="sending"] progress');
        const { status, body } = await send(item, progress);
        if ([201, 202].includes(status) && validId(body?.job_id)) {
          item.status = status === 201 ? "inspection_failed" : "accepted"; item.jobId = body.job_id; item.mode = body.pipeline_mode; item.error = body.error?.message || "";
          try {
            const job = await json(`/v1/jobs/${item.jobId}`);
            item.llm = job.llm_provider; item.audioReviewMode = job.audio_review_mode ?? null;
          } catch { /* The status link remains usable. */ }
          persist(); onChange();
          if (single && !stop) { items = []; persist(); window.location.assign(`/jobs/${item.jobId}`); return; }
        } else if (body?.error?.code === "DUPLICATE_FILE" && validId(body.existing_job_id)) {
          item.status = "duplicate"; item.existingId = body.existing_job_id; item.error = "같은 파일과 실행 설정의 작업이 있습니다.";
        } else if (body?.error?.code === "EXTERNAL_CONFIRMATION_REQUIRED") {
          item.status = "ready"; item.attempted = false; item.key = crypto.randomUUID(); item.error = body.error.message;
          item.geminiConsent = false; item.gapSlots = false; item.vertexVersion = null;
          $("confirm-clova-audio").checked = false; stop = true;
          await loadLimits();
        } else if (["QUEUE_FULL", "REQUEST_LIMIT_EXCEEDED", "STORAGE_CAPACITY_EXCEEDED"].includes(body?.error?.code)) {
          item.status = "blocked"; item.attempted = false; item.error = body.error.message; stop = true;
          message("upload-pause-note", "서버 접수 한도 때문에 제출을 멈췄습니다. 현재 파일과 남은 목록을 유지합니다.");
        } else if (!status || status >= 500 || !body?.error || body.error.code === "REQUEST_IN_PROGRESS") {
          item.status = "uncertain"; item.error = body?.error?.message || "접수 여부를 확인할 수 없습니다. 같은 파일·요청 키로 다시 확인해 주세요."; stop = true;
          message("upload-pause-note", "접수 여부를 먼저 확인하도록 제출을 멈췄습니다. 해당 파일은 같은 요청으로 재시도할 수 있고 남은 파일도 유지합니다.");
        } else { item.status = "failed"; item.error = body.error.message; }
        persist(); onChange(); render();
      }
    } finally { active = false; persist(); render(); }
  }
  $("upload-form").addEventListener("submit", event => { event.preventDefault(); run(); });
  $("confirm-clova-audio").addEventListener("change", controls);
  $("choose-file").addEventListener("click", () => { targetId = null; $("audio-file").multiple = true; $("audio-file").value = ""; $("audio-file").click(); });
  $("audio-file").addEventListener("change", event => choose(event.target.files));
  $("remove-file").addEventListener("click", () => {
    if (active) return;
    items = [];
    $("confirm-clova-audio").checked = false;
    message("upload-settings-notice");
    persist(); render();
    $("choose-file").focus();
  });
  $("upload-blocker")?.addEventListener("click", () => { if (blockerAction) blockerAction(); });
  $("pause-uploads").addEventListener("click", () => { stop = true; message("upload-pause-note", "현재 접수를 마친 뒤 다음 파일부터 멈춥니다. 이미 접수된 작업은 계속 처리됩니다."); controls(); });
  $("retry-upload-config").addEventListener("click", loadLimits);
  for (const type of ["dragover", "dragenter", "dragleave", "drop"]) $("dropzone").addEventListener(type, event => {
    event.preventDefault(); $("dropzone").classList.toggle("is-dragging", !active && ["dragover", "dragenter"].includes(type));
    if (type === "drop" && !active) { targetId = null; choose(event.dataTransfer.files); }
  });
  window.addEventListener("pageshow", () => { if (!active) loadLimits(); });
  document.addEventListener("visibilitychange", () => { if (!document.hidden && !active) loadLimits(); });
  window.addEventListener("focus", () => { if (!active && !loading && Date.now() - lastLimitsFetch > 400) loadLimits(); });
  persist(); render(); loadLimits();
  return { setQueue(state) { queue = state; controls(); } };
}
