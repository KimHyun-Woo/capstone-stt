"""Plan source spans without copying or modifying audio."""

from bisect import bisect_right

from .contracts import Chunk, Span, integer, require, validate_chunks, validate_spans
from .runtime import Settings


def quarter_chunk(chunk):
    """Partition packed sample coordinates; keep source gaps out of the audio.

    Return (parent-local offset, child) pairs. Child IDs are temporary within
    this retry and are never published. Sub-sample empty quarters are omitted.
    """
    require(chunk.length > 0, "Cannot split an empty chunk.")
    children = []
    for part in range(4):
        start, end = chunk.length * part // 4, chunk.length * (part + 1) // 4
        if start == end:
            continue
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
    require(integer(settings.max_samples) and 0 < settings.max_samples <= 240_000, "Invalid maximum chunk length.")
    require(integer(settings.padding_samples) and settings.padding_samples >= 0, "Invalid context padding.")
    require(settings.chunk_policy in ("preserve_all", "skip_non_speech"), "Unknown chunk policy.")
    if not speech_regions:
        return []
    maximum, padding = settings.max_samples, settings.padding_samples
    chunks = []
    if settings.chunk_policy == "preserve_all":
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
