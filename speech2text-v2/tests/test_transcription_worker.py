"""Persistent session, byte protocol and real subprocess/client failure tests."""

import io
import hashlib
import json
from pathlib import Path
import os
from queue import Queue
import subprocess
import sys
from types import SimpleNamespace
from threading import Thread
import unittest
from unittest.mock import patch

from test_transcription_pipeline import HAVE_AUDIO, OwnedDirectory
from transcription_pipeline.client import WorkerClient, WorkerConnectionError
from transcription_pipeline.contracts import Span, SttResult, Token, Word
from transcription_pipeline.errors import BatchOOM, FatalWorkerError, PipelineError
from transcription_pipeline.runner import PipelineSession
from transcription_pipeline.runtime import Cancellation, ROOT
from transcription_pipeline.worker import FrameReader, InputPump, MAX_REQUEST_BYTES, ProtocolError, parse_request, serve


def frame(audio="input.wav", output="result.json"):
    return (json.dumps({"audio_path": str(audio), "output_path": str(output)}, ensure_ascii=False) + "\n").encode("utf-8")


class ProtocolTests(unittest.TestCase):
    def test_interactive_console_is_rejected_before_a_reader_starts(self):
        with patch("transcription_pipeline.worker.os.isatty", return_value=True), self.assertRaises(ProtocolError) as raised:
            InputPump(0, Cancellation())
        self.assertEqual(raised.exception.code, "INVALID_TRANSPORT")

    def test_frames_survive_single_byte_utf8_chunks_and_crlf(self):
        data = frame("한글 경로.wav") + frame().replace(b"\n", b"\r\n")
        source = io.BytesIO(data)
        reader = FrameReader(lambda _: source.read(1))
        self.assertEqual(parse_request(reader.read_frame())["audio_path"], "한글 경로.wav")
        self.assertEqual(parse_request(reader.read_frame())["output_path"], "result.json")
        self.assertIsNone(reader.read_frame())

    def test_frame_limits_and_unterminated_eof(self):
        for data, limit, code in ((b"1234\n", 4, "REQUEST_TOO_LARGE"), (b"1234", 8, "INCOMPLETE_REQUEST")):
            with self.subTest(data=data), self.assertRaises(ProtocolError) as raised:
                FrameReader(io.BytesIO(data).read, limit=limit).read_frame()
            self.assertEqual(raised.exception.code, code)

    def test_reject_bad_request_without_guessing_paths(self):
        bad = [b"\n", b"not json\n", b"\xff\n", b"[]\n", b'{"audio_path":"a","audio_path":"b","output_path":"c"}\n',
               b'{"audio_path":"a","output_path":"c","language":"ko"}\n',
               b'{"audio_path":null,"output_path":"c"}\n', b'{"audio_path":"a","output_path":""}\n',
               b'{"audio_path":"\\ud800","output_path":"c"}\n', b'{"audio_path":"a\\u0000","output_path":"c"}\n',
               b'{"audio_path":NaN,"output_path":"c"}\n']
        for data in bad:
            with self.subTest(data=data), self.assertRaises(PipelineError) as raised:
                parse_request(data)
            self.assertEqual(raised.exception.code, "INVALID_REQUEST")

    def test_invalid_request_then_file_failure_then_success(self):
        class Session:
            poisoned = closed = False

            def __init__(self):
                self.calls = []

            def run(self, audio, output):
                self.calls.append(audio)
                if audio == "broken.wav":
                    raise PipelineError("INVALID_AUDIO", "broken")

            def finish_job(self):
                pass

            def close(self):
                self.closed = True

        session, output = Session(), io.BytesIO()
        data = b"bad json\n" + frame("broken.wav") + frame("valid.wav")
        code = serve(FrameReader(io.BytesIO(data).read), output, session, Cancellation())
        replies = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(code, 0)
        self.assertEqual([r.get("code", "OK") for r in replies], ["INVALID_REQUEST", "INVALID_AUDIO", "OK"])
        self.assertEqual(session.calls, ["broken.wav", "valid.wav"])
        self.assertTrue(session.closed)

    def test_fatal_model_error_stops_before_next_request(self):
        class Session:
            poisoned = False

            def __init__(self):
                self.calls = 0

            def run(self, *_):
                self.calls += 1
                raise FatalWorkerError("unsafe")

            def finish_job(self):
                pass

            def close(self):
                pass

        session, output = Session(), io.BytesIO()
        code = serve(FrameReader(io.BytesIO(frame() * 2).read), output, session, Cancellation())
        self.assertEqual(code, 1)
        self.assertEqual(session.calls, 1)
        self.assertEqual(json.loads(output.getvalue())["code"], "WORKER_FATAL")

    def test_framing_failure_is_worker_failure(self):
        class Session:
            def close(self):
                pass

        output = io.BytesIO()
        code = serve(FrameReader(io.BytesIO(b"{} without LF").read), output, Session(), Cancellation())
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output.getvalue())["code"], "INCOMPLETE_REQUEST")

    def test_precommit_cancel_and_idle_cancel(self):
        class Session:
            def close(self):
                pass

        cancellation, output = Cancellation(), io.BytesIO()
        cancellation.request()
        self.assertEqual(serve(FrameReader(io.BytesIO().read), output, Session(), cancellation), 1)
        self.assertEqual(output.getvalue(), b"")


