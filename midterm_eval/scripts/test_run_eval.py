"""모델 없이 연속 클립의 교정 용어 격리와 채점 용어 보존을 검증."""
import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_eval
import correction


class GlossaryIsolationTest(unittest.TestCase):
    def test_label_terms_never_become_next_clip_correction_input(self):
        for supplied_glossary in (False, True):
            with self.subTest(glossary=supplied_glossary), tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
                directory = Path(tmp)
                manifest = directory / "samples.csv"
                with manifest.open("w", encoding="utf-8", newline="") as file:
                    writer = csv.DictWriter(file, fieldnames=["id", "path", "terms", "ref_norm", "ref_raw"])
                    writer.writeheader()
                    for index in range(2):
                        writer.writerow(dict(id=f"c{index}", path=f"c{index}.wav", terms=f"label{index}",
                                             ref_norm="시험", ref_raw="시험"))
                glossary = directory / "glossary.txt"
                glossary.write_text("# comment\nprovided\n", encoding="utf-8")
                output = directory / "raw.jsonl"
                argv = ["run_eval.py", "--manifest", str(manifest), "--out", str(output)]
                if supplied_glossary:
                    argv += ["--glossary", str(glossary)]
                doc = dict(metadata=dict(model="fake", duration_seconds=1), segments=[
                    dict(id=0, start=0, end=1, text="시험", nll=1, low_confidence=True)])
                stt = SimpleNamespace(torch=SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False)),
                                      transcribe=Mock(return_value=doc))
                monitor = Mock()
                monitor.take.return_value = {}
                seen = []
                def correct(text, before, after, terms):
                    seen.append(list(terms))
                    return text
                with patch.object(sys, "argv", argv), patch.object(run_eval, "Stt", return_value=stt), \
                     patch.object(run_eval, "Monitor", return_value=monitor), \
                     patch.object(run_eval, "environment", return_value={"review_rule": "fake"}), \
                     patch.object(correction, "warmup"), patch.object(correction, "correct", side_effect=correct), \
                     patch.object(run_eval, "print"):
                    run_eval.main()
                self.assertEqual(seen, [["provided"] if supplied_glossary else []] * 2)
                records = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
                self.assertEqual([row["terms"] for row in records], [["label0"], ["label1"]])


if __name__ == "__main__":
    unittest.main()
