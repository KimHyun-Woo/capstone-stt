export function audioScope(gaps) {
  return gaps ? "전사된 발화와 4초 이상 누락된 구간의 음성" : "전사된 발화의 음성";
}

export function audioProgress(progress) {
  return progress?.kind === "audio_review" && progress.total
    ? `Gemini 음성 검수 ${progress.completed}/${progress.total}` : "";
}

export function reviewState(slot) {
  if (slot.fallback_reason) return "failed";
  return slot.text === slot.local_text ? "verified" : "changed";
}

export function fallbackLabel(reason) {
  const labels = {
    empty_speech: "응답에서 발화 누락", request_limit: "요청 한도 소진",
    credential_unavailable: "Vertex 인증 또는 접근 권한 오류", vertex_configuration: "Vertex 설정 오류",
    prompt_blocked: "제공사가 응답 차단", parse_error: "유효한 검수 응답을 받지 못함",
    output_repetition_loop: "반복 문구 과다", chunk_severe_truncation: "응답의 발화 누락",
    chunk_runaway_expansion: "응답 길이 과다", multi_seg_drop: "여러 구간의 발화 누락",
    large_seg_wipeout: "긴 발화 누락", finish: "응답이 끝까지 생성되지 않음",
  };
  const label = labels[reason.split(":")[0]] || "응답 검증 실패";
  return `${label} (${reason})`;
}

export function reviewLabel(slot) {
  const gap = slot.original_id === null;
  if (slot.fallback_reason) return gap ? "누락 구간 추가 검수 실패 · 초안 없음" : "원문 복구";
  if (gap) return slot.text ? "누락 구간에서 추가된 전사" : "누락 구간 검수 · 추가 발화 없음";
  return slot.text === slot.local_text ? "검수 후 동일" : "Gemini 교정";
}