@unittest.skipUnless(HAVE_AUDIO, "audio dependencies unavailable")
class SessionTests(OwnedDirectory):
    def setUp(self):
        super().setUp()
        import soundfile as sf

        def convert(source, workdir, cancellation):
            value = source.read_bytes()
            if value == b"broken":
                raise PipelineError("INVALID_AUDIO", "broken input")
            wav = workdir / "standard.wav"
            sf.write(wav, [0.0] * 3 if value == b"silence" else [0.1] * 3, 16000, subtype="FLOAT")
            return wav

        class Vad:
            def __init__(self, *_args, **_kwargs):
                self.calls = self.closes = 0

            def detect(self, wav):
                self.calls += 1
                values, _ = sf.read(wav)
                return [] if not values.any() else [Span(0, 3)]

            def close(self):
                self.closes += 1

        class Stt:
            def __init__(self, *_args, **_kwargs):
                self.calls = self.releases = self.closes = 0
                self.fail = None

            def decode_batch(self, wav, chunks):
                self.calls += 1
                if self.fail is not None:
                    error, self.fail = self.fail, None
                    raise error
                return [SttResult(c.segment_id, (Token(1, 0.2),), (Word(0, 3, "테스트", (0,), 0.2),)) for c in chunks]

            def release_failed_batch(self):
                self.releases += 1

            def close(self):
                self.closes += 1

        self.audio = self.directory / "voice.wav"
        self.audio.write_bytes(b"voice")
        self.patches = [patch("transcription_pipeline.runner.convert_audio", convert),
                        patch("transcription_pipeline.vad.PyannoteVad", side_effect=Vad),
                        patch("transcription_pipeline.stt.WhisperStt", side_effect=Stt)]
        self.convert_patch, self.vad_factory, self.stt_factory = [p.start() for p in self.patches]
        for p in self.patches:
            self.addCleanup(p.stop)
        self.session = PipelineSession(log=lambda _: None)
        self.addCleanup(self.session.close)

    def execute(self, source, name):
        try:
            return self.session.run(source, self.directory / name)
        finally:
            self.session.finish_job()

    def test_models_reused_across_success_error_silence_success(self):
        self.execute(self.audio, "first.json")
        vad, stt = self.session.vad, self.session.stt
        broken, silence = self.directory / "broken.wav", self.directory / "silence.wav"
        broken.write_bytes(b"broken")
        silence.write_bytes(b"silence")
        with self.assertRaises(PipelineError):
            self.execute(broken, "failed.json")
        self.execute(silence, "silence.json")
        self.execute(self.audio, "second.json")
        self.assertEqual(self.vad_factory.call_count, 1)
        self.assertEqual(self.stt_factory.call_count, 1)
        self.assertIs(self.session.vad, vad)
        self.assertIs(self.session.stt, stt)
        self.assertEqual((vad.calls, stt.calls), (3, 2))
        self.assertEqual(stt.closes, 0)
        self.assertFalse((self.directory / "failed.json").exists())
        self.assertEqual(json.loads((self.directory / "silence.json").read_text()), {"vad_regions": [], "segments": []})
        self.assertEqual((self.directory / "first.json").read_bytes(), (self.directory / "second.json").read_bytes())
        self.assertEqual(list(self.directory.glob(".stt-work-*")), [])
        self.session.close()
        self.session.close()
        self.assertEqual((vad.closes, stt.closes), (1, 1))

    def test_output_keeps_vad_before_chunk_padding(self):
        self.session.vad = SimpleNamespace(detect=lambda _: [Span(1, 2)])
        self.execute(self.audio, "unpadded-vad.json")
        result = json.loads((self.directory / "unpadded-vad.json").read_text(encoding="utf-8"))
        self.assertEqual(result["vad_regions"], [{"start_sec": 1 / 16000, "end_sec": 2 / 16000}])
        self.assertEqual(result["segments"][0]["words"][0]["start_sec"], 0)
        self.assertEqual(result["segments"][0]["words"][0]["end_sec"], 3 / 16000)

    def test_silence_and_preflight_errors_do_not_load_whisper(self):
        silence = self.directory / "silence.wav"
        silence.write_bytes(b"silence")
        self.execute(silence, "silence.json")
        with self.assertRaises(PipelineError):
            self.execute(self.audio, "silence.json")
        self.assertEqual(self.stt_factory.call_count, 0)

    def test_exhausted_oom_does_not_lose_model_or_poison_next_file(self):
        self.execute(self.audio, "warmup.json")
        stt = self.session.stt
        stt.fail = BatchOOM()
        with self.assertRaises(BatchOOM):
            self.execute(self.audio, "oom.json")
        self.assertFalse(self.session.poisoned)
        self.execute(self.audio, "after-oom.json")
        self.assertIs(self.session.stt, stt)
        self.assertFalse((self.directory / "oom.json").exists())

    def test_unsafe_error_invalidates_session_and_keeps_output_absent(self):
        self.execute(self.audio, "warmup.json")
        releases = self.session.stt.releases
        self.session.stt.fail = RuntimeError("device-side assert triggered")
        with self.assertRaises(FatalWorkerError):
            self.execute(self.audio, "fatal.json")
        with self.assertRaises(FatalWorkerError):
            self.execute(self.audio, "never.json")
        self.assertFalse((self.directory / "fatal.json").exists())
        self.assertFalse((self.directory / "never.json").exists())
        self.assertEqual(self.session.stt.releases, releases)

    def test_cleanup_failure_after_commit_keeps_success_and_stops_reuse(self):
        self.execute(self.audio, "warmup.json")
        with patch.object(self.session.stt, "release_failed_batch", side_effect=RuntimeError("bad context")):
            output = self.execute(self.audio, "committed.json")
        self.assertTrue(output.exists())
        self.assertTrue(self.session.poisoned)


