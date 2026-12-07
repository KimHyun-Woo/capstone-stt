"""Read 서우's speech2text-v2 result JSON (출력 계약 v1) into service segments.

Input shape:
    {"segments": [{"segment_id": 1,
                   "tokens": [{"token_id": 8920, "nll": 0.1}, ...],
                   "words":  [{"start_sec": 1.5, "end_sec": 2.0, "text": "오늘",
                               "token_indices": [0, 1], "nll": 0.2}, ...]}]}

The contract gives no segment start/end, so they come from the first/last word.
Segment ids may skip numbers (empty chunks are dropped); they are kept as-is.
"""

import math
from collections.abc import Mapping

from stt_service.domain.results import Confidence, Segment
from stt_service.domain.selection import WordScore
from stt_service.domain.transcript_v2 import V2Document


class TranscriptFormatError(ValueError):
    pass


def _number(value, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise TranscriptFormatError(f"{name} 값이 유한한 숫자가 아닙니다.")
    return float(value)


def load_v2(payload: Mapping) -> tuple[list[Segment], dict[str, list[WordScore]]]:
    """Return (segments, words per segment_id). Raises TranscriptFormatError on a bad file."""
    if not isinstance(payload, Mapping) or not isinstance(payload.get("segments"), list):
        raise TranscriptFormatError("최상위에 segments 배열이 없습니다.")
    segments, words_by_id, seen, previous_end = [], {}, set(), 0
    for raw in payload["segments"]:
        sid = raw.get("segment_id")
        if isinstance(sid, bool) or not isinstance(sid, int) or sid in seen:
            raise TranscriptFormatError("segment_id가 정수가 아니거나 중복됐습니다.")
        seen.add(sid)
        tokens, words = raw.get("tokens"), raw.get("words")
        if not isinstance(tokens, list) or not isinstance(words, list):
            raise TranscriptFormatError(f"세그먼트 {sid}에 tokens/words 배열이 없습니다.")
        if not words:
            continue  # normal empty chunk
        parsed = []
        for w in words:
            text = w.get("text")
            if not isinstance(text, str) or not text.strip():
                raise TranscriptFormatError(f"세그먼트 {sid}에 빈 단어가 있습니다.")
            start = _number(w.get("start_sec"), "start_sec")
            end = _number(w.get("end_sec"), "end_sec")
            nll = _number(w.get("nll"), "nll")
            if not 0 <= start < end or nll < 0:
                raise TranscriptFormatError(f"세그먼트 {sid}의 단어 시간·NLL이 잘못됐습니다.")
            parsed.append((start, end, text.strip(), nll))
        start_ms = round(parsed[0][0] * 1000)
        end_ms = max(round(max(p[1] for p in parsed) * 1000), start_ms + 1)
        if start_ms < previous_end:
            raise TranscriptFormatError(f"세그먼트 {sid}가 앞 세그먼트와 시간이 겹칩니다.")
        previous_end = end_ms
        token_nlls = [_number(t.get("nll"), "token nll") for t in tokens]
        mean = sum(token_nlls) / len(token_nlls) if token_nlls else None
        text = " ".join(p[2] for p in parsed)
        segment_id = str(sid)
        segments.append(
            Segment(
                segment_id=segment_id,
                start_ms=start_ms,
                end_ms=end_ms,
                original_text=text,
                local_text=text,
                retranscribed_text=None,
                text=text,
                source="local",
                confidence=None
                if mean is None
                else Confidence(kind="whisper_mean_token_nll", value=mean, higher_is_better=False),
                error=None,
            )
        )
        words_by_id[segment_id] = [WordScore(p[2], p[3]) for p in parsed]
    return segments, words_by_id


def project_v2(
    document: V2Document, duration_ms: int
) -> tuple[list[Segment], dict[str, list[WordScore]]]:
    """Lossless document is stored separately; this is the versioned web-text projection.

    No v1 review policy is invented for v2. review=None means not assessed by
    that policy, not "safe". Optional LLM risk judging remains a separate step.
    """
    return (
        [Segment.model_validate(s) for s in document.web_segments(duration_ms)],
        {
            str(s.segment_id): [WordScore(w.text, w.nll) for w in s.words]
            for s in document.segments
            if s.words
        },
    )
