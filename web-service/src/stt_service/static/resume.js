import { $, duration, json, message, timecode } from "./common.js";

import { audioScope } from "./audio-review.js";

export function initResume(id) {
  const path = `/v1/jobs/${id}`, storage = `capstone.stt.resume.v1.${id}`;
  const validId = value => /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value || "");
  const names = { normalized_audio: "정규화 음성", local_baseline: "로컬 기준선", llm_batch: "성공한 LLM 배치", final_candidate: "검증된 최종 후보", local_transcription: "로컬 전사", audio_review: "Gemini 음성 검수", llm_risk: "LLM 위험도 판별", result_save: "결과 검증·저장" };
  Object.assign(names, {audio_plan: "음성 검수 계획", audio_split: "검수 반분할 기록", audio_piece: "검수 완료 구간", clova_selection: "CLOVA 구간 선택", clova_plan: "CLOVA 구간 계획", clova_mapping: "저장한 CLOVA 응답을 원본 구간에 배정", clova_attempt: "CLOVA 전송 기록", clova_result: "저장된 CLOVA 결과", clova_retranscription: "CLOVA 구간 재전사"});
  let plan = null, pending = null, busy = false;
  try {
    const saved = JSON.parse(sessionStorage.getItem(storage));
    if (saved && validId(saved.key) && /^[0-9a-f]{64}$/.test(saved.body?.expected_plan_revision) && typeof saved.body?.confirm_external_requests === "boolean") pending = saved;
  } catch { /* Retry stays in memory if storage is unavailable. */ }
  function persist(value) {
    pending = value;
    try { if (value) sessionStorage.setItem(storage, JSON.stringify(value)); else sessionStorage.removeItem(storage); }
    catch { message("resume-error", "재개 요청 기록을 브라우저에 저장하지 못했습니다. 확인할 때까지 이 페이지를 유지해 주세요."); }
  }
  function controls() {
    $("check-resume").disabled = busy || !!pending;
    $("submit-resume").hidden = !pending && !plan?.available;
    $("submit-resume").disabled = busy || (!pending && plan?.external_requests_required && !$("confirm-resume-external").checked);
    $("submit-resume").textContent = pending ? "이전 재개 요청 확인·재전송" : "새 작업으로 재개";
    $("confirm-resume-external").disabled = busy || !!pending;
    $("resume-pending-note").hidden = !pending;
    $("reset-resume").hidden = !pending;
    $("reset-resume").disabled = busy;
  }
  function existing(id) { $("resume-existing").hidden = !validId(id); if (validId(id)) $("resume-existing").href = `/jobs/${id}`; }
  function units(target, values, ranges = []) {
    const rangeByUnit = new Map(ranges.map(p => [p.unit_id, p]));
    const fragment = document.createDocumentFragment();
    for (const value of values) {
      const item = document.createElement("li");
      const unitNames = { after_transcription: "전사 완료 후 배치 확정", after_selection: "판별·선택 후 전송 구간 확정" };
      item.textContent = `${names[value.stage] || value.stage} · ${unitNames[value.unit_id] || value.unit_id}`;
      const range = rangeByUnit.get(value.unit_id);
      if (range) {
        const showHours = range.end_ms >= 3600000;
        item.append(` · ${timecode(range.start_ms, showHours)}–${timecode(range.end_ms, showHours)}`);
      }
      fragment.append(item);
    }
    if (!values.length) { const item = document.createElement("li"); item.textContent = "없음"; fragment.append(item); }
    $(target).replaceChildren(fragment);
  }
  async function load() {
    if (busy || pending) return;
    busy = true; plan = null; controls(); message("resume-error"); existing(null);
    $("resume-plan").hidden = true;
    $("resume-reason").textContent = "원본과 저장한 성공 단위를 검증하고 있습니다…";
    try {
      plan = await json(`${path}/resume-plan`);
      $("resume-plan").hidden = !plan.available;
      $("resume-reason").textContent = plan.available ? "확인한 계획으로 새 작업을 접수합니다. 서버 설정을 바꿔도 원본 작업의 실행 설정을 유지합니다." : plan.reason;
      existing(plan.existing_job_id);
      if (plan.available) {
        $("resume-start-stage").textContent = `시작 단계: ${names[plan.from_stage] || plan.from_stage}`;
        if (plan.enable_gap_slots != null) {
          $("resume-start-stage").textContent += ` · 접수 당시 누락 구간 추가 검수 ${plan.enable_gap_slots ? "켬" : "끔"} (${audioScope(plan.enable_gap_slots)})`;
        }
        units("resume-reuse", plan.reused_units); units("resume-execute", plan.execute_units, plan.pending_audio || []);
        $("resume-consent").hidden = !plan.external_requests_required;
        $("confirm-resume-external").checked = false;
        $("resume-consent-text").textContent = plan.external_audio_ms != null
          ? "표시한 외부 전송 범위와 요청 비용이 발생할 수 있음을 확인했습니다."
          : "추가 텍스트 전송과 요청 비용이 발생할 수 있음을 확인했습니다.";
        $("resume-external").textContent = plan.external_requests_required
          ? plan.external_audio_ms != null
            ? plan.clova_after_requests
              ? `${plan.external_scope} · CLOVA 최대 ${plan.clova_after_requests}회(음성 최대 ${duration(plan.external_audio_ms)})${plan.max_external_requests ? ` · Vertex 전사 텍스트·문맥 최대 ${plan.max_external_requests}회` : ""} · 추가 금액 미확인`
              : `${plan.external_scope} · 최대 ${plan.max_external_requests}회 · 대상 ${plan.external_segment_ids.length}구간(${duration(plan.external_audio_ms)}) · 이전 요청 ${plan.external_history_count}회 · 추가 금액 미확인`
            : `${plan.external_scope}. 음성은 보내지 않습니다. 추가 Vertex 시도 최대 ${plan.max_external_requests}회 · 계보의 이전 시도 ${plan.external_history_count}회 · ${plan.external_text_chars == null ? "전송 문자 수는 재전사 후 확정" : `전송 텍스트 ${plan.external_text_chars}문자(문맥·중복 포함), 대상 ${plan.external_segment_ids.length}구간`} · 추가 금액 미확인. 이전 응답이 불명확하면 중복 과금될 수 있습니다.`
          : "추가 외부 요청이 없습니다. 실행하지 않는 단계의 비용·시간을 새로 합산하지 않습니다.";
        if (plan.unknown_audio_attempts != null) {
          const scope = plan.external_requests_required ? `${plan.external_scope} · ${plan.pending_audio.length}개 범위(${duration(plan.external_audio_ms)})` : "추가 외부 전송 없음";
          $("resume-external").textContent = `${scope} · 추가 최대 ${plan.max_external_requests}회 · 이전 ${plan.external_history_count}회 중 응답 미확인 ${plan.unknown_audio_attempts}회`;
        }
      }
    } catch (error) { message("resume-error", error.message); $("resume-reason").textContent = "계획을 확인하지 못했습니다. 다시 확인할 수 있습니다."; }
    finally { busy = false; controls(); }
  }
  $("check-resume").addEventListener("click", load);
  $("confirm-resume-external").addEventListener("change", controls);
  $("reset-resume").addEventListener("click", () => { if (busy) return; persist(null); plan = null; controls(); load(); });
  $("submit-resume").addEventListener("click", async () => {
    if (busy || (!pending && (!plan?.available || (plan.external_requests_required && !$("confirm-resume-external").checked)))) return;
    if (!pending) persist({ key: crypto.randomUUID(), body: { expected_plan_revision: plan.plan_revision, confirm_external_requests: $("confirm-resume-external").checked } });
    busy = true; controls(); message("resume-error");
    try {
      const accepted = await json(`${path}/resume`, { method: "POST", headers: { "Content-Type": "application/json", "Idempotency-Key": pending.key }, body: JSON.stringify(pending.body) });
      if (!validId(accepted.job_id)) throw new Error("재개 접수 결과를 확인할 수 없습니다. 같은 요청으로 다시 확인해 주세요.");
      persist(null); window.location.assign(`/jobs/${accepted.job_id}`);
    } catch (error) {
      message("resume-error", error.message); existing(error.existingJobId);
      if (["RESUME_PLAN_CHANGED", "RESUME_NOT_AVAILABLE", "RESUME_IN_PROGRESS", "EXTERNAL_CONFIRMATION_REQUIRED"].includes(error.code)) {
        persist(null); plan = null; $("resume-plan").hidden = true;
        $("resume-reason").textContent = "계획 또는 처리 상태가 바뀌었습니다. 다시 확인한 뒤 접수해 주세요.";
      }
    } finally { busy = false; controls(); }
  });
  controls();
  return {
    update(job, suppress = false) {
      const failed = job.status === "completed" && ["failure", "partial_success"].includes(job.outcome);
      $("job-resume").hidden = suppress || !(pending || failed);
    },
  };
}
