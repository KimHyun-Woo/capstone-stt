"""Test injection for lifecycle tests; never imports torch or reads real weights."""

import sys
from pathlib import Path

from stt_service.windows_launcher import run


def fake_gpu_probe(_profile, **_kwargs):
    return {
        "python": "3.13.13",
        "torch": "2.11.0+cu128",
        "transformers": "5.17.0",
        "cuda_available": True,
        "gpu": "TEST DOUBLE",
    }


if __name__ == "__main__":
    raise SystemExit(run(Path(sys.argv[1]), no_browser=True, probe=fake_gpu_probe))
