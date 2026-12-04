import { reviewState, reviewLabel } from "./audio-review.js";
import { $, json, timecode } from "./common.js";

export function initTimeline(path) {
  const panel = $("audio-timeline"), review = $("job-review");
  const vad = $("timeline-vad"), local = $("timeline-local"), flags = $("timeline-review");
  const info = $("timeline-info"), retry = $("retry-vad");
  let model, dirty = false, vadRequest;

  function clock(ms) {
    return timecode(ms, model.length >= 3600000);
  }

  function place(element, start, end) {
    const limit = model.length;
    if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start || end <= 0 || start >= limit) return false;
    const left = Math.max(0, start);
    element.style.left = (100 * left / limit) + "%";
    element.style.width = (100 * (Math.min(limit, end) - left) / limit) + "%";
    return true;
  }

  function marker(parent, segment, classes, label) {
    const mark = document.createElement("button");
    if (!place(mark, segment.start_ms, segment.end_ms)) return;
    mark.type = "button";
    mark.className = "timeline-mark " + classes;
    mark.dataset.segmentId = segment.segment_id;
    mark.tabIndex = parent.childElementCount ? -1 : 0;
    const range = ms => clock(ms) + "." + String(ms % 1000).padStart(3, "0");
    const description = range(segment.start_ms) + " – " + range(segment.end_ms) + " · " + label;
    mark.title = description;
    mark.setAttribute("aria-label", description);
    mark.onclick = () => {
      info.textContent = description;
      model.navigate(String(segment.segment_id));
    };
    parent.append(mark);
  }

  // One tab stop per track keeps long recordings traversable.
  for (const track of [local, flags]) {
    track.onfocusin = ({target}) => {
      if (target.parentElement !== track) return;
      const previous = track.querySelector('[tabindex="0"]');
      if (previous) previous.tabIndex = -1;
      target.tabIndex = 0;
    };
    track.onkeydown = event => {
      const mark = event.target;
      const next = {ArrowLeft: mark.previousElementSibling, ArrowRight: mark.nextElementSibling,
        Home: track.firstElementChild, End: track.lastElementChild};
      if (!Object.hasOwn(next, event.key)) return;
      event.preventDefault();
      next[event.key]?.focus();
    };
  }

  async function drawVad(current) {
    retry.hidden = true;
    try {
      // Retain only VAD intervals once the response containing word/token data is read.
      vadRequest ??= json(path + "/transcription-v2").then(result => result.transcription.vad_regions);
      const regions = await vadRequest;
      if (current !== model) return;
      const fragment = document.createDocumentFragment();
      for (const region of regions) {
        const band = document.createElement("span");
        if (place(band, region.start_sec * 1000, region.end_sec * 1000)) fragment.append(band);
      }
      vad.replaceChildren(fragment);
      $("timeline-audio").classList.add("with-vad");
      $("vad-key").hidden = $("quiet-key").hidden = false;
      if (info.textContent === "음성 감지 범위를 불러오지 못했습니다.") info.textContent = "";
    } catch {
      if (current !== model) return;
      vadRequest = undefined;
      info.textContent = "음성 감지 범위를 불러오지 못했습니다.";
      retry.hidden = false;
    }
  }

  function draw() {
    if (!review.open || !model || !dirty || panel.hidden) return;
    dirty = false;
    const audioMarks = document.createDocumentFragment(), reviewMarks = document.createDocumentFragment();
    for (const segment of model.collection.segments) {
      const state = model.windows.get(segment.segment_id)?.state;
      const labels = [], styles = [];
      if (state === "replaced") { labels.push("CLOVA 반영"); styles.push("applied"); }
      if (model.collection.audio_review_mode) {
        labels.push(reviewLabel(segment));
        styles.push({changed: "applied", verified: "verified", failed: "failed"}[reviewState(segment)]);
        if (segment.boundary_note) { labels.push("경계 표시"); styles.push("boundary"); }
      }
      if (["failed", "mapping_failed", "unconfirmed"].includes(state) || (!state && segment.source === "retranscription_failed")) {
        labels.push("실패·미확정"); styles.push("failed");
      }
      if (segment.llm_assessment?.spans.length) { labels.push("LLM 의심"); styles.push("risk"); }
      const label = ["전사 구간", ...labels].join(" · ");
      if (segment.original_id !== null || segment.text) marker(audioMarks, segment, "local-mark", label);
      if (labels.length) marker(reviewMarks, segment, styles.join(" "), label);
    }
    local.replaceChildren(audioMarks);
    flags.replaceChildren(reviewMarks);
    vad.replaceChildren();
    $("timeline-audio").classList.remove("with-vad");
    $("vad-key").hidden = $("quiet-key").hidden = retry.hidden = true;
    info.textContent = "";
    const axisTime = ms => model.length < 4000
      ? (ms / 1000).toFixed(2) + "초" : clock(ms);
    $("timeline-length").textContent = axisTime(model.length);
    const ticks = [0, 1, 2, 3, 4].map(index => {
      const tick = document.createElement("span");
      tick.textContent = axisTime(index * model.length / 4);
      tick.style.left = (index * 25) + "%";
      return tick;
    });
    $("timeline-ruler").replaceChildren(...ticks);
    if (model.collection.v2_summary) drawVad(model);
  }
  retry.onclick = () => drawVad(model);
  review.addEventListener("toggle", draw);
  return {
    load(job, collection, windows, navigate) {
      model = {length: job.duration_ms, collection, windows, navigate};
      const audio = !!collection.audio_review_mode;
      $("timeline-applied-key").textContent = audio ? "Gemini 교정" : "CLOVA 반영";
      $("timeline-failed-key").textContent = audio ? "원문 복구·공백 실패" : "실패·미확정";
      $("timeline-risk-key").hidden = audio;
      $("timeline-verified-key").hidden = $("timeline-boundary-key").hidden = !audio;
      dirty = true;
      panel.hidden = !(model.length > 0 && (collection.segments.length || collection.v2_summary));
      draw();
    },
  };
}
