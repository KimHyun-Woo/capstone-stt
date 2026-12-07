import { $ } from "./common.js";
import { renderTextDiff } from "./text-diff.js";

// Align words, punctuation and whitespace separately. Bound the LCS table for long segments.
function alignedRuns(original, final) {
  if (original === final) return [{ before: original, after: final }];
  const tokens = text => text.match(/[\p{L}\p{M}\p{N}]+|\s+|\S/gu) || [];
  const a = tokens(original), b = tokens(final);
  let prefix = 0, endA = a.length, endB = b.length;
  while (prefix < endA && prefix < endB && a[prefix] === b[prefix]) prefix++;
  while (endA > prefix && endB > prefix && a[endA - 1] === b[endB - 1]) { endA--; endB--; }
  const runs = [];
  function append(i, j, k, l) {
    if (i !== j || k !== l) runs.push({ before: a.slice(i,j).join(""), after: b.slice(k,l).join("") });
  }
  append(0,prefix,0,prefix);
  let i = prefix, k = prefix;
  const width = endB - prefix + 1;
  if ((endA - prefix + 1) * width <= 65536) {
    const lengths = new Uint32Array((endA - prefix + 1) * width);
    const index = (x,y) => (x - prefix) * width + y - prefix;
    for (let x = endA - 1; x >= prefix; x--) {
      for (let y = endB - 1; y >= prefix; y--) {
        lengths[index(x,y)] = a[x] === b[y] ? 1 + lengths[index(x+1,y+1)]
          : Math.max(lengths[index(x+1,y)], lengths[index(x,y+1)]);
      }
    }
    let startA = i, startB = k;
    while (i < endA && k < endB) {
      if (a[i] !== b[k]) {
        if (lengths[index(i+1,k)] >= lengths[index(i,k+1)]) i++; else k++;
        continue;
      }
      append(startA,i,startB,k);
      startA = i; startB = k;
      while (i < endA && k < endB && a[i] === b[k]) { i++; k++; }
      append(startA,i,startB,k);
      startA = i; startB = k;
    }
    i = startA; k = startB;
  }
  append(i,endA,k,endB);
  append(endA,a.length,endB,b.length);
  return runs;
}

function displayed(text) {
  if (!text) return "없음";
  return text.trim() ? text : `공백 ${Array.from(text).length}자`;
}

function highlight(segment) {
  const wrapper = document.createElement("div"), line = document.createElement("p");
  const note = document.createElement("p");
  note.className = "review-note"; note.hidden = true;
  const source = Array.from(segment.local_text);
  const spans = segment.llm_assessment?.spans || [];
  function mark(text, before, risks, changed) {
    const button = document.createElement("button");
    button.type = "button"; button.className = changed ? "review-change" : "review-risk";
    if (changed && risks.length) button.classList.add("has-risk");
    button.textContent = text ? displayed(text) : "〔삭제〕";
    const info = [`로컬 원문 · ${displayed(before)}`];
    for (const span of risks) {
      const phrase = source.slice(span.start_char,span.end_char).join("");
      info.push(`“${phrase}” · 위험도 ${span.risk_score.toFixed(2)} · ${span.reasons.join(", ")}`);
    }
    const description = info.join("\n");
    button.setAttribute("aria-label", `${changed ? "변경" : "의심"} · ${button.textContent}. ${description}`);
    const explain = () => { note.textContent = description; note.hidden = false; };
    button.onfocus = button.onclick = button.onmouseenter = explain;
    line.append(button);
  }
  let start = 0;
  for (const run of alignedRuns(segment.local_text, segment.text)) {
    const end = start + Array.from(run.before).length;
    const risks = spans.filter(span => start < end && span.start_char < end && span.end_char > start);
    if (run.before !== run.after) mark(run.after, run.before, risks, true);
    else if (!risks.length) line.append(run.after);
    else {
      const cuts = new Set([start, end]);
      for (const span of risks) {
        cuts.add(Math.max(start,span.start_char)); cuts.add(Math.min(end,span.end_char));
      }
      let cursor = start;
      for (const limit of Array.from(cuts).sort((a,b) => a-b)) {
        if (limit === cursor) continue;
        const phrase = source.slice(cursor,limit).join("");
        const matches = risks.filter(span => span.start_char < limit && span.end_char > cursor);
        if (matches.length) mark(phrase, phrase, matches, false); else line.append(phrase);
        cursor = limit;
      }
    }
    start = end;
  }
  wrapper.append(line,note);
  return wrapper;
}

export function initTranscriptReview() {
  const mode = $("review-mode"), list = $("segments-list");
  const entry = $("open-review"), details = $("job-review");
  entry.onclick = () => {
    details.open = true;
    details.querySelector("summary").focus();
  };
  let segments = [];
  function render() {
    const final = mode.value === "final";
    $("review-legend").hidden = mode.value !== "highlight";
    for (const [index, segment] of segments.entries()) {
      const row = list.children[index], body = row.querySelector(".segment-body");
      row.querySelector(".review-alternative")?.remove();
      body.hidden = !final;
      if (final) continue;
      let alternative;
      if (mode.value === "highlight") alternative = highlight(segment);
      else {
        const pair = document.createElement("dl");
        pair.className = "review-pair";
        const diff = renderTextDiff(segment.local_text, segment.text, "dd");
        for (const [label, value] of [["로컬 원문", diff.left], ["최종문", diff.right]]) {
          const column = document.createElement("div"), term = document.createElement("dt");
          term.textContent = label;
          column.append(term, value); pair.append(column);
        }
        alternative = pair;
      }
      alternative.classList.add("review-alternative");
      body.after(alternative);
    }
  }
  mode.onchange = render;
  return {
    load(items, audioReview) {
      mode.querySelector('[value="highlight"]').textContent = audioReview ? "변경 강조" : "변경·의심 강조";
      $("review-legend").textContent = audioReview ? "변경된 표현을 선택하면 Whisper 원문을 확인할 수 있습니다." : "파란색은 문장 변경, 점선 밑줄은 LLM 의심 위치입니다. 표현을 선택하면 원문과 판별 근거를 확인할 수 있습니다.";
      entry.hidden = !items.length;
      segments = items; $("review-mode-label").hidden = !items.length;
      if (!items.length) mode.value = "final";
      render();
    },
  };
}
