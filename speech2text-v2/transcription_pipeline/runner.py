"""File-level orchestration, explicit transient retry, and bounded OOM recovery."""

import math
import statistics
import sys
from dataclasses import replace
from pathlib import Path
from threading import Lock

from .audio import convert_audio, standard_sample_count
from .chunking import chunk_vad_overlaps, plan_chunks, quarter_chunk, subdivide_chunk
from .contracts import InvalidUtf8Chunk, SttResult, TruncatedChunk, require, validate_stt_result
from .errors import BatchOOM, FatalWorkerError, PipelineError, TransientError
from .merge import merge_results, repair_words
from .runtime import Cancellation, RATE, Settings
from .storage import Workspace, preflight

RECOVERABLE_CHUNKS = (TruncatedChunk, InvalidUtf8Chunk)


def stderr(message):
    print(message, file=sys.stderr, flush=True)


def retry_transient(operation, cancellation, log):
    for attempt in range(2):
        cancellation.check()
        try:
            return operation()
        except TransientError:
            if attempt:
                raise
            log("RETRY: explicitly classified transient error; retrying once.")


def _decoded_batches(wav_path, chunks, adapter, settings, cancellation, log):
    require(type(settings.batch_size) is int and settings.batch_size > 0, "Invalid STT batch size.")
    offset, size = 0, settings.batch_size
    while offset < len(chunks):
        cancellation.check()
        batch = chunks[offset:offset + size]
        oom = False
        try:
            decoded = retry_transient(lambda: adapter.decode_batch(wav_path, batch), cancellation, log)
        except BatchOOM:
            if len(batch) == 1:
                raise
            size = max(1, len(batch) // 2)
            oom = True
        if oom:
            # Release failed traceback frames before collecting GPU tensors.
            adapter.release_failed_batch()
            log(f"STT_OOM: retrying unfinished input with batch size {size}.")
            continue
        cancellation.check()
        require(all(isinstance(r, (SttResult, *RECOVERABLE_CHUNKS)) for r in decoded), "Unknown STT batch outcome.")
        require([r.segment_id for r in decoded] == [c.segment_id for c in batch], "STT batch results do not match the input IDs.")
        for result, chunk in zip(decoded, batch):
            require(type(result.segment_id) is int, "STT result ID must be an integer.")
            if isinstance(result, TruncatedChunk):
                require(type(result.generated_tokens) is int and result.generated_tokens == settings.max_new_tokens,
                        "Truncated outcome did not exhaust the token limit.")
            elif isinstance(result, InvalidUtf8Chunk):
                require(all(type(v) is int for v in (result.byte_start, result.byte_end, result.byte_length)) and
                        0 <= result.byte_start < result.byte_end <= result.byte_length,
                        "Invalid UTF-8 outcome has invalid byte coordinates.")
            else:
                validate_stt_result(result, chunk)
        offset += len(batch)
        yield batch, decoded, offset


def _source_ranges(chunk):
    return ",".join(f"[{s.start_sample / RATE:.6f},{s.end_sample / RATE:.6f})" for s in chunk.spans)


def _decode_subdivision(wav_path, parent, parts, reason, adapter, settings, cancellation, log):
    children = [child for _, child in parts]
    by_id = {child.segment_id: (offset, child) for offset, child in parts}
    log(f"STT_SPLIT: segment_id={parent.segment_id} reason={reason} parts={len(parts)} source_sec={_source_ranges(parent)}")
    tokens, words, excluded = [], [], 0
    # One shared subdivision level for retry causes. A child changing failure
    # type does not receive another retry tree. Other errors still fail a file.
    for batch, decoded, _ in _decoded_batches(wav_path, children, adapter, settings, cancellation, log):
        for child, result in zip(batch, decoded):
            offset, _ = by_id[child.segment_id]
            if isinstance(result, RECOVERABLE_CHUNKS):
                excluded += 1
                log(f"STT_EXCLUDED: segment_id={parent.segment_id} part={child.segment_id}/{len(parts)} "
                    f"reason={result.code} source_sec={_source_ranges(child)}")
                continue
            base = len(tokens)
            # Repair inside the successful child first. Parent-level null
            # fallback must not extend text across an excluded sibling's gap.
            repaired = repair_words(result.words, result.tokens, child.length)
            tokens.extend(result.tokens)
            words.extend(replace(word, start_sample=word.start_sample + offset, end_sample=word.end_sample + offset,
                                 token_indices=tuple(i + base for i in word.token_indices)) for word in repaired)
    log(f"STT_RECOVERED: segment_id={parent.segment_id} parts={len(parts)} excluded={excluded}")
    result = SttResult(parent.segment_id, tuple(tokens), tuple(words))
    validate_stt_result(result, parent)
    return result, excluded


def _recover_chunk(wav_path, parent, reason, adapter, settings, cancellation, log):
    result, _ = _decode_subdivision(
        wav_path, parent, quarter_chunk(parent), reason, adapter, settings, cancellation, log
    )
    return result


def _alnum_chars(words):
    return sum(1 for word in words for ch in word.text if ch.isalnum())


def _max_word_repeat_run(words):
    best = run = 1
    for prev, cur in zip(words, words[1:]):
        if cur.text == prev.text and len(cur.text) >= 2:
            run += 1
            if run > best:
                best = run
        else:
            run = 1
    return best


def _passes_fallback_guard(result, excluded, orig_chars, vad_sec, median_cps):
    if excluded > 0 or not result.words or vad_sec <= 0:
        return False
    new_chars = _alnum_chars(result.words)
    min_gain = max(orig_chars + 10, math.ceil(orig_chars * 1.15))
    max_cps = max(12.0, 1.8 * median_cps)
    return new_chars >= min_gain and (new_chars / vad_sec) <= max_cps and _max_word_repeat_run(result.words) < 4


def recover_low_density_chunks(wav_path, chunks, results, vad_regions, adapter, settings, cancellation, log):
    """Re-decode >15s chunks that suffer Whisper under-generation (LongDel).

    Uses strictly online acoustic/text density signals (no ground truth):
    1. Trigger on >fallback_min_chunk_samples chunks with >=fallback_min_vad_sec
       speech whose chars/VAD-sec falls below fallback_density_ratio * file median
       (or completely empty transcription over >=3s speech).
    2. Split into 2 VAD-aligned <=15s halves; cascade to 3-way (<=10s) if 2-way
       fails the online anti-hallucination guard or remains below fallback_residual_ratio.
    3. Accept only candidates passing the online recovery & anti-repetition guard.
    """
    if not settings.fallback_low_density or not chunks or not vad_regions:
        return results
    stats = []
    for chunk, result in zip(chunks, results):
        vad_sec = sum(span.length for span in chunk_vad_overlaps(chunk, vad_regions)) / RATE
        chars = _alnum_chars(result.words)
        stats.append((vad_sec, chars))

    densities = [chars / vad_sec for vad_sec, chars in stats if vad_sec >= 3.0 and chars > 0]
    has_median = len(densities) >= 3
    median_cps = statistics.median(densities) if has_median else 5.0
    if median_cps <= 0:
        return results

    updated = list(results)
    for idx, (chunk, result, (vad_sec, orig_chars)) in enumerate(zip(chunks, results, stats)):
        if chunk.length <= settings.fallback_min_chunk_samples:
            continue
        low_density = (
            has_median
            and vad_sec >= settings.fallback_min_vad_sec
            and (orig_chars / vad_sec) < settings.fallback_density_ratio * median_cps
        )
        empty_speech = orig_chars == 0 and vad_sec >= 3.0
        if not (low_density or empty_speech):
            continue

        cancellation.check()
        parts2 = subdivide_chunk(
            chunk, vad_regions, parts=2, padding_samples=settings.padding_samples, max_child_samples=15 * RATE
        )
        cand2, excl2 = _decode_subdivision(
            wav_path, chunk, parts2, "LOW_DENSITY_2WAY", adapter, settings, cancellation, log
        )
        ok2 = _passes_fallback_guard(cand2, excl2, orig_chars, vad_sec, median_cps)
        dr2 = (_alnum_chars(cand2.words) / vad_sec) / median_cps if vad_sec > 0 else 0.0

        valid = []
        if ok2:
            valid.append(("2way", _alnum_chars(cand2.words), cand2))

        if (not ok2) or (dr2 < settings.fallback_residual_ratio):
            cancellation.check()
            parts3 = subdivide_chunk(chunk, vad_regions, parts=3, padding_samples=settings.padding_samples)
            cand3, excl3 = _decode_subdivision(
                wav_path, chunk, parts3, "LOW_DENSITY_3WAY", adapter, settings, cancellation, log
            )
            if _passes_fallback_guard(cand3, excl3, orig_chars, vad_sec, median_cps):
                valid.append(("3way", _alnum_chars(cand3.words), cand3))

        if valid:
            mode, new_chars, best = max(valid, key=lambda item: item[1])
            updated[idx] = best
            log(f"STT_FALLBACK_ACCEPTED: segment_id={chunk.segment_id} mode={mode} chars={orig_chars}->{new_chars}")
        else:
            log(f"STT_FALLBACK_REJECTED: segment_id={chunk.segment_id} chars={orig_chars} (kept pass-1)")
    return updated


def transcribe_batches(wav_path, chunks, adapter, settings, cancellation, log):
    results = []
    for batch, decoded, completed in _decoded_batches(wav_path, chunks, adapter, settings, cancellation, log):
        for chunk, result in zip(batch, decoded):
            if isinstance(result, RECOVERABLE_CHUNKS):
                result = _recover_chunk(wav_path, chunk, result.code, adapter, settings, cancellation, log)
            results.append(result)
        log(f"STT: {completed}/{len(chunks)} chunks completed.")
    return results


class PipelineSession:
    """A sequential model owner; all file data stays local to run()."""

    def __init__(self, *, settings=None, cancellation=None, log=stderr):
        self.settings = settings or Settings()
        self.cancellation = cancellation or Cancellation()
        self.log = log
        self.base_directory = Path.cwd().resolve()
        self.vad = self.stt = None
        self.poisoned = self.closed = False
        self._lock = Lock()

    def _path(self, value):
        path = Path(value)
        return path if path.is_absolute() else self.base_directory / path

    def run(self, audio_path, output_path):
        if self.closed or self.poisoned:
            raise FatalWorkerError("This pipeline session is closed or no longer safe to reuse.")
        if not self._lock.acquire(blocking=False):
            raise PipelineError("SESSION_BUSY", "A session processes one file at a time.")
        try:
            return self._run_file(audio_path, output_path)
        except FatalWorkerError:
            self.poisoned = True
            raise
        except PipelineError:
            # Includes bounded OOM exhaustion. The worker clears failed traces
            # after constructing the response, before accepting another job.
            raise
        except OSError as error:
            raise PipelineError("FILE_IO_FAILED", str(error)) from error
        except Exception as error:
            self.poisoned = True
            raise FatalWorkerError(f"{type(error).__name__}: {error}") from error
        finally:
            self._lock.release()

    def _run_file(self, audio_path, output_path):
        settings, cancellation, log = self.settings, self.cancellation, self.log
        cancellation.check()
        source, output = preflight(self._path(audio_path), self._path(output_path))
        with Workspace(output, log) as workspace:
            log("AUDIO: decoding and validating mono 16 kHz WAV.")
            wav_path = retry_transient(lambda: convert_audio(source, workspace.path, cancellation), cancellation, log)
            count = standard_sample_count(wav_path)
            cancellation.check()
            log("VAD: detecting speech with pyannote segmentation-3.0.")
            if self.vad is None:
                from .vad import PyannoteVad
                self.vad = PyannoteVad(settings.pyannote_model, cancellation=cancellation, log=log)
            regions = retry_transient(lambda: self.vad.detect(wav_path), cancellation, log)
            chunks = plan_chunks(wav_path, regions, settings)
            log(f"CHUNKS: {len(regions)} speech regions, {len(chunks)} STT chunks ({settings.chunk_policy}).")
            results = []
            if chunks:
                if self.stt is None:
                    from .stt import WhisperStt
                    self.stt = WhisperStt(settings, cancellation=cancellation, log=log)
                results = transcribe_batches(wav_path, chunks, self.stt, settings, cancellation, log)
                results = recover_low_density_chunks(
                    wav_path, chunks, results, regions, self.stt, settings, cancellation, log
                )
            cancellation.check()
            document = merge_results(wav_path, chunks, results, vad_regions=regions,
                                     max_samples=settings.max_samples, segment_max_sec=settings.segment_max_sec)
            workspace.publish(document, count, cancellation)
            log(f"SAVED: {output}")
        return output

    def finish_job(self):
        """Called after exception handlers release their failed batch traces."""
        if self.poisoned:
            return
        release = getattr(self.stt, "release_failed_batch", None)
        if release is not None:
            try:
                release()
            except Exception as error:
                # Do not retract a committed result or mask a file error. Stop
                # this worker after its response instead of reusing bad state.
                self.poisoned = True
                self.log(f"WORKER_STOPPING: could not release job resources: {error}")

    def close(self):
        if self.closed:
            return
        if self._lock.locked():
            raise PipelineError("SESSION_BUSY", "Cannot close a session while a file is running.")
        self.closed = True
        for model in (self.stt, self.vad):
            close = getattr(model, "close", None)
            if close is not None:
                try:
                    close()
                except Exception as error:
                    self.log(f"CLEANUP_WARNING: could not release model resources: {error}")
        self.stt = self.vad = None


def run(audio_path, output_path, *, settings=None, cancellation=None, log=stderr):
    """Compatibility helper for a single file; workers retain PipelineSession."""
    session = PipelineSession(settings=settings, cancellation=cancellation, log=log)
    try:
        return session.run(audio_path, output_path)
    finally:
        session.close()
