"""Setup failure and integrity checks; no network or model weights required."""
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import urllib.error

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from assets_common import asset_path, publish, verify_file
from convert_vad import convert
from download_models import copy_bundled, download_file, model_url
from verify_assets import verify_assets


def expected(data):
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


class PreparationTests(unittest.TestCase):
    def setUp(self):
        cache = ROOT / ".cache"
        cache.mkdir(exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(prefix="model-setup-test-", dir=cache)
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def test_download_publishes_verified_bytes_and_reuses_without_network(self):
        path = self.root / "model.pt"
        data = b"model bytes"
        opener = Mock(side_effect=lambda *a, **kw: io.BytesIO(data))
        self.assertEqual(download_file("https://example.org/model", path, expected(data), opener=opener), "downloaded")
        self.assertEqual(path.read_bytes(), data)
        self.assertEqual(download_file("https://example.org/model", path, expected(data), opener=opener), "reused")
        self.assertEqual(opener.call_count, 1)
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_wrong_hash_never_publishes(self):
        path = self.root / "model.pt"
        with self.assertRaises(ValueError):
            download_file("https://example.org/model", path, expected(b"right"), opener=lambda *a, **kw: io.BytesIO(b"wrong"))
        self.assertFalse(path.exists())
        self.assertEqual(list(self.root.iterdir()), [])

    def test_oversized_download_is_rejected_before_publication(self):
        path = self.root / "model.pt"
        with self.assertRaisesRegex(ValueError, "exceeds pinned size"):
            download_file("https://example.org/model", path, expected(b"123"), opener=lambda *a, **kw: io.BytesIO(b"1234"))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_corrupt_existing_file_is_preserved_without_network(self):
        path = self.root / "model.pt"
        path.write_bytes(b"bad!")
        opener = Mock()
        with self.assertRaises(ValueError):
            download_file("https://example.org/model", path, expected(b"good"), opener=opener)
        self.assertEqual(path.read_bytes(), b"bad!")
        opener.assert_not_called()

    def test_connection_retry_is_bounded_and_success_is_verified(self):
        path = self.root / "model.pt"
        opener = Mock(side_effect=[urllib.error.URLError("offline"), io.BytesIO(b"data")])
        with patch("download_models.time.sleep"):
            self.assertEqual(download_file("https://example.org/model", path, expected(b"data"), opener=opener), "downloaded")
        self.assertEqual(opener.call_count, 2)

    def test_interrupted_stream_leaves_no_partial_output(self):
        class Interrupted(io.BytesIO):
            def read(self, size=-1):
                if self.tell():
                    raise TimeoutError("interrupted")
                return super().read(2)
        path = self.root / "model.pt"
        with self.assertRaises(TimeoutError):
            download_file("https://example.org/model", path, expected(b"data"), opener=lambda *a, **kw: Interrupted(b"data"), attempts=1)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_atomic_publication_does_not_replace_conflicting_output(self):
        source, destination = self.root / "temporary", self.root / "existing"
        source.write_bytes(b"good")
        destination.write_bytes(b"bad!")
        with self.assertRaises(ValueError):
            publish(source, destination, expected(b"good"))
        self.assertEqual(destination.read_bytes(), b"bad!")

    def test_copy_bundled_license_is_verified_and_idempotent(self):
        source, destination = self.root / "LICENSE", self.root / "assets/LICENSE"
        source.write_bytes(b"license text\n")
        self.assertEqual(copy_bundled(source, destination, expected(source.read_bytes())), "bundled")
        self.assertEqual(copy_bundled(source, destination, expected(source.read_bytes())), "reused")

    def test_license_newlines_support_existing_windows_assets(self):
        path = self.root / "LICENSE"
        path.write_bytes(b"license\r\nnotice\r\n")
        spec = {**expected(b"license\nnotice\n"), "text_newlines": "lf"}
        verify_file(path, spec)
        path.write_bytes(b"changed\r\nnotice\r\n")
        with self.assertRaises(ValueError):
            verify_file(path, spec)

    def test_manifest_paths_cannot_escape_asset_root(self):
        for name in ("../file", "/file", "C:/file", "folder\\file"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                asset_path(self.root, name)

    def test_full_commit_revision_is_required(self):
        with self.assertRaises(ValueError):
            model_url("org/model", "main", "model.onnx")
        self.assertIn("/resolve/" + "a" * 40 + "/", model_url("org/model", "a" * 40, "model.onnx"))

    def test_wrong_onnx_is_rejected_before_optional_imports(self):
        source = self.root / "model.onnx"
        source.write_bytes(b"bad")
        manifest = {"sources": {"vad": {"runtime_file": "model.pt", "onnx_bytes": 3, "onnx_sha256": "0" * 64}}, "files": {"model.pt": expected(b"output")}}
        with self.assertRaises(ValueError):
            convert(source, self.root / "model.pt", manifest)
        self.assertFalse((self.root / "model.pt").exists())

    def test_checked_in_license_hashes_and_asset_verifier(self):
        manifest = json.loads((ROOT / "assets-manifest.json").read_text(encoding="utf-8"))
        for entry in manifest["files"].values():
            if "bundled_file" in entry:
                verify_file(ROOT / entry["bundled_file"], entry)
        path = self.root / "good"
        path.write_bytes(b"data")
        self.assertEqual(verify_assets(self.root, {"files": {"good": expected(b"data")}}), 1)


if __name__ == "__main__":
    unittest.main()
