"""Assign timed recognition text to original segments using a saved clip timeline."""

from dataclasses import dataclass

from .clova_batch import BatchClip


@dataclass(frozen=True)
class TimedText:
    start_ms: int
    end_ms: int
    text: str
    words: tuple["TimedText", ...] = ()


@dataclass(frozen=True)
class Recognition:
    text: str
    segments: tuple[TimedText, ...] = ()


@dataclass(frozen=True)
class Assignment:
    state: str
    replacement: str | None = None
    reason: str | None = None


def _aligned_words(segment: TimedText) -> bool:
    """Use word times only when they account for the whole segment text in order."""
    cursor = 0
    previous_end = segment.start_ms
    for word in segment.words:
        if not previous_end <= word.start_ms < word.end_ms <= segment.end_ms:
            return False
        pos = segment.text.find(word.text, cursor)
        if pos < 0 or segment.text[cursor:pos].strip():
            return False
        cursor = pos + len(word.text)
        previous_end = word.end_ms
    return bool(segment.words) and not segment.text[cursor:].strip()


def assign_response(clip: BatchClip, response: Recognition) -> dict[str, Assignment]:
    ids = [p.segment_id for p in clip.pieces if p.segment_id is not None]
    if not response.text.strip():
        return {sid: Assignment("empty", reason="empty_response") for sid in ids}
    if len(ids) == 1:
        return {ids[0]: Assignment("replaced", response.text)}
    fallback = Assignment("mapping_failed", reason="unusable_timestamps")
    if not response.segments:
        return dict.fromkeys(ids, fallback)

    parts: dict[str, list[str]] = {sid: [] for sid in ids}
    ambiguous: set[str] = set()
    invalid_times: set[str] = set()
    previous_end = 0
    for seg in response.segments:
        if seg.start_ms >= seg.end_ms:
            return dict.fromkeys(ids, fallback)
        if seg.start_ms < previous_end or seg.end_ms > clip.duration_ms:
            # Keep assignments outside the disputed span. An unordered fragment
            # can also invalidate a preceding assignment in that span.
            disputed_end = max(seg.end_ms, previous_end)
            if seg.start_ms >= clip.duration_ms or disputed_end <= 0:
                return dict.fromkeys(ids, fallback)
            invalid_times.update(_overlapping_ids(clip, seg.start_ms, disputed_end))
            previous_end = disputed_end
            continue
        previous_end = seg.end_ms
        if not seg.text.strip():
            continue
        span = clip.source_range(seg.start_ms, seg.end_ms)
        if span is not None:
            parts[span[0]].append(seg.text)
            continue
        if _aligned_words(seg):
            cursor = 0
            last_id = None
            for word in seg.words:
                pos = seg.text.index(word.text, cursor)
                mapped = clip.source_range(word.start_ms, word.end_ms)
                sid = (
                    mapped[0]
                    if mapped is not None
                    else _assign_crossing_word(clip, word.start_ms, word.end_ms)
                )
                if sid is not None:
                    if sid == last_id:
                        parts[sid][-1] += seg.text[cursor:pos] + word.text
                    else:
                        parts[sid].append(word.text)
                    last_id = sid
                else:
                    ambiguous.update(_overlapping_ids(clip, word.start_ms, word.end_ms))
                    last_id = None
                cursor = pos + len(word.text)
        else:
            ambiguous.update(_overlapping_ids(clip, seg.start_ms, seg.end_ms))

    assigned = {}
    for sid in ids:
        if sid in invalid_times:
            assigned[sid] = fallback
        elif sid in ambiguous:
            assigned[sid] = Assignment("mapping_failed", reason="crosses_boundary")
        elif parts[sid]:
            assigned[sid] = Assignment("replaced", " ".join(parts[sid]))
        else:
            assigned[sid] = Assignment("empty", reason="no_assigned_text")
    return assigned


def _assign_crossing_word(clip: BatchClip, start_ms: int, end_ms: int) -> str | None:
    """Assign a single word that straddles one adjacent piece boundary by overlap."""
    overlaps = [
        (p.segment_id, min(p.clip_end_ms, end_ms) - max(p.clip_start_ms, start_ms))
        for p in clip.pieces
        if p.clip_start_ms < end_ms and start_ms < p.clip_end_ms
    ]
    if len(overlaps) != 2:
        return None
    (first_id, first_ms), (second_id, second_ms) = overlaps
    if first_id is None and second_id is None:
        return None
    if first_id is None:
        return second_id if second_ms > first_ms else None
    if second_id is None:
        return first_id if first_ms > second_ms else None
    return first_id if first_ms >= second_ms else second_id


def _overlapping_ids(clip: BatchClip, start_ms: int, end_ms: int):
    return (
        p.segment_id
        for p in clip.pieces
        if p.segment_id is not None and p.clip_start_ms < end_ms and start_ms < p.clip_end_ms
    )
