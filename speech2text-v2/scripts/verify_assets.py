"""Verify externally supplied assets without loading models or downloading."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--asset-root", required=True, type=Path)
    args = parser.parse_args()
    root = args.asset_root.resolve()
    manifest = json.loads((Path(__file__).resolve().parents[1] / "assets-manifest.json").read_text(encoding="utf-8"))
    try:
        for name, expected in manifest["files"].items():
            relative = PurePosixPath(name)
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError(f"Invalid manifest path: {name}")
            path = (root / Path(*relative.parts)).resolve(strict=True)
            if not path.is_relative_to(root):
                raise ValueError(f"Asset path escapes root: {name}")
            if path.stat().st_size != expected["bytes"]:
                raise ValueError(f"Wrong asset size: {name}")
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if digest != expected["sha256"]:
                raise ValueError(f"Wrong asset checksum: {name}")
    except (OSError, ValueError) as error:
        print(f"ASSET_VERIFICATION_FAILED: {error}", file=sys.stderr)
        return 1
    print(f"Verified {len(manifest['files'])} model files for {manifest['engine_version']}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
