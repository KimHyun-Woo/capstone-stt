const ALNUM_RE = /[^0-9A-Za-z가-힣]+/g;
const MAX_LCS_CELLS = 25600;

function tokenizeWords(text) {
  const words = [];
  for (const match of text.matchAll(/\S+/g)) {
    const raw = match[0];
    const start = match.index;
    const norm = raw.replace(ALNUM_RE, "").toLowerCase();
    words.push({ raw, norm: norm || raw, start, end: start + raw.length });
  }
  return words;
}

function lcsMatches(a, b) {
  const m = a.length, n = b.length;
  const stride = n + 1;
  const dp = new Uint16Array((m + 1) * stride);
  for (let i = m - 1; i >= 0; i--) {
    const row = i * stride, next = (i + 1) * stride;
    const key = a[i].norm;
    for (let j = n - 1; j >= 0; j--) {
      dp[row + j] = key === b[j].norm
        ? dp[next + j + 1] + 1
        : Math.max(dp[next + j], dp[row + j + 1]);
    }
  }
  const pairs = [];
  let i = 0, j = 0;
  while (i < m && j < n) {
    if (a[i].norm === b[j].norm) {
      pairs.push([i, j]);
      i++; j++;
    } else if (dp[(i + 1) * stride + j] >= dp[i * stride + j + 1]) {
      i++;
    } else {
      j++;
    }
  }
  return pairs;
}

function classifyDiff(leftText, rightText) {
  const a = tokenizeWords(leftText), b = tokenizeWords(rightText);
  const leftMarks = new Array(a.length).fill(null);
  const rightMarks = new Array(b.length).fill(null);
  if (!a.length || !b.length || a.length * b.length > MAX_LCS_CELLS) {
    if (a.length && !b.length) leftMarks.fill("del");
    if (b.length && !a.length) rightMarks.fill("ins");
    return { a, b, leftMarks, rightMarks };
  }
  const pairs = lcsMatches(a, b);
  pairs.push([a.length, b.length]);
  let li = 0, ri = 0;
  for (const [mi, mj] of pairs) {
    if (li < mi || ri < mj) {
      const leftJoined = a.slice(li, mi).map(w => w.raw.replace(ALNUM_RE, "").toLowerCase()).join("");
      const rightJoined = b.slice(ri, mj).map(w => w.raw.replace(ALNUM_RE, "").toLowerCase()).join("");
      const spacingOnly = Boolean(leftJoined) && leftJoined === rightJoined;
      for (let k = li; k < mi; k++) leftMarks[k] = spacingOnly ? "minor" : "del";
      for (let k = ri; k < mj; k++) rightMarks[k] = spacingOnly ? "minor" : "ins";
    }
    if (mi < a.length && mj < b.length && a[mi].raw !== b[mj].raw) {
      leftMarks[mi] = "minor";
      rightMarks[mj] = "minor";
    }
    li = mi + 1;
    ri = mj + 1;
  }
  return { a, b, leftMarks, rightMarks };
}

function buildMarkedNode(tagName, text, words, marks) {
  const container = document.createElement(tagName);
  if (!words.length) {
    container.textContent = text;
    return container;
  }
  let cursor = 0;
  let i = 0;
  while (i < words.length) {
    const kind = marks[i];
    if (!kind) {
      i++;
      continue;
    }
    const start = words[i].start;
    let end = words[i].end;
    let j = i + 1;
    while (j < words.length && marks[j] === kind) {
      end = words[j].end;
      j++;
    }
    if (start > cursor) container.append(text.slice(cursor, start));
    const el = document.createElement(kind === "del" ? "del" : kind === "ins" ? "ins" : "span");
    el.className = `diff-${kind}`;
    el.textContent = text.slice(start, end);
    container.append(el);
    cursor = end;
    i = j;
  }
  if (cursor < text.length) container.append(text.slice(cursor));
  return container;
}

export function renderTextDiff(leftText, rightText, tagName = "p") {
  const leftStr = leftText || "", rightStr = rightText || "";
  if (leftStr === rightStr) {
    const left = document.createElement(tagName); left.textContent = leftStr;
    const right = document.createElement(tagName); right.textContent = rightStr;
    return { left, right };
  }
  const { a, b, leftMarks, rightMarks } = classifyDiff(leftStr, rightStr);
  return {
    left: buildMarkedNode(tagName, leftStr, a, leftMarks),
    right: buildMarkedNode(tagName, rightStr, b, rightMarks),
  };
}
