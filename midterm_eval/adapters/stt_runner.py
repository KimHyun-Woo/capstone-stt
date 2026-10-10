"""팀 STT(speech2text/main.py)를 모델 한 번만 올려 여러 파일에 쓰는 실행기. 측정(run_eval.py)과 앱 워커(b_worker.py)가 같이 쓴다.

팀 코드는 고치지 않는다. 처리 순서(WAV 읽기 → VAD 15초 분할 → beam 3 디코딩 → 구간·단어 NLL → 저신뢰 표시)는
speech2text/main.py transcribe()와 같고, 다른 점은 두 가지뿐이다.
- 모델을 프로세스당 한 번만 올린다 (측정에서 로딩 시간이 샘플 시간에 섞이지 않게)
- 정밀도 선택: float32(팀 기본) / float16. 기본 auto = VRAM 6GB 미만 GPU면 float16, 그 외 float32
  (예: GTX 1060 3GB는 float32 모델 약 3.2GB가 안 들어가서 float16 필요)

환경 변수: STT_DTYPE(auto|float32|float16), STT_THREADS(CPU 스레드, 기본 4 = 팀 코드와 같음)
"""
import importlib.util
import os
from pathlib import Path
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]


def load_stt_module():
    """speech2text/main.py와 correction/main.py가 둘 다 'main'이라 이름을 바꿔 불러온다."""
    spec = importlib.util.spec_from_file_location("stt_main", ROOT / "speech2text" / "main.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def choose_dtype(torch, requested=None):
    requested = (requested or os.environ.get("STT_DTYPE") or "auto").lower()
    if requested in ("float32", "float16"):
        return getattr(torch, requested)
    if torch.cuda.is_available() and torch.cuda.get_device_properties(0).total_memory < 6 * 2**30:
        return torch.float16
    return torch.float32


class _CastFeatures:
    """feature_extractor 출력(float32 멜 스펙트로그램)을 모델 정밀도에 맞춘다 (float16 모델용)."""

    def __init__(self, extractor, dtype):
        self.extractor, self.dtype = extractor, dtype

    def __call__(self, *args, **kwargs):
        features = self.extractor(*args, **kwargs)
        features["input_features"] = features["input_features"].to(self.dtype)
        return features


class Stt:
    def __init__(self, model_name=None, language="ko", dtype=None):
        import torch
        from transformers import WhisperForConditionalGeneration, WhisperProcessor
        self.m, self.torch, self.language = load_stt_module(), torch, language
        self.model_name = model_name or os.environ.get("CAPSTONE_STT_MODEL") or self.m.DEFAULT_MODEL
        torch.set_num_threads(int(os.environ.get("STT_THREADS", "4")))  # 팀 코드 transcribe()와 같은 기본값 4
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        self.dtype = choose_dtype(torch, dtype)
        t = time.perf_counter()
        processor = WhisperProcessor.from_pretrained(self.model_name)
        self.model = WhisperForConditionalGeneration.from_pretrained(
            self.model_name, dtype=self.dtype, attn_implementation="eager").to(self.device).eval()
        self.pieces = self.m.token_bytes(processor.tokenizer)
        self.processor = processor if self.dtype == torch.float32 else SimpleNamespace(
            feature_extractor=_CastFeatures(processor.feature_extractor, self.dtype), tokenizer=processor.tokenizer)
        self.load_seconds = time.perf_counter() - t

    @property
    def dtype_name(self):
        return str(self.dtype).replace("torch.", "")

    def transcribe(self, wav, progress=None):
        """speech2text/main.py transcribe()와 같은 처리 (word_top_n=1, 대체 후보 탐색 없음).

        progress(done, total): 조각 하나를 끝낼 때마다 호출 (앱 진행률 표시용, 선택)
        """
        import numpy as np
        audio = self.m.read_wav(Path(wav))
        segments = []
        language = self.language if self.language in ("ko", "en") else None
        ranges = list(self.m.vad_ranges(audio))
        if progress:
            progress(0, len(ranges))
        for index, (start, end) in enumerate(ranges):
            chunk = audio[start:end]
            text, words, mean = "", [], None
            if np.any(chunk):
                text, words, mean, language = self.m.decode_segment(
                    chunk, self.processor, self.model, language, self.device, self.pieces)
            segments.append({"id": index, "start": start / self.m.RATE, "end": end / self.m.RATE,
                             "text": text, "nll": mean, "words": words})
            if progress:
                progress(index + 1, len(ranges))
        return self.m.document({"model": self.model_name, "language": language, "sample_rate": self.m.RATE,
                                "duration_seconds": len(audio) / self.m.RATE,
                                "max_segment_seconds": self.m.MAX_SECONDS, "word_top_n": 1,
                                "dtype": self.dtype_name, "device": self.device}, segments)
