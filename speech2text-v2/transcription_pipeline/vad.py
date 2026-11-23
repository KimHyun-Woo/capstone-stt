"""pyannote segmentation-3.0 Torch CPU with bounded windows and padded tails."""

import hashlib
from pathlib import Path

from .audio import standard_sample_count
from .contracts import Span, require, validate_spans
from .errors import PipelineError
from .runtime import Cancellation, PYANNOTE_SHA256, RATE


def window_starts(sample_count, window, hop):
    require(sample_count > 0 and window > 0 and hop > 0, "Invalid VAD window dimensions.")
    starts = range(0, max(1, sample_count - window + hop), hop)
    if starts[-1] + window < sample_count:
        return range(0, starts[-1] + 2 * hop, hop)
    return starts


class PyannoteVad:
    def __init__(self, model_path, *, cancellation=None, log=lambda _: None):
        self.model_path = Path(model_path)
        self.cancellation = cancellation or Cancellation()
        self.log = log
        self.model = None

    def _load(self):
        if self.model is not None:
            return
        self.cancellation.check()
        if not self.model_path.is_file():
            raise PipelineError("MODEL_MISSING", f"Missing pyannote Torch model: {self.model_path}")
        with self.model_path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != PYANNOTE_SHA256:
            raise PipelineError("MODEL_MISMATCH", "pyannote Torch checksum differs from the pinned model.")
        try:
            import torch
            from .vad_model import Segmentation
            torch.set_num_threads(4)
            model = Segmentation().cpu().float()
            model.load_state_dict(torch.load(self.model_path, map_location="cpu", weights_only=True), strict=True)
            model.eval().requires_grad_(False)
        except (ImportError, RuntimeError, ValueError, OSError) as error:
            raise PipelineError("VAD_LOAD_FAILED", str(error)) from error
        self.window, self.shift, self.field = 160_000, 270, 991
        self.model = model
        self.log("VAD: loaded local pyannote segmentation-3.0 Torch CPU FP32 model.")

    def _infer(self, batch):
        import torch
        try:
            with torch.inference_mode():
                return self.model(torch.from_numpy(batch)).numpy()
        except RuntimeError as error:
            raise PipelineError("VAD_INFERENCE_FAILED", str(error)) from error

    def close(self):
        self.model = None

    def detect(self, wav_path):
        import numpy as np
        import soundfile as sf

        count = standard_sample_count(wav_path)
        self._load()
        starts = window_starts(count, self.window, self.window // 10)
        frames = (self.window - self.field) // self.shift + 1
        size = (starts[-1] + self.window) // self.shift + 2
        votes = np.zeros(size, dtype=np.float64)
        weights = np.zeros(size, dtype=np.float64)
        hamming = np.hamming(frames)
        try:
            with sf.SoundFile(wav_path) as stream:
                for offset in range(0, len(starts), 32):
                    self.cancellation.check()
                    batch_starts = starts[offset:offset + 32]
                    clips = []
                    for start in batch_starts:
                        stream.seek(start)
                        clip = stream.read(self.window, dtype="float32", always_2d=False)
                        require(len(clip) == min(self.window, count - start) and np.isfinite(clip).all(), "Invalid VAD input samples.")
                        clips.append(np.pad(clip, (0, self.window - len(clip))))
                    batch = np.stack(clips)[:, None, :]
                    logits = self._infer(batch)
                    require(logits.shape == (len(clips), frames, 7) and np.isfinite(logits).all(), "Invalid VAD output shape or values.")
                    # Class 0 contains no speaker; all six other powerset classes
                    # contain speech, regardless of their temporary speaker IDs.
                    active = logits.argmax(axis=-1) != 0
                    for start, speech in zip(batch_starts, active):
                        first = int(start / self.shift + 0.5)
                        votes[first:first + frames] += speech * hamming
                        weights[first:first + frames] += hamming
                    if offset % 320 == 0 or offset + 32 >= len(starts):
                        self.log(f"VAD: {min(offset + len(clips), len(starts))}/{len(starts)} windows completed.")
        except (OSError, sf.LibsndfileError) as error:
            raise PipelineError("VAD_AUDIO_FAILED", str(error)) from error
        self.cancellation.check()
        centers = np.arange(size) * self.shift + self.field // 2
        active = (weights > 0) & (votes >= 0.5 * weights) & (centers < count)
        edges = np.flatnonzero(np.diff(np.r_[False, active, False]))
        merged = []
        for first, last in edges.reshape(-1, 2):
            start, end = int(centers[first]), min(int(centers[last]), count)
            if start >= end:
                continue
            if merged and start - merged[-1].end_sample < RATE // 5:
                merged[-1] = Span(merged[-1].start_sample, end)
            else:
                merged.append(Span(start, end))
        regions = [span for span in merged if span.length >= RATE // 10]
        validate_spans(regions, count)
        return regions
