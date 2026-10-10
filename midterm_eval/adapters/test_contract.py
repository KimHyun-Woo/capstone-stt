"""어댑터 형식 테스트. 모델 없이 돈다.

    python -m unittest midterm_eval/adapters/test_contract.py
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
import contract  # noqa: E402

# speech2text/README.md의 출력 형식을 따른 가짜 STT 결과 (실제 모델 출력 아님)
STT_DOC = {
    "metadata": {"model": "openai/whisper-large-v3-turbo", "language": "ko", "sample_rate": 16000,
                 "duration_seconds": 12.0, "max_segment_seconds": 15, "word_top_n": 1},
    "text": "오늘은 메모리 소자를 다룹니다. 패팻 소자의 특성을 설명합니다. 이 소자를 측정합니다.",
    "segments": [
        {"id": 0, "start": 0.0, "end": 4.0, "text": "오늘은 메모리 소자를 다룹니다.", "nll": 0.2, "low_confidence": False, "words": []},
        {"id": 1, "start": 4.0, "end": 8.0, "text": "패팻 소자의 특성을 설명합니다.", "nll": 0.9, "low_confidence": True, "words": []},
        {"id": 2, "start": 8.0, "end": 12.0, "text": "이 소자를 측정합니다.", "nll": 0.4, "low_confidence": True, "words": []},
        {"id": 3, "start": 12.0, "end": 12.0004, "text": "", "nll": None, "low_confidence": False, "words": []},
    ],
}


class ContractTest(unittest.TestCase):
    def setUp(self):
        self.tr = contract.to_transcribe_response(STT_DOC, "tr-1", "req-1")

    def test_transcribe_matches_team_contract_fields(self):
        example = json.loads((ROOT / "docs/integration/integration-examples/02-b-transcribe-response.json").read_text("utf-8"))
        self.assertEqual(set(self.tr), set(example))
        self.assertEqual(set(self.tr["payload"]["segments"][0]), set(example["payload"]["segments"][0]))
        segs = self.tr["payload"]["segments"]
        self.assertEqual([s["segment_id"] for s in segs], ["s-0", "s-1", "s-2", "s-3"])
        self.assertEqual((segs[1]["start_ms"], segs[1]["end_ms"]), (4000, 8000))
        self.assertTrue(all(s["end_ms"] > s["start_ms"] for s in segs))
        self.assertEqual([s["review"]["required"] for s in segs], [False, True, True, False])
        self.assertIsNone(segs[3]["confidence"])
        self.assertEqual(segs[1]["confidence"], {"value": 0.9, "kind": contract.CONFIDENCE_KIND})

    def test_threshold_override(self):
        tr = contract.to_transcribe_response(STT_DOC, "tr-1", nll_threshold=0.5)
        self.assertEqual([s["review"]["required"] for s in tr["payload"]["segments"]], [False, True, False, False])

    def test_app_request_and_v1_conversion(self):
        app = contract.build_app_correct_request(self.tr, ["FeFET"])
        example = json.loads((ROOT / "docs/integration/integration-examples/03-c-correct-request.json").read_text("utf-8"))
        if "targets" in example["payload"]:  # app 브랜치 병합 후의 계약 예시와 같은 모양인지
            self.assertEqual(set(app["payload"]), set(example["payload"]))
            self.assertEqual(set(app["payload"]["targets"][0]), set(example["payload"]["targets"][0]))
        self.assertEqual([t["segment"]["segment_id"] for t in app["payload"]["targets"]], ["s-1", "s-2"])
        self.assertEqual(app["payload"]["targets"][1]["context_after"][0]["segment_id"], "s-3")
        v1, terms = contract.correct_request_v2_to_v1(app)
        self.assertEqual(terms, ["FeFET"])
        seg = v1["payload"]["segments"][0]
        self.assertEqual(seg["context_before"], "오늘은 메모리 소자를 다룹니다.")
        self.assertEqual(seg["context_after"], "이 소자를 측정합니다.")
        self.assertIsNone(v1["payload"]["segments"][1]["context_after"])  # 빈 텍스트 이웃 → None

    def test_v1_request_is_accepted_by_correction_main(self):
        sys.path.insert(0, str(ROOT / "correction"))
        try:
            import main as correction_main
        except ImportError as e:  # openai 미설치 환경
            self.skipTest(str(e))
        v1, _ = contract.correct_request_v2_to_v1(contract.build_app_correct_request(self.tr))
        seen = []
        fake = lambda text, before, after, terms: seen.append((before, after)) or text.replace("패팻", "FeFET")
        r = correction_main.handle(v1, [], fake)
        self.assertEqual(r["status"], "success")
        self.assertEqual([o["status"] for o in r["payload"]["outcomes"]], ["corrected", "unchanged"])
        self.assertEqual(seen[0], ("오늘은 메모리 소자를 다룹니다.", "이 소자를 측정합니다."))
        cands, sels = contract.auto_selections(r)
        merged = contract.merge(self.tr["payload"]["segments"], cands, sels, "tr-1")
        self.assertEqual(merged["payload"]["text"],
                         "오늘은 메모리 소자를 다룹니다. FeFET 소자의 특성을 설명합니다. 이 소자를 측정합니다.")

    def test_merge_ignores_candidates_without_selection(self):
        segs = self.tr["payload"]["segments"]
        cand = [{"candidate_id": "c1", "segment_id": "s-1", "text": "X", "source": "local_llm", "model_version": "m"}]
        self.assertNotIn("X", contract.merge(segs, cand, [], "tr-1")["payload"]["text"])
        with self.assertRaises(ValueError):
            contract.merge(segs, cand, [{"segment_id": "s-2", "candidate_id": "c1", "origin": "automatic"}], "tr-1")


if __name__ == "__main__":
    unittest.main()