class WorkerProcessTests(OwnedDirectory):
    def setUp(self):
        super().setUp()
        self.command = [sys.executable, "-X", "utf8", str(ROOT / "tests/worker_stub.py")]
        self.logs = []

    def source(self, name="voice"):
        path = self.directory / f"{name}.wav"
        path.write_bytes(b"test source")
        return path

    def test_default_entry_is_worker_and_eof_is_normal_exit(self):
        result = subprocess.run([sys.executable, "-m", "transcription_pipeline"], cwd=ROOT,
                                input=b"", capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")

    def test_client_reuses_one_process_and_drains_python_and_native_logs(self):
        with WorkerClient(command=self.command, log=self.logs.append) as client:
            pid = client.process.pid
            output = self.directory / "한글 결과.json"
            self.assertEqual(client.transcribe(self.source(), output, timeout=10), {"ok": True})
            self.assertEqual(client.transcribe(self.source(), output, timeout=10)["code"], "OUTPUT_EXISTS")
            self.assertEqual(client.transcribe(self.source("broken"), self.directory / "bad.json", timeout=10)["code"], "INVALID_AUDIO")
            self.assertEqual(client.transcribe(self.source(), self.directory / "next.json", timeout=10), {"ok": True})
            self.assertEqual(client.process.pid, pid)
        self.assertEqual(client.process.returncode, 0)  # File errors are not worker errors.
        logs = "".join(self.logs)
        self.assertIn("PYTHON_LOG: 워커 시작", logs)
        self.assertIn("NATIVE_LOG: startup", logs)
        self.assertIn("NATIVE_LOG: processing", logs)
        if os.name == "nt":
            self.assertIn("WIN32_LOG: startup", logs)

    def test_raw_fragmented_invalid_request_then_success_and_active_eof(self):
        source, output = self.source("slow"), self.directory / "finished.json"
        process = subprocess.Popen(self.command, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        logs = []
        drain = Thread(target=lambda: logs.append(process.stderr.read()), daemon=True)
        drain.start()
        try:
            process.stdin.write(b"bad json\n")
            process.stdin.flush()
            self.assertEqual(json.loads(process.stdout.readline())["code"], "INVALID_REQUEST")
            data = frame(source, output)
            for byte in data:
                process.stdin.write(bytes([byte]))
                process.stdin.flush()
            process.stdin.close()  # EOF while the accepted slow job is running.
            self.assertEqual(json.loads(process.stdout.readline()), {"ok": True})
            self.assertEqual(process.wait(timeout=10), 0)
            self.assertEqual(process.stdout.read(), b"")
            self.assertTrue(output.exists())
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
            drain.join(timeout=5)
            process.stdout.close()
            process.stderr.close()

    def test_fatal_response_stops_worker_and_client_cannot_reuse_it(self):
        with WorkerClient(command=self.command, log=self.logs.append) as client:
            result = client.transcribe(self.source("fatal"), self.directory / "fatal.json", timeout=10)
            self.assertEqual(result["code"], "WORKER_FATAL")
            self.assertEqual(client.process.returncode, 1)
            with self.assertRaises(WorkerConnectionError):
                client.transcribe(self.source(), self.directory / "next.json", timeout=10)

    @unittest.skipUnless(HAVE_AUDIO, "NumPy unavailable")
    def test_extension_import_while_pipe_is_idle_does_not_deadlock(self):
        with WorkerClient(command=self.command, log=self.logs.append) as client:
            self.assertEqual(client.transcribe(self.source("extension"), self.directory / "extension.json", timeout=15), {"ok": True})

    def test_large_native_log_does_not_block_response_even_if_log_sink_fails(self):
        def failing_log(_):
            raise OSError("closed log sink")
        with WorkerClient(command=self.command, log=failing_log) as client:
            self.assertEqual(client.transcribe(self.source("noisy"), self.directory / "noisy.json", timeout=10), {"ok": True})

    def test_lost_acknowledgement_preserves_committed_file(self):
        output = self.directory / "committed.json"
        with WorkerClient(command=self.command, log=self.logs.append) as client:
            with self.assertRaisesRegex(WorkerConnectionError, "outcome is unknown"):
                client.transcribe(self.source("lost_ack"), output, timeout=10)
        self.assertEqual(json.loads(output.read_text()), {"vad_regions": [], "segments": []})

    def test_timeout_closes_connection_without_automatic_retry(self):
        output = self.directory / "not-published.json"
        with WorkerClient(command=self.command, log=self.logs.append) as client:
            with self.assertRaisesRegex(WorkerConnectionError, "outcome is unknown"):
                client.transcribe(self.source("slow"), output, timeout=0.1)
        self.assertFalse(output.exists())

    def test_oversized_frame_is_rejected_and_process_exits(self):
        process = subprocess.run(self.command, cwd=ROOT, input=b" " * MAX_REQUEST_BYTES,
                                 capture_output=True, timeout=15)
        self.assertEqual(process.returncode, 1)
        self.assertEqual(json.loads(process.stdout)["code"], "REQUEST_TOO_LARGE")


class ModelInitializationTests(OwnedDirectory):
    def test_whisper_failed_load_is_not_cached_as_initialized(self):
        from dataclasses import replace
        from transcription_pipeline import stt
        from transcription_pipeline.runtime import Settings

        class Model:
            def to(self, _):
                return self

            def eval(self):
                return self

        models = [Model(), Model()]
        factory = SimpleNamespace(from_pretrained=lambda *_a, **_k: models.pop(0))
        processor = SimpleNamespace(from_pretrained=lambda *_a, **_k: SimpleNamespace(tokenizer=None))
        torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False), float32="float32",
                                set_num_threads=lambda _: None, manual_seed=lambda _: None)
        transformers = SimpleNamespace(WhisperForConditionalGeneration=factory, WhisperProcessor=processor)
        adapter = stt.WhisperStt(replace(Settings(), whisper_model=self.directory))
        with patch.dict(sys.modules, {"torch": torch, "transformers": transformers}), patch.object(stt, "version", return_value="5.17.0"), \
                patch.object(stt, "token_bytes", side_effect=[ValueError("broken tokenizer"), [b"x"]]):
            with self.assertRaises(ValueError):
                adapter._load()
            self.assertIsNone(adapter.model)
            self.assertIsNone(adapter.processor)
            adapter._load()
            self.assertIsNotNone(adapter.model)
            self.assertEqual(adapter.pieces, [b"x"])

    def test_vad_failed_load_does_not_cache_a_broken_model(self):
        from transcription_pipeline import vad
        model = self.directory / "model.pt"
        model.write_bytes(b"test model")
        class Model:
            def cpu(self): return self
            def float(self): return self
            def eval(self): return self
            def requires_grad_(self, value): return self
            def load_state_dict(self, state, strict):
                self.state, self.strict = state, strict
        loaded = Model()
        outcomes = [RuntimeError("incompatible state"), loaded]
        def factory():
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        torch = SimpleNamespace(set_num_threads=lambda _: None, load=lambda *a, **kw: {"weights": "pinned"})
        adapter = vad.PyannoteVad(model)
        with patch.dict(sys.modules, {"torch": torch, "transcription_pipeline.vad_model": SimpleNamespace(Segmentation=factory)}), \
                patch.object(vad, "PYANNOTE_SHA256", hashlib.sha256(model.read_bytes()).hexdigest()):
            with self.assertRaises(PipelineError) as raised:
                adapter._load()
            self.assertEqual(raised.exception.code, "VAD_LOAD_FAILED")
            self.assertIsNone(adapter.model)
            adapter._load()
            self.assertIs(adapter.model, loaded)
            self.assertTrue(loaded.strict)
            self.assertEqual(adapter.window, 160000)
            adapter.close()
            self.assertIsNone(adapter.model)

    def test_vad_missing_or_wrong_model_is_rejected_before_torch_import(self):
        from transcription_pipeline.vad import PyannoteVad
        path = self.directory / "wrong.pt"
        adapter = PyannoteVad(path)
        with self.assertRaises(PipelineError) as raised:
            adapter._load()
        self.assertEqual(raised.exception.code, "MODEL_MISSING")
        path.write_bytes(b"wrong model")
        with self.assertRaises(PipelineError) as raised:
            adapter._load()
        self.assertEqual(raised.exception.code, "MODEL_MISMATCH")
        self.assertIsNone(adapter.model)


if __name__ == "__main__":
    unittest.main()
