"""Cache regressions using synthetic audio, a stub Whisper process and mocked Vertex HTTP."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from dataclasses import replace
import base64
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import wave

from long90_engine import EngineOptions, VertexConfig, call_gemini_chunk, run_long90_pipeline
from long90_guards_standalone import SegmentSlot
from run_long90 import ensure_16k_wav, main, run_local_whisper_v2


def write_wav(path, sample, rate=16000):
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", ""))
        wav.writeframes(sample.to_bytes(2, "little", signed=True) * rate)


def reply(text, segment_id=0):
    segments = [{"id": segment_id, "text": text}]
    part = {"text": json.dumps({"segments": segments})}
    return Mock(status_code=200, json=lambda: {
        "candidates": [{"finishReason": "STOP", "content": {"parts": [part]}}],
        "usageMetadata": {"promptTokenCount": 2000, "candidatesTokenCount": 100},
    })


class CacheTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.wav = self.root / "recording.wav"
        write_wav(self.wav, 1)
        self.cache = self.root / "gemini"
        self.cfg = VertexConfig("test-project")
        self.opts = EngineOptions()
        self.segs = [SegmentSlot(0, 1000, "local draft")]

    def request(self, cfg=None, **changes):
        kwargs = dict(cache_dir=self.cache, cache_key="recording_c00", wav_bytes=self.wav.read_bytes(),
                      ch_segs=self.segs, clip_start_ms=0, duration_ms=1000, ctx_before="",
                      ctx_after="", opts=self.opts, max_output_tokens=2560)
        kwargs.update(changes)
        return call_gemini_chunk(cfg or self.cfg, lambda *_: {}, **kwargs)

    @patch("run_long90.subprocess.run")
    def test_normalized_wav_follows_source_and_recovers_after_failure(self, ffmpeg):
        def convert(cmd, **kw):
            with wave.open(cmd[cmd.index("-i") + 1], "rb") as src:
                write_wav(Path(cmd[-1]), int.from_bytes(src.readframes(1), "little"))
            return subprocess.CompletedProcess(cmd, 0)

        ffmpeg.side_effect = convert
        write_wav(self.root / "input_16k.wav", 99)  # Old name-only cache
        write_wav(self.wav, 1, rate=8000)
        first = ensure_16k_wav(self.wav, self.root, sys.executable)
        self.assertEqual(ffmpeg.call_count, 1)
        self.assertEqual(ensure_16k_wav(self.wav, self.root, sys.executable), first)
        self.assertEqual(ffmpeg.call_count, 1)
        write_wav(self.wav, 2, rate=8000)
        ffmpeg.side_effect = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stderr="failed")
        with self.assertRaises(RuntimeError):
            ensure_16k_wav(self.wav, self.root, sys.executable)
        ffmpeg.side_effect = convert
        second = ensure_16k_wav(self.wav, self.root, sys.executable)
        self.assertNotEqual(first.read_bytes(), second.read_bytes())

    @patch("run_long90.subprocess.run")
    def test_whisper_keys_and_public_output(self, whisper):
        engine = self.root / "speech2text-v2"
        package = engine / "transcription_pipeline"
        package.mkdir(parents=True)
        (package / "runtime.py").write_text("version = 1")
        assets = engine / "models" / "whisper-large-v3-turbo"
        assets.mkdir(parents=True)
        model = assets / "model.safetensors"
        model.write_bytes(b"v1")
        out = self.root / "whisper_v2.json"
        out.write_text('{"segments":[]}')
        runs = 0
        def transcribe(cmd, **kw):
            nonlocal runs
            if "-c" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="runtime version")
            runs += 1
            path = Path(cmd[cmd.index("--output-path") + 1])
            self.assertFalse(path.exists())
            path.write_text(json.dumps({"segments": [], "run": runs}))
            return subprocess.CompletedProcess(cmd, 0)

        whisper.side_effect = transcribe
        def draft(**cfg):
            return run_local_whisper_v2(self.root, self.wav, out, cfg, cli_python=sys.executable,
                                        cli_asset_root=str(assets.parent), cli_ffmpeg_dir=None)["run"]

        self.assertEqual(draft(), 1)
        out.write_text("{")  # Public export is never the cache authority
        self.assertEqual(draft(), 1)
        self.assertEqual(json.loads(out.read_text())["run"], 1)
        write_wav(self.wav, 2)
        self.assertEqual(draft(), 2)
        self.assertEqual(draft(model_version="new"), 3)
        model.write_bytes(b"v2")
        self.assertEqual(draft(model_version="new"), 4)
        (package / "runtime.py").write_text("version = 2")
        self.assertEqual(draft(model_version="new"), 5)
        # A successful process that leaves a truncated document cannot poison a retry.
        def broken(cmd, **kw):
            if "-c" in cmd:
                return transcribe(cmd, **kw)
            Path(cmd[-1]).write_text("{")
            return subprocess.CompletedProcess(cmd, 0)

        whisper.side_effect = broken
        with self.assertRaises(ValueError):
            draft(model_version="retry")
        self.assertEqual(json.loads(out.read_text())["run"], 5)
        whisper.side_effect = transcribe
        self.assertEqual(draft(model_version="retry"), 6)

    @patch("httpx.Client.post")
    def test_gemini_keys_include_actual_request(self, post):
        post.return_value = reply("first")
        self.cache.mkdir()
        (self.cache / "recording_c00.json").write_text(json.dumps({
            "finish_reason": "STOP", "segments": [{"id": 0, "text": "legacy"}]}))
        self.assertEqual(self.request()["segments"][0]["text"], "first")
        self.request(cache_key="another_c01")
        self.assertEqual(post.call_count, 1)
        changes = [
            {"cfg": replace(self.cfg, model="different")}, {"cfg": replace(self.cfg, location="us-central1")},
            {"ctx_before": "before"}, {"ctx_after": "after"}, {"clip_start_ms": 1}, {"duration_ms": 999},
            {"ch_segs": [replace(self.segs[0], end_ms=999)]}, {"ch_segs": [replace(self.segs[0], local_text="new")]},
            {"max_output_tokens": 1000}, {"opts": replace(self.opts, temperature=0.5)},
        ]
        for i, change in enumerate(changes, start=2):
            with self.subTest(change=change):
                self.request(**change)
                self.assertEqual(post.call_count, i)
        with patch("long90_engine.SYSTEM_PROMPT_V2", "updated"):
            self.request()
        with patch("long90_engine.SEGMENTS_SCHEMA", {"type": "OBJECT"}):
            self.request()
        self.assertEqual(post.call_count, len(changes) + 3)

    @patch("httpx.Client.post")
    def test_empty_speech_is_never_a_success_cache_hit(self, post):
        from long90_cache import read_entry, write_entry

        post.side_effect = [reply("wrong slot", 0.5), reply(" "), reply("valid draft"), reply("corrected")]
        self.request()
        self.assertFalse(list(self.cache.glob("*.json")))
        self.request()
        self.assertFalse(list(self.cache.glob("*.json")))
        self.request()
        path, = self.cache.glob("*.json")
        old = read_entry(path)
        old["segments"][0]["text"] = ""
        write_entry(path, old)  # A valid checksum from an older guard policy.
        self.assertEqual(self.request()["segments"][0]["text"], "corrected")
        self.assertTrue(self.request()["cache_hit"])
        self.assertEqual(post.call_count, 4)

    @patch("httpx.Client.post")
    def test_rejected_and_corrupt_records_are_retried(self, post):
        post.side_effect = [reply("bad", 9), reply("valid"), reply("repaired"), reply("again")]
        self.request()
        self.assertFalse(list(self.cache.glob("*.json")))
        self.assertEqual(self.request()["segments"][0]["text"], "valid")
        path, = self.cache.glob("*.json")
        path.write_text("{", encoding="utf-8")
        self.assertEqual(self.request()["segments"][0]["text"], "repaired")
        record = json.loads(path.read_text(encoding="utf-8"))
        # A previously accepted cache must still pass today's semantic guards.
        with patch("long90_engine.validate_and_guard_segments_v3", return_value=(False, "updated_guard", None)):
            self.assertEqual(self.request()["segments"][0]["text"], "again")
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), record)

    @patch("httpx.Client.post")
    def test_concurrent_writers_publish_complete_response(self, post):
        barrier = threading.Barrier(2)
        def respond(*args, **kwargs):
            barrier.wait(timeout=10)
            return reply("concurrent")
        post.side_effect = respond
        with ThreadPoolExecutor(max_workers=2) as pool:
            records = list(pool.map(lambda _: self.request(), range(2)))
        self.assertEqual(records[0]["segments"], records[1]["segments"])
        self.assertEqual(self.request()["segments"], records[0]["segments"])
        self.assertEqual(post.call_count, 2)

    @patch("long90_engine.AdcHeaderFactory.__call__", return_value={})
    @patch("httpx.Client.post")
    def test_pipeline_same_name_new_audio_and_offline_replay(self, post, auth):
        def run():
            return run_long90_pipeline(run_id="recording", wav_path=self.wav, base_segs=self.segs,
                                       cfg=self.cfg, opts=self.opts, cache_dir=self.cache, log=lambda _: None)
        post.side_effect = [reply("first recording"), reply("second recording")]
        self.assertEqual(run()["segments"][0]["long90_text"], "first recording")
        write_wav(self.wav, 2)
        self.assertEqual(run()["segments"][0]["long90_text"], "second recording")
        auth.reset_mock()
        cached = run()
        self.assertEqual(cached["segments"][0]["long90_text"], "second recording")
        self.assertEqual(cached["summary"]["total_api_calls"], 0)
        self.assertEqual(cached["summary"]["cache_hits"], 1)
        self.assertEqual(cached["summary"]["krw_2026"], 0)
        self.assertEqual(cached["summary"]["unknown_usage_attempts"], 0)
        self.assertIsNone(cached["summary"]["lat_p50_p90_p95_max_s"])
        original, = cached["chunks"][0]["cached_original_requests"]
        attempt, = original["http_attempts"]
        self.assertEqual(attempt["prompt_tokens"], 2000)
        self.assertGreaterEqual(original["elapsed_ms"], 0)
        self.assertEqual(cached["summary"]["tokens_prompt_audio_text_out_thk"], [0] * 5)
        self.assertEqual(post.call_count, 2)
        auth.assert_not_called()

    @patch("long90_engine.AdcHeaderFactory.__call__", return_value={})
    @patch("httpx.Client.post")
    def test_cli_two_recordings_share_output_dir(self, post, auth):
        ffmpeg = shutil.which("ffmpeg", path=os.getenv("STTP_FFMPEG_DIR"))
        if not ffmpeg:
            self.skipTest("Set STTP_FFMPEG_DIR to exercise a real conversion")
        package = self.root / "speech2text-v2" / "transcription_pipeline"
        package.mkdir(parents=True)
        (package / "__init__.py").touch()
        (package / "cli.py").write_text(
            'import sys, wave, json\nfrom pathlib import Path\n'
            'with wave.open(sys.argv[sys.argv.index("--audio-path") + 1]) as wav:\n'
            '    sample = int.from_bytes(wav.readframes(1), "little", signed=True)\n'
            'text = "positive" if sample > 0 else "negative"\n'
            'Path(sys.argv[-1]).write_text(json.dumps({"segments": ['
            '{"start_ms": 0, "end_ms": 1000, "local_text": text}]}))\n',
            encoding="utf-8",
        )
        def echo(*args, **kw):
            parts = kw["json"]["contents"][0]["parts"]
            with wave.open(io.BytesIO(base64.b64decode(parts[0]["inlineData"]["data"]))) as wav:
                sample = int.from_bytes(wav.readframes(1), "little", signed=True)
            draft = json.loads(parts[1]["text"])["segments"][0]["draft"]
            self.assertEqual(draft, "positive" if sample > 0 else "negative")
            return reply(draft + " verified")

        post.side_effect = echo
        out = self.root / "output"
        args = ["--audio", str(self.wav), "--out-dir", str(out), "--whisper-python", sys.executable,
                "--asset-root", str(self.root / "models"), "--ffmpeg", ffmpeg, "--project-id", "test-project"]
        with patch("run_long90.find_repo_root", return_value=self.root), redirect_stdout(io.StringIO()):
            for sample, draft, calls in [(500, "positive", 1), (-500, "negative", 2), (500, "positive", 2)]:
                write_wav(self.wav, sample, rate=8000)
                self.assertEqual(main(args), 0)
                local = json.loads((out / "whisper_v2.json").read_text(encoding="utf-8"))
                self.assertEqual(local["segments"][0]["local_text"], draft)
                self.assertEqual((out / "long90_transcript.txt").read_text().strip(), draft + " verified")
                self.assertEqual(post.call_count, calls)
            report = json.loads((out / "long90_report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["summary"]["total_api_calls"], 0)


if __name__ == "__main__":
    unittest.main()
