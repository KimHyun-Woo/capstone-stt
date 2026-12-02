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


def _near_vad_silence(t_sec, vad_regions, tol_sec=0.35):
    for i in range(len(vad_regions) - 1):
        g_start = vad_regions[i]["end_sec"]
        g_end = vad_regions[i + 1]["start_sec"]
        gap = g_end - g_start
        if gap > 0 and g_start - tol_sec <= t_sec <= g_end + tol_sec:
            return True, gap
    return False, 0.0


def _split_words_smart(words, vad_regions, max_sec=15.0):
    """Split a word sequence into <=max_sec groups preferring VAD silence + sentence ends."""
    if not words or words[-1]["end_sec"] - words[0]["start_sec"] <= max_sec:
        return [words] if words else []
    groups, start_idx, n = [], 0, len(words)
    while start_idx < n:
        if words[-1]["end_sec"] - words[start_idx]["start_sec"] <= max_sec:
            groups.append(words[start_idx:])
            break
        t0 = words[start_idx]["start_sec"]
        limit = start_idx + 1
        while limit < n and words[limit]["end_sec"] - t0 <= max_sec:
            limit += 1
        if limit <= start_idx + 1:
            groups.append([words[start_idx]])
            start_idx += 1
            continue
        tail_end = words[-1]["end_sec"]
        two_way = [k for k in range(start_idx + 1, limit + 1)
                   if k < n and (tail_end - words[k]["start_sec"]) <= max_sec]
        candidates = two_way if two_way else [
            k for k in range(start_idx + 1, limit + 1)
            if k < n and (words[k - 1]["end_sec"] - t0) >= 3.5
        ]
        if not candidates:
            candidates = [limit] if limit < n else [n]
        best_k, best_score = candidates[-1], -1e9
        for k in candidates:
            if k >= n:
                continue
            left_dur = words[k - 1]["end_sec"] - t0
            t_cut = 0.5 * (words[k - 1]["end_sec"] + words[k]["start_sec"])
            w_gap = max(0.0, words[k]["start_sec"] - words[k - 1]["end_sec"])
            sent_end = words[k - 1]["text"].rstrip().endswith((".", "?", "!"))
            near_sil, sil_dur = _near_vad_silence(t_cut, vad_regions, tol_sec=0.35)
            score = 0.0
            if sent_end and near_sil:
                score += 120.0 + min(sil_dur, 2.0) * 15.0
            elif near_sil:
                score += 65.0 + min(sil_dur, 2.0) * 15.0
            elif sent_end:
                score += 55.0
            score += min(w_gap, 2.0) * 10.0
            if two_way:
                right_dur = tail_end - words[k]["start_sec"]
                score -= abs(left_dur - right_dur) * 0.4
            else:
                score += left_dur * 0.5
            if score > best_score:
                best_score, best_k = score, k
        groups.append(words[start_idx:best_k])
        start_idx = best_k
    return groups


def split_segments_smart(segments, vad_regions, max_sec=15.0):
    """Split segments longer than max_sec on word timestamps while preserving V2 contract."""
    if max_sec is None or max_sec <= 0:
        return segments
    needs_split = any(
        seg["words"] and (seg["words"][-1]["end_sec"] - seg["words"][0]["start_sec"]) > max_sec
        for seg in segments
    )
    if not needs_split:
        return segments
    split_out, next_id = [], 1
    for seg in segments:
        words, tokens = seg["words"], seg["tokens"]
        if not words:
            continue
        if words[-1]["end_sec"] - words[0]["start_sec"] <= max_sec:
            split_out.append({"segment_id": next_id, "tokens": tokens, "words": words})
            next_id += 1
            continue
        for grp in _split_words_smart(words, vad_regions, max_sec=max_sec):
            used_old = sorted({idx for w in grp for idx in w["token_indices"]})
            remap = {old: new for new, old in enumerate(used_old)}
            sub_tokens = [tokens[old] for old in used_old]
            sub_words = [
                {
                    "start_sec": w["start_sec"],
                    "end_sec": w["end_sec"],
                    "text": w["text"],
                    "token_indices": [remap[idx] for idx in w["token_indices"]],
                    "nll": w["nll"],
                }
                for w in grp
            ]
            split_out.append({"segment_id": next_id, "tokens": sub_tokens, "words": sub_words})
            next_id += 1
    return split_out


def merge_with_length(sample_count, chunks, results, *, vad_regions, max_samples=30 * RATE, segment_max_sec=15.0):
    validate_spans(vad_regions, sample_count)
    validate_chunks(chunks, sample_count, max_samples)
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
    vad_dicts = [{"start_sec": span.start_sample / RATE, "end_sec": span.end_sample / RATE}
                 for span in vad_regions]
    segments = split_segments_smart(segments, vad_dicts, max_sec=segment_max_sec)
    document = {"vad_regions": vad_dicts, "segments": segments}
    validate_document(document, sample_count)
    return document


def merge_results(wav_path, chunks, results, *, vad_regions, max_samples=30 * RATE, segment_max_sec=15.0):
    from .audio import standard_sample_count
    return merge_with_length(
        standard_sample_count(wav_path),
        chunks,
        results,
        vad_regions=vad_regions,
        max_samples=max_samples,
        segment_max_sec=segment_max_sec,
    )
