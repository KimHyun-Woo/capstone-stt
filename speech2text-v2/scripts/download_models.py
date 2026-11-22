"""Explicit model preparation: pinned downloads, VAD conversion, hash checks.

The transcription worker itself continues to use local files only.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
from assets_common import asset_path, publish, verify_file
from verify_assets import verify_assets


def model_url(repo_id, revision, filename):
    if len(revision) != 40 or any(c not in "0123456789abcdef" for c in revision):
        raise ValueError("Model revision must be a full commit hash.")
    return "https://huggingface.co/" + urllib.parse.quote(repo_id, safe="/") + "/resolve/" + revision + "/" + urllib.parse.quote(filename, safe="/")


def download_file(url, destination, expected, *, opener=None, attempts=3):
    destination = Path(destination)
    if destination.exists():
        verify_file(destination, expected)
        return "reused"
    destination.parent.mkdir(parents=True, exist_ok=True)
    opener = opener or urllib.request.urlopen
    for attempt in range(attempts):
        try:
            with tempfile.TemporaryDirectory(prefix=".sttp-download-", dir=destination.parent) as folder:
                temporary = Path(folder) / "payload"
                written, last_report = 0, time.monotonic()
                request = urllib.request.Request(url, headers={"User-Agent": "sttp-model-setup/0.2.0rc1"})
                with opener(request, timeout=60) as response, temporary.open("xb") as stream:
                    while block := response.read(1024 * 1024):
                        written += len(block)
                        if written > expected["bytes"]:
                            raise ValueError(f"Downloaded asset exceeds pinned size: {destination.name}")
                        stream.write(block)
                        if time.monotonic() - last_report >= 15:
                            print(f"DOWNLOAD: {destination.name} {written}/{expected['bytes']} bytes", file=sys.stderr, flush=True)
                            last_report = time.monotonic()
                publish(temporary, destination, expected)
            return "downloaded"
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt + 1 == attempts:
                raise
            time.sleep(attempt + 1)


def copy_bundled(source, destination, expected):
    verify_file(source, expected)
    if destination.exists():
        verify_file(destination, expected)
        return "reused"
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".sttp-license-", dir=destination.parent) as folder:
        temporary = Path(folder) / "license"
        shutil.copyfile(source, temporary)
        publish(temporary, destination, expected)
    return "bundled"


def prepare(asset_root, *, cache_dir, deps_dir=None):
    manifest = json.loads((ROOT / "assets-manifest.json").read_text(encoding="utf-8"))
    root = Path(asset_root).resolve()
    counts = {"downloaded": 0, "reused": 0, "bundled": 0, "converted": 0}
    # Fail on corrupt existing files before modifying any assets. Valid files
    # remain reusable after interrupted setup; existing files are never replaced.
    for name, expected in manifest["files"].items():
        path = asset_path(root, name)
        if path.exists():
            verify_file(path, expected)
    spec = manifest["sources"]["vad"]
    output = asset_path(root, spec["runtime_file"])
    if output.exists():
        counts["reused"] += 1
    else:
        source = asset_path(Path(cache_dir), spec["revision"] + "/model.onnx")
        expected = {"bytes": spec["onnx_bytes"], "sha256": spec["onnx_sha256"]}
        status = download_file(model_url(spec["repo_id"], spec["revision"], spec["filename"]), source, expected)
        counts[status] += 1
        command = [sys.executable, "-I", "-X", "utf8", str(HERE / "convert_vad.py"), "--onnx-path", str(source), "--output-path", str(output)]
        if deps_dir is not None:
            command.extend(["--deps-dir", str(Path(deps_dir).resolve())])
        subprocess.run(command, check=True)
        verify_file(output, manifest["files"][spec["runtime_file"]])
        counts["converted"] += 1
    stt = manifest["sources"]["stt"]
    for name, expected in manifest["files"].items():
        if name == spec["runtime_file"]:
            continue
        destination = asset_path(root, name)
        if "bundled_file" in expected:
            status = copy_bundled(asset_path(ROOT, expected["bundled_file"]), destination, expected)
        else:
            filename = name.removeprefix("whisper-large-v3-turbo/")
            if filename == name:
                raise ValueError(f"No download source for {name}")
            status = download_file(model_url(stt["model_id"], stt["revision"], filename), destination, expected)
        counts[status] += 1
        print(f"ASSET: {status} {name}", file=sys.stderr, flush=True)
    verified = verify_assets(root, manifest)
    return {"status": "ready", "asset_root": str(root), "files": verified, **counts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--asset-root", type=Path, default=ROOT / "models")
    parser.add_argument("--cache-dir", type=Path, default=ROOT / ".cache/model-downloads")
    parser.add_argument("--conversion-deps", type=Path, default=ROOT / ".cache/conversion-deps")
    args = parser.parse_args()
    try:
        result = prepare(args.asset_root, cache_dir=args.cache_dir, deps_dir=args.conversion_deps)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception as error:
        print(f"MODEL_PREPARATION_FAILED: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
