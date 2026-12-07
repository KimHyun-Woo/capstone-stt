/**
 * Conservative client-side display/export filter for pure Korean hesitation fillers.
 *
 * Never modifies stored transcripts, Diff views, or CER metrics.
 * Intentionally excludes homograph words (그/저/이제/좀/뭐/네/예/자/그러니까)
 * and keeps tokens with question/exclamation/quote/bracket punctuation intact.
 */

const PURE_HESITATIONS = new Set([
  "어",
  "어어",
  "어어어",
  "음",
  "음음",
  "음음음",
  "으음",
  "으응",
  "에",
  "에에",
  "아",
  "아아",
  "흠",
]);

const HESITATION_TOKEN_RE = /^([,.…~\-·]*)([가-힣]+)([,.…~\-·]*)$/;

export function filterPureFillers(text) {
  if (!text) return { text: "", removedCount: 0, fallbackToRaw: false };
  let removedCount = 0;
  const keptLines = [];
  for (const line of text.split("\n")) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    const keptTokens = [];
    for (const token of trimmed.split(/\s+/)) {
      const match = HESITATION_TOKEN_RE.exec(token);
      if (match && PURE_HESITATIONS.has(match[2])) {
        removedCount += 1;
        continue;
      }
      keptTokens.push(token);
    }
    if (keptTokens.length) keptLines.push(keptTokens.join(" "));
  }
  const filtered = keptLines.join("\n");
  if (!filtered.trim()) {
    return { text, removedCount: 0, fallbackToRaw: true };
  }
  return { text: filtered, removedCount, fallbackToRaw: false };
}
