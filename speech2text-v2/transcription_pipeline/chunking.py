"""Plan source spans without copying or modifying audio."""

from bisect import bisect_right

from .contracts import Chunk, Span, integer, require, validate_chunks, validate_spans
from .runtime import RATE, Settings


def _slice_chunk(chunk, cuts):
    """Partition a chunk at strictly increasing parent-local sample offsets."""
    require(chunk.length > 0, "Cannot split an empty chunk.")
    require(len(cuts) >= 2 and cuts[0] == 0 and cuts[-1] == chunk.length, "Invalid chunk cut offsets.")
    children = []
    for start, end in zip(cuts, cuts[1:]):
        if start == end:
            continue
        require(0 <= start < end <= chunk.length, "Chunk cut offsets must be increasing.")
        spans, offset = [], 0
        for span in chunk.spans:
            a, b = max(start, offset), min(end, offset + span.length)
            if a < b:
                spans.append(Span(span.start_sample + a - offset, span.start_sample + b - offset))
            offset += span.length
        child = Chunk(len(children) + 1, tuple(spans))
        require(child.length == end - start, "Retry subdivision lost source samples.")
        children.append((start, child))
    require(sum(child.length for _, child in children) == chunk.length, "Retry subdivision is incomplete.")
    return children


def quarter_chunk(chunk):
    """Partition packed sample coordinates; keep source gaps out of the audio.

    Return (parent-local offset, child) pairs. Child IDs are temporary within
    this retry and are never published. Sub-sample empty quarters are omitted.
    """
    require(chunk.length > 0, "Cannot split an empty chunk.")
    cuts = [chunk.length * part // 4 for part in range(5)]
    return _slice_chunk(chunk, cuts)


def _vad_boundaries_in_chunk(chunk, vad_regions, padding_samples):
    """Project VAD speech-end (+padding) boundaries into parent-local sample offsets."""
    if not vad_regions:
        return []
    raw_ends = sorted({s.end_sample + padding_samples for s in chunk_vad_overlaps(chunk, vad_regions)})
    if not raw_ends:
        return []
    local = set()
    offset = 0
    for span in chunk.spans:
        for b in raw_ends:
            if span.start_sample < b < span.end_sample:
                local.add(offset + (b - span.start_sample))
        offset += span.length
    return sorted(local)


def chunk_vad_overlaps(chunk, vad_regions):
    """Return source-time VAD Span intersections clipped to the chunk's spans."""
    if not vad_regions:
        return []
    overlaps = []
    for span in chunk.spans:
        for region in vad_regions:
            if region.end_sample <= span.start_sample:
                continue
            if region.start_sample >= span.end_sample:
                break
            a = max(span.start_sample, region.start_sample)
            b = min(span.end_sample, region.end_sample)
            if a < b:
                overlaps.append(Span(a, b))
    return overlaps


def subdivide_chunk(chunk, vad_regions, *, parts, padding_samples=RATE // 5, max_child_samples=None):
    """Split a long chunk into 2 or 3 bounded sub-chunks preferring internal VAD pause boundaries."""
    require(parts in (2, 3), "Subdivision supports 2 or 3 parts.")
    require(chunk.length > 0, "Cannot split an empty chunk.")
    length = chunk.length
    boundaries = _vad_boundaries_in_chunk(chunk, vad_regions, padding_samples)
    if parts == 2:
        cap = max_child_samples if max_child_samples is not None else max(15 * RATE, (length + 1) // 2)
        cap = max(cap, (length + 1) // 2)
        min_part = min(4 * RATE, length // 3)
        mid = length // 2
        valid = [
            b for b in boundaries
            if b >= min_part and (length - b) >= min_part
            and b <= cap and (length - b) <= cap
        ]
        cut = min(valid, key=lambda b: abs(b - mid)) if valid else mid
        children = _slice_chunk(chunk, [0, cut, length])
        require(all(child.length <= cap for _, child in children), "2-way subdivision exceeded child length cap.")
        return children

    cap = max_child_samples if max_child_samples is not None else max(10 * RATE, (length + 2) // 3)
    cap = max(cap, (length + 2) // 3)
    min_part = min(3 * RATE, length // 4)
    t1, t2 = length // 3, (2 * length) // 3
    cand1 = [
        b for b in boundaries
        if min_part <= b <= cap
        and (length - b) <= 2 * cap
        and b <= length - 2 * min_part
    ]
    c1 = min(cand1, key=lambda b: abs(b - t1)) if cand1 else t1
    cand2 = [
        b for b in boundaries
        if c1 + min_part <= b <= min(c1 + cap, length - min_part)
        and (length - b) <= cap
    ]
    if cand2:
        c2 = min(cand2, key=lambda b: abs(b - t2))
    else:
        c2 = max(c1 + min_part, min(c1 + cap, (c1 + length) // 2))
        if length - c2 > cap:
            c2 = length - cap
    children = _slice_chunk(chunk, [0, c1, c2, length])
    require(all(child.length <= cap for _, child in children), "3-way subdivision exceeded child length cap.")
    return children


def _union(spans):
    result = []
    for span in spans:
        if result and span.start_sample <= result[-1].end_sample:
            result[-1] = Span(result[-1].start_sample, max(result[-1].end_sample, span.end_sample))
        else:
            result.append(span)
    return result


def build_chunks(sample_count, speech_regions, settings=None):
    settings = settings or Settings()
    validate_spans(speech_regions, sample_count)
    require(integer(settings.max_samples) and 0 < settings.max_samples <= 30 * RATE, "Invalid maximum chunk length.")
    require(integer(settings.padding_samples) and settings.padding_samples >= 0, "Invalid context padding.")
    require(integer(settings.min_skip_gap_samples) and settings.min_skip_gap_samples >= 0, "Invalid skip gap threshold.")
    require(settings.chunk_policy in ("continuous_speech", "preserve_all", "skip_non_speech"), "Unknown chunk policy.")
    if not speech_regions:
        return []
    maximum, padding = settings.max_samples, settings.padding_samples
    chunks = []
    if settings.chunk_policy == "continuous_speech":
        # Skip long non-speech prefix/tail/gaps (>= min_skip_gap_samples) without
        # 0ms-splicing separate speech regions into one Whisper input.
        padded = _union([Span(max(0, s.start_sample - padding), min(sample_count, s.end_sample + padding))
                         for s in speech_regions])
        islands = [padded[0]]
        for span in padded[1:]:
            if span.start_sample - islands[-1].end_sample < settings.min_skip_gap_samples:
                islands[-1] = Span(islands[-1].start_sample, max(islands[-1].end_sample, span.end_sample))
            else:
                islands.append(span)
        boundaries = sorted({min(sample_count, s.end_sample + padding) for s in speech_regions})
        for island in islands:
            start = island.start_sample
            while start < island.end_sample:
                end = min(start + maximum, island.end_sample)
                if end < island.end_sample:
                    index = bisect_right(boundaries, end) - 1
                    if index >= 0 and boundaries[index] > start:
                        end = boundaries[index]
                chunks.append(Chunk(len(chunks) + 1, (Span(start, end),)))
                start = end
        expected = islands
    elif settings.chunk_policy == "preserve_all":
        boundaries = sorted({min(sample_count, s.end_sample + padding) for s in speech_regions})
        start = 0
        while start < sample_count:
            end = min(start + maximum, sample_count)
            if end < sample_count:
                index = bisect_right(boundaries, end) - 1
                if index >= 0 and boundaries[index] > start:
                    end = boundaries[index]
            chunks.append(Chunk(len(chunks) + 1, (Span(start, end),)))
            start = end
        expected = [Span(0, sample_count)]
    else:
        expected = _union([Span(max(0, s.start_sample - padding), min(sample_count, s.end_sample + padding)) for s in speech_regions])
        pending, length = [], 0
        for span in expected:
            start = span.start_sample
            while start < span.end_sample:
                end = min(start + maximum - length, span.end_sample)
                pending.append(Span(start, end))
                length += end - start
                start = end
                if length == maximum or not settings.pack_spans:
                    chunks.append(Chunk(len(chunks) + 1, tuple(pending)))
                    pending, length = [], 0
        if pending:
            chunks.append(Chunk(len(chunks) + 1, tuple(pending)))
    validate_chunks(chunks, sample_count, maximum)
    require(_union([span for chunk in chunks for span in chunk.spans]) == expected, "Chunk coverage is incomplete.")
    return chunks


def plan_chunks(wav_path, speech_regions, settings=None):
    from .audio import standard_sample_count
    return build_chunks(standard_sample_count(wav_path), speech_regions, settings)
