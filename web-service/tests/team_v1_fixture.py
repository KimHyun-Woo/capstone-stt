"""Opt-in runner of an existing bridge's handle(), replacing inference only."""

import importlib.util
import json
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    path = Path(sys.argv[1]).resolve()
    spec = importlib.util.spec_from_file_location("team_b_worker", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    request = json.load(sys.stdin)
    document = {
        "metadata": {"model": "synthetic-team-contract-check", "max_segment_seconds": 15},
        "segments": [
            {
                "id": 0,
                "start": 0,
                "end": 1,
                "text": "팀 v1 대역 원문",
                "nll": 1.2,
                "low_confidence": True,
            }
        ],
    }
    response = module.handle(request, transcribe_fn=lambda *_args: document)
    print(json.dumps(response, ensure_ascii=False, allow_nan=False))
