"""Apply local setup configuration and start the installed engine interpreter."""
import json
import os
from pathlib import Path
import sys


def main():
    root = Path(__file__).resolve().parents[1]
    path = root / ".cache/runtime-config.json"
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
        os.environ.setdefault("STTP_ASSET_ROOT", config["asset_root"])
        os.environ.setdefault("STTP_FFMPEG_DIR", config["ffmpeg_dir"])
    except (OSError, ValueError, KeyError) as error:
        print(f"SETUP_REQUIRED: run setup.ps1 first ({error})", file=sys.stderr)
        return 1
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    arguments = sys.argv[1:]
    single = bool(arguments and arguments[0] == "--cli")
    module = "transcription_pipeline.cli" if single else "transcription_pipeline"
    os.execv(sys.executable, [sys.executable, "-I", "-X", "utf8", "-m", module, *(arguments[1:] if single else arguments)])


if __name__ == "__main__":
    raise SystemExit(main())
