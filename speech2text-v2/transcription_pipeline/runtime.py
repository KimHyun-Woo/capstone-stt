from dataclasses import dataclass, field
import os
from pathlib import Path
from threading import Event

from .errors import Cancelled

ROOT = Path(__file__).resolve().parent.parent
RATE = 16_000
PYANNOTE_SHA256 = "8b581be4687be91f4c255c74e71b81d9bdde32898f25542d43ac97b509b905a4"


def asset_root():
    """Host/bootstrap configuration; never part of a transcription request."""
    configured = os.environ.get("STTP_ASSET_ROOT")
    return Path(configured).resolve() if configured else ROOT / "models"


class Cancellation:
    """Signal handlers request cancellation; they never interrupt a file commit."""

    def __init__(self):
        self._requested = Event()

    def request(self):
        self._requested.set()

    def check(self):
        if self._requested.is_set():
            raise Cancelled()


@dataclass(frozen=True)
class Settings:
    # Internal prototype policy, deliberately absent from the two-path CLI.
    chunk_policy: str = "continuous_speech"
    pack_spans: bool = True
    max_samples: int = 28 * RATE
    min_skip_gap_samples: int = 10 * RATE
    segment_max_sec: float | None = 15.0
    fallback_low_density: bool = True
    fallback_density_ratio: float = 0.60
    fallback_residual_ratio: float = 0.75
    fallback_min_chunk_samples: int = 15 * RATE
    fallback_min_vad_sec: float = 5.0
    padding_samples: int = RATE // 5
    batch_size: int = 16
    beams: int = 3
    max_new_tokens: int = 444
    pyannote_model: Path = field(default_factory=lambda: asset_root() / "pyannote-segmentation-3.0/model.pt")
    whisper_model: Path = field(default_factory=lambda: asset_root() / "whisper-large-v3-turbo")
