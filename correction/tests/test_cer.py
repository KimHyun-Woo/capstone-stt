"""CER 계산과 세 조건 비교 로직 확인 (올라마 없이 돌아간다)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cer import cer, edit_distance, normalize  # noqa: E402
from evaluate import correct_all, evaluate  # noqa: E402


class CerTest(unittest.TestCase):
    def test_edit_distance(self):
        self.assertEqual(edit_distance("", ""), 0)
        self.assertEqual(edit_distance("abc", "abc"), 0)
        self.assertEqual(edit_distance("abc", "abd"), 1)   # 바꾸기
        self.assertEqual(edit_distance("abc", "ab"), 1)    # 빼기
        self.assertEqual(edit_distance("ab", "abc"), 1)    # 넣기
        self.assertEqual(edit_distance("kitten", "sitting"), 3)

    def test_ignores_spaces_and_punct_by_default(self):
        self.assertEqual(normalize("비 휘발성, 메모리."), "비휘발성메모리")
        self.assertEqual(cer("비휘발성 메모리입니다.", "비 휘발성메모리입니다"), 0)
        self.assertEqual(normalize("a  b.", keep_spaces=True, keep_punct=True), "a b.")

    def test_korean_example(self):
        # 정답 "FeFET소자" 7글자, STT "패팻소자" → Fe,F,E,T 대신 패,팻: 바꾸기 2 + 빼기 3 = 5
        self.assertAlmostEqual(cer("FeFET 소자", "패팻 소자"), 5 / 7)

    def test_empty_reference_rejected(self):
        with self.assertRaises(ValueError):
            cer(" . ", "x")


SEGMENTS = [
    {"segment_id": "s-1", "start_ms": 0, "end_ms": 1, "original_text": "패팻 소자입니다.", "review": {"required": True}},
    {"segment_id": "s-2", "start_ms": 1, "end_ms": 2, "original_text": "구조를 봅니다.", "review": {"required": False}},
    {"segment_id": "s-3", "start_ms": 2, "end_ms": 3, "original_text": "강유 전체입니다.", "review": {"required": True}},
]


def fake_correct(text, before, after, terms):
    """용어 목록이 있을 때만 고치는 가짜 교정기."""
    if not terms:
        return text
    return text.replace("패팻", "FeFET").replace("강유 전체", "강유전체")


class EvaluateTest(unittest.TestCase):
    def test_only_review_segments_with_context(self):
        calls = []
        correct_all(SEGMENTS, ["t"], lambda *a: calls.append(a) or a[0])
        self.assertEqual(calls, [("패팻 소자입니다.", None, "구조를 봅니다.", ["t"]),
                                 ("강유 전체입니다.", "구조를 봅니다.", None, ["t"])])

    def test_failure_keeps_original(self):
        def boom(*_):
            raise RuntimeError("x")
        texts, changes = correct_all(SEGMENTS, [], boom)
        self.assertEqual(texts, [s["original_text"] for s in SEGMENTS])
        self.assertEqual(changes, [])

    def test_three_conditions(self):
        ref = "FeFET 소자입니다. 구조를 봅니다. 강유전체입니다."
        result = evaluate(ref, SEGMENTS, ["FeFET", "강유전체"], fake_correct)
        (n1, stt, _), (n2, plain, _), (n3, terms, changes) = result["rows"]
        self.assertEqual((result["segments"], result["review"]), (3, 2))
        self.assertGreater(stt, 0)
        self.assertEqual(plain, stt)
        self.assertEqual(terms, 0)
        self.assertEqual([c[0] for c in changes], ["s-1", "s-3"])


if __name__ == "__main__":
    unittest.main()
