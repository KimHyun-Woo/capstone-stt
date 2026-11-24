"""Repair local intervals, then restore source time without changing token scores."""

from dataclasses import replace

from .contracts import Word, mean_nll, require, validate_chunks, validate_document, validate_spans, validate_stt_result
from .runtime import RATE


def map_interval(chunk, start, end):
    require(0 <= start < end <= chunk.length, "Cannot map an invalid local interval.")
    parts, offset = [], 0
    for span in chunk.spans:
        a, b = max(start, offset), min(end, offset + span.length)
        if a < b:
            parts.append((span.start_sample + a - offset, span.start_sample + b - offset))
        offset += span.length
    require(bool(parts), "Local interval has no source mapping.")
    # A seam-crossing unit uses the smallest source envelope, including its gap.
    return parts[0][0], parts[-1][1]


def _combine(left, right, tokens):
    refs = tuple(sorted(set(left.token_indices) | set(right.token_indices)))
    return Word(min(left.start_sample, right.start_sample), max(left.end_sample, right.end_sample),
                left.text + " " + right.text, refs, mean_nll(tokens, refs))


def repair_words(words, tokens, length):
    """Null runs use the previous end to the next valid start; merge if no room.

    Reversed or overlapping text-order intervals are merged by a stack. No text
    is dropped and scores always come from the union of original references.
    """
    resolved, i = [], 0
    while i < len(words):
        word = words[i]
        if word.start_sample is not None:
            resolved.append(word)
            i += 1
            continue
        stop = i + 1
        while stop < len(words) and words[stop].start_sample is None:
            stop += 1
        start = resolved[-1].end_sample if resolved else 0
        end = words[stop].start_sample if stop < len(words) else length
        run = words[i:stop]
        refs = tuple(sorted({ref for unit in run for ref in unit.token_indices}))
        text = " ".join(unit.text for unit in run)
        if start < end:
            resolved.append(Word(start, end, text, refs, mean_nll(tokens, refs)))
        elif resolved:
            # There is no positive gap. Attach the unresolved text to its
            # preceding timed unit; the stack below also handles the next unit.
            previous = resolved.pop()
            refs = tuple(sorted(set(previous.token_indices) | set(refs)))
            resolved.append(replace(previous, text=previous.text + " " + text,
                                    token_indices=refs, nll=mean_nll(tokens, refs)))
        else:
            # Leading unresolved text and a following unit starting at zero.
            following = words[stop]
            refs = tuple(sorted(set(refs) | set(following.token_indices)))
            resolved.append(replace(following, text=text + " " + following.text,
                                    token_indices=refs, nll=mean_nll(tokens, refs)))
            stop += 1
        i = stop
    stack = []
    for word in resolved:
        while stack and stack[-1].end_sample > word.start_sample:
            word = _combine(stack.pop(), word, tokens)
        stack.append(word)
    return stack


def merge_with_length(sample_count, chunks, results, *, vad_regions):
    validate_spans(vad_regions, sample_count)
    validate_chunks(chunks, sample_count)
    expected = [c.segment_id for c in chunks]
    actual = [r.segment_id for r in results]
    require(len(actual) == len(set(actual)) and set(actual) == set(expected), "STT results are missing, duplicated, or unknown.")
    by_id = {r.segment_id: r for r in results}
    segments = []
    for chunk in chunks:
        result = by_id[chunk.segment_id]
        validate_stt_result(result, chunk)
        if not result.words:
            continue
        words = []
        for word in repair_words(result.words, result.tokens, chunk.length):
            start, end = map_interval(chunk, word.start_sample, word.end_sample)
            words.append({"start_sec": start / RATE, "end_sec": end / RATE, "text": word.text,
                          "token_indices": list(word.token_indices), "nll": word.nll})
        segments.append({"segment_id": chunk.segment_id,
                         "tokens": [{"token_id": t.token_id, "nll": t.nll} for t in result.tokens],
                         "words": words})
    document = {"vad_regions": [{"start_sec": span.start_sample / RATE, "end_sec": span.end_sample / RATE}
                                for span in vad_regions], "segments": segments}
    validate_document(document, sample_count)
    return document


def merge_results(wav_path, chunks, results, *, vad_regions):
    from .audio import standard_sample_count
    return merge_with_length(standard_sample_count(wav_path), chunks, results, vad_regions=vad_regions)
