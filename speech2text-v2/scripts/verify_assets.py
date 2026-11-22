"""Verify externally supplied assets without loading models or downloading."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from assets_common import asset_path, verify_file


def verify_assets(root, manifest=None):
    if manifest is None:
        manifest = json.loads((Path(__file__).resolve().parents[1] / "assets-manifest.json").read_text(encoding="utf-8"))
    for name, expected in manifest["files"].items():
        verify_file(asset_path(root, name), expected)
    return len(manifest["files"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--asset-root", required=True, type=Path)
    args = parser.parse_args()
    try:
        count = verify_assets(args.asset_root)
    except (OSError, ValueError) as error:
        print(f"ASSET_VERIFICATION_FAILED: {error}", file=sys.stderr)
        return 1
    print(f"Verified {count} model files.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
