"""File-level orchestration, explicit transient retry, and bounded OOM recovery."""

import sys
from dataclasses import replace
from pathlib import Path
from threading import Lock

from .audio import convert_audio, standard_sample_count
from .chunking import plan_chunks, quarter_chunk
from .contracts import InvalidUtf8Chunk, SttResult, TruncatedChunk, require, validate_stt_result
from .errors import BatchOOM, FatalWorkerError, PipelineError, TransientError
from .merge import merge_results, repair_words
from .progress import report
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


def _recover_chunk(wav_path, parent, reason, adapter, settings, cancellation, log):
    parts = quarter_chunk(parent)
    children = [child for _, child in parts]
    by_id = {child.segment_id: (offset, child) for offset, child in parts}
    log(f"STT_SPLIT: segment_id={parent.segment_id} reason={reason} parts={len(parts)} source_sec={_source_ranges(parent)}")
    tokens, words, excluded = [], [], 0
    # One shared subdivision level for both causes. A child changing failure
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
    return result


def transcribe_batches(wav_path, chunks, adapter, settings, cancellation, log):
    results = []
    for batch, decoded, completed in _decoded_batches(wav_path, chunks, adapter, settings, cancellation, log):
        for chunk, result in zip(batch, decoded):
            if isinstance(result, RECOVERABLE_CHUNKS):
                result = _recover_chunk(wav_path, chunk, result.code, adapter, settings, cancellation, log)
            results.append(result)
        log(f"STT: {completed}/{len(chunks)} chunks completed.")
        report("whisper", completed, len(chunks))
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
            report("vad", 0, 0)
            if self.vad is None:
                from .vad import PyannoteVad
                self.vad = PyannoteVad(settings.pyannote_model, cancellation=cancellation, log=log)
            regions = retry_transient(lambda: self.vad.detect(wav_path), cancellation, log)
            chunks = plan_chunks(wav_path, regions, settings)
            log(f"CHUNKS: {len(regions)} speech regions, {len(chunks)} STT chunks ({settings.chunk_policy}).")
            results = []
            if chunks:
                report("whisper", 0, len(chunks))
                if self.stt is None:
                    from .stt import WhisperStt
                    self.stt = WhisperStt(settings, cancellation=cancellation, log=log)
                results = transcribe_batches(wav_path, chunks, self.stt, settings, cancellation, log)
            cancellation.check()
            document = merge_results(wav_path, chunks, results, vad_regions=regions)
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
