"""b_worker.py가 앱 계약(docs/integration/integration-examples)대로 응답하는지 확인. 모델 없이 돈다.

    python -m unittest midterm_eval/adapters/test_b_worker.py
"""
import copy
import json
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
EXAMPLES = ROOT / "docs" / "integration" / "integration-examples"
sys.path.insert(0, str(HERE))
import b_worker  # noqa: E402

load = lambda name: json.loads((EXAMPLES / name).read_text(encoding="utf-8"))

# speech2text 출력 형식의 가짜 결과 (실제 모델 출력 아님)
FAKE_DOC = {
    "metadata": {"model": "fake", "language": "ko", "sample_rate": 16000, "duration_seconds": 8.0, "max_segment_seconds": 15, "word_top_n": 1},
    "text": "패팻 소자 측정",
    "segments": [
        {"id": 0, "start": 0.0, "end": 4.0, "text": "패팻 소자", "nll": 0.9, "low_confidence": True, "words": []},
        {"id": 1, "start": 4.0, "end": 8.0, "text": "측정", "nll": 0.1, "low_confidence": False, "words": []},
    ],
}


class BWorkerTest(unittest.TestCase):
    def test_transcribe_matches_contract(self):
        req = load("01-b-transcribe-request.json")
        seen = []
        r = b_worker.handle(req, lambda path, lang: seen.append((path, lang)) or FAKE_DOC)
        self.assertEqual(seen, [(req["payload"]["audio_path"], "ko")])
        example = load("02-b-transcribe-response.json")
        self.assertEqual(set(r), set(example))
        for k in ("schema_version", "request_id", "transcript_id", "operation"):
            self.assertEqual(r[k], req[k])
        self.assertEqual(r["status"], "success")
        segs = r["payload"]["segments"]
        self.assertEqual(set(segs[0]), set(example["payload"]["segments"][0]))
        self.assertEqual([(s["segment_id"], s["start_ms"], s["end_ms"], s["review"]["required"]) for s in segs],
                         [("s-0", 0, 4000, True), ("s-1", 4000, 8000, False)])

    def test_merge_matches_examples_05_06_and_07_08(self):
        for req_name, res_name in (("05-b-merge-request.json", "06-b-merge-response.json"),
                                   ("07-b-merge-original-request.json", "08-b-merge-original-response.json")):
            with self.subTest(req_name):
                req, example = load(req_name), load(res_name)
                r = b_worker.handle(req, None)
                self.assertEqual(r["status"], "success")
                self.assertEqual(r["request_id"], req["request_id"])
                self.assertEqual(r["payload"], example["payload"])

    def test_errors_are_structured_with_retryable(self):
        req = load("01-b-transcribe-request.json")

        def raise_(exc):
            def f(*_):
                raise exc
            return f
        cases = [(ValueError("bad wav"), "AUDIO_UNREADABLE", False), (OSError("no model"), "MODEL_UNAVAILABLE", True),
                 (RuntimeError("boom"), "TRANSCRIBE_FAILED", True)]
        for exc, code, retry in cases:
            r = b_worker.handle(req, raise_(exc))
            self.assertEqual((r["status"], r["error"]["code"], r["error"]["retryable"]), ("error", code, retry))
            self.assertNotIn("payload", r)
        bad = copy.deepcopy(req)
        bad["operation"] = "correct"
        self.assertEqual(b_worker.handle(bad, None)["error"]["code"], "INVALID_REQUEST")
        bad_merge = copy.deepcopy(load("05-b-merge-request.json"))
        bad_merge["payload"]["selections"][0]["candidate_id"] = "없는-후보"
        self.assertEqual(b_worker.handle(bad_merge, None)["error"]["code"], "INVALID_REQUEST")

    def test_process_stdin_stdout(self):
        """실제 프로세스: stdout에 JSON 하나, 종료 코드 0 (merge는 모델 없이 동작)."""
        req = (EXAMPLES / "05-b-merge-request.json").read_bytes()
        p = subprocess.run([sys.executable, str(HERE / "b_worker.py")], input=b"\xef\xbb\xbf" + req, capture_output=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr.decode("utf-8", "replace"))
        self.assertEqual(json.loads(p.stdout.decode("utf-8"))["payload"], load("06-b-merge-response.json")["payload"])
        p = subprocess.run([sys.executable, str(HERE / "b_worker.py")], input=b"{broken", capture_output=True, timeout=60)
        self.assertEqual((p.returncode, json.loads(p.stdout.decode("utf-8"))["error"]["code"]), (0, "INVALID_REQUEST"))


if __name__ == "__main__":
    unittest.main()
