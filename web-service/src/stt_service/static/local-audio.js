import { $, timecode } from "./common.js";

export function initLocalAudio(jobNow) {
  const input = $("review-audio-file"), connect = $("connect-audio"), repeat = $("repeat-segment");
  const list = $("segments-list"), status = $("audio-play-status"), warning = $("audio-file-warning");
  let media, url, active, timer, playId = 0;

  function updateButtons() {
    for (const btn of list.querySelectorAll(".segment-time")) {
      btn.disabled = !media || media.readyState < 1 || Number(btn.dataset.startMs) / 1000 >= media.duration;
      btn.title = !media ? "원본 파일을 연결한 뒤 재생할 수 있습니다." :
        btn.disabled ? "선택한 파일에서 재생할 수 없는 구간입니다." : "구간 재생 또는 일시정지";
    }
  }
  function indicate(playing) {
    if (!active) return;
    active.classList.toggle("playing", playing);
    active.setAttribute("aria-pressed", String(playing));
    active.closest(".segment").classList.toggle("segment-playing", playing);
  }
  function stopSegment() {
    ++playId;
    clearTimeout(timer);
    media?.pause();
    indicate(false);
    active = null;
    status.textContent = "";
  }
  function disconnect() {
    stopSegment();
    if (media) {
      media.removeAttribute("src");
      media.load();
      media.remove();
      media = null;
    }
    if (url) URL.revokeObjectURL(url);
    url = null;
    input.value = "";
    repeat.checked = false;
    $("audio-controls").hidden = true;
    connect.textContent = "원본 파일 연결";
    $("audio-filename").textContent = "";
    warning.textContent = "";
    updateButtons();
  }
  function endTime() {
    return Math.min(Number(active.dataset.endMs) / 1000, media.duration);
  }
  function startTime() { return Number(active.dataset.startMs) / 1000; }

  async function play() {
    const id = ++playId;
    try {
      await media.play();
      if (id !== playId || !active) return;
      indicate(true);
      status.textContent = active.textContent + " 재생 중";
      scheduleEnd();
    } catch {
      if (id !== playId) return;
      stopSegment();
      status.textContent = "구간을 재생할 수 없습니다. 파일 형식을 확인해 주세요.";
    }
  }
  function finish() {
    clearTimeout(timer);
    if (repeat.checked && $("job-review").open) {
      media.currentTime = startTime();
      if (media.paused) play(); else scheduleEnd();
    } else {
      const end = endTime(), label = active.textContent;
      stopSegment();
      media.currentTime = end;
      status.textContent = label + " 재생 완료";
    }
  }
  function scheduleEnd() {
    clearTimeout(timer);
    if (!active || media.paused || media.seeking) return;
    const remaining = endTime() - media.currentTime;
    if (remaining <= 0) finish();
    else timer = setTimeout(scheduleEnd, Math.max(12, remaining * 1000));
  }
  connect.onclick = () => input.click();
  input.onchange = () => {
    const file = input.files[0];
    if (!file) return;
    disconnect();
    const audio = document.createElement("audio");
    media = audio;
    audio.preload = "metadata";
    $("audio-controls").append(audio);
    $("audio-filename").textContent = file.name;
    connect.textContent = "파일 다시 선택";
    status.textContent = "파일 확인 중…";
    audio.onloadedmetadata = () => {
      if (media !== audio) return;
      if (!Number.isFinite(audio.duration) || audio.duration <= 0) { audio.onerror(); return; }
      const job = jobNow(), notes = [];
      if (file.name !== job.original_filename) notes.push("작업 기록과 파일명이 다릅니다.");
      if (job.duration_ms != null && Math.abs(audio.duration * 1000 - job.duration_ms) > 500) {
        notes.push("음성 길이가 다릅니다. 선택 파일 " + timecode(audio.duration * 1000) +
          " · 작업 기록 " + timecode(job.duration_ms));
      }
      warning.textContent = notes.join(" ");
      status.textContent = "";
      $("audio-controls").hidden = false;
      updateButtons();
    };
    audio.onerror = () => {
      if (media !== audio) return;
      disconnect();
      warning.textContent = "이 브라우저에서 파일을 읽을 수 없습니다. 다른 원본 파일을 선택해 주세요.";
    };
    audio.ontimeupdate = audio.onseeked = () => { if (media === audio) scheduleEnd(); };
    audio.onended = () => { if (media === audio && active && audio.ended) finish(); };
    url = URL.createObjectURL(file);
    audio.src = url;
  };
  list.addEventListener("click", event => {
    const btn = event.target.closest(".segment-time");
    if (!btn || btn.disabled || !media) return;
    if (active === btn && !media.paused) {
      ++playId;
      clearTimeout(timer);
      media.pause();
      indicate(false);
      status.textContent = btn.textContent + " 일시정지";
      return;
    }
    if (active !== btn) { stopSegment(); active = btn; media.currentTime = startTime(); }
    play();
  });
  $("job-review").addEventListener("toggle", () => { if (!$("job-review").open) stopSegment(); });
  $("open-comparison").addEventListener("click", stopSegment);
  window.addEventListener("pagehide", disconnect);
  return () => { stopSegment(); updateButtons(); };
}
