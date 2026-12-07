"""Host bootstrap paths must work without changing the request protocol."""
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from transcription_pipeline import audio
from transcription_pipeline.errors import PipelineError
from transcription_pipeline.runtime import ROOT, Settings


class BootstrapTests(unittest.TestCase):
    def test_asset_location_is_evaluated_for_each_session(self):
        asset = ROOT / ".cache/한글 asset path/models"
        with patch.dict(os.environ, {"STTP_ASSET_ROOT": str(asset)}):
            settings = Settings()
        self.assertEqual(settings.pyannote_model, asset.resolve() / "pyannote-segmentation-3.0/model.pt")
        self.assertEqual(settings.whisper_model, asset.resolve() / "whisper-large-v3-turbo")
        with patch.dict(os.environ, {"STTP_ASSET_ROOT": ""}):
            self.assertEqual(Settings().pyannote_model, ROOT / "models/pyannote-segmentation-3.0/model.pt")

    def test_explicit_missing_tools_do_not_fall_back_to_host_path(self):
        missing = ROOT / ".cache/nonexistent-ffmpeg-directory"
        self.assertFalse(missing.exists())
        with patch.dict(os.environ, {"STTP_FFMPEG_DIR": str(missing)}), patch.object(audio, "run_process") as process:
            with self.assertRaises(PipelineError) as raised:
                audio.convert_audio(Path("input.wav"), ROOT)
        self.assertEqual(raised.exception.code, "TOOL_MISSING")
        process.assert_not_called()


if __name__ == "__main__":
    unittest.main()
