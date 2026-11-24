"""Output v1.1 preserves detected source regions independently of STT chunks."""

import unittest

from transcription_pipeline.contracts import Chunk, Span, SttResult, Token, Word, validate_document
from transcription_pipeline.errors import ContractError
from transcription_pipeline.merge import merge_with_length
from transcription_pipeline.runtime import RATE


class VadOutputTests(unittest.TestCase):
    def test_only_new_root_field_changes_packed_transcript(self):
        chunk = Chunk(1, (Span(RATE, 2 * RATE), Span(4 * RATE, 5 * RATE)))
        result = SttResult(1, (Token(10, 0.1), Token(11, 0.3)), (
            Word(0, RATE, "오늘", (0,), 0.1),
            Word(RATE, 2 * RATE, "회의", (1,), 0.3)))
        detected = [Span(12_000, 20_000), Span(65_000, 70_000)]
        document = merge_with_length(6 * RATE, [chunk], [result], vad_regions=detected)
        self.assertEqual(document.pop("vad_regions"), [
            {"start_sec": 0.75, "end_sec": 1.25},
            {"start_sec": 4.0625, "end_sec": 4.375}])
        # Fixed v1 expectation: words may extend beyond VAD, source gaps remain,
        # and token IDs, NLL and references are not regenerated.
        self.assertEqual(document, {"segments": [{
            "segment_id": 1,
            "tokens": [{"token_id": 10, "nll": 0.1}, {"token_id": 11, "nll": 0.3}],
            "words": [
                {"start_sec": 1.0, "end_sec": 2.0, "text": "오늘", "token_indices": [0], "nll": 0.1},
                {"start_sec": 4.0, "end_sec": 5.0, "text": "회의", "token_indices": [1], "nll": 0.3}]}]})
        self.assertEqual(detected, [Span(12_000, 20_000), Span(65_000, 70_000)])

    def test_empty_and_dropped_transcripts_retain_distinct_vad_results(self):
        self.assertEqual(merge_with_length(RATE, [], [], vad_regions=[]),
                         {"vad_regions": [], "segments": []})
        dropped = merge_with_length(RATE, [Chunk(1, (Span(0, RATE),))],
                                    [SttResult(1, (), ())], vad_regions=[Span(1, RATE - 1)])
        self.assertEqual(dropped, {"vad_regions": [{"start_sec": 1 / RATE, "end_sec": (RATE - 1) / RATE}],
                                   "segments": []})

    def test_fractional_tail_and_touching_regions_are_valid(self):
        count = RATE + 1
        document = merge_with_length(count, [], [], vad_regions=[Span(0, RATE), Span(RATE, count)])
        self.assertEqual(document["vad_regions"][-1]["end_sec"], count / RATE)
        validate_document(document, count)

    def test_missing_vad_is_not_silently_replaced_with_empty_array(self):
        with self.assertRaises(ContractError):
            validate_document({"segments": []}, RATE)
        for value in (None, {}, "", ()):
            with self.subTest(value=value), self.assertRaises(ContractError):
                validate_document({"vad_regions": value, "segments": []}, RATE)

    def test_invalid_region_values_fields_order_and_overlap_are_rejected(self):
        invalid = [
            [None], [[]],
            [{"start_sec": 0}],
            [{"start_sec": 0, "end_sec": 1, "vad_id": 1}],
            [{"start_sec": True, "end_sec": 1}],
            [{"start_sec": 0, "end_sec": False}],
            [{"start_sec": "0", "end_sec": 1}],
            [{"start_sec": -0.1, "end_sec": 0.5}],
            [{"start_sec": 0, "end_sec": 0}],
            [{"start_sec": 0.8, "end_sec": 0.2}],
            [{"start_sec": 0, "end_sec": 1 + 1 / RATE}],
            [{"start_sec": float("nan"), "end_sec": 1}],
            [{"start_sec": 0, "end_sec": float("inf")}],
            [{"start_sec": 0, "end_sec": 0.7}, {"start_sec": 0.6, "end_sec": 1}],
            [{"start_sec": 0.5, "end_sec": 1}, {"start_sec": 0, "end_sec": 0.5}],
        ]
        for regions in invalid:
            with self.subTest(regions=regions), self.assertRaises(ContractError):
                validate_document({"vad_regions": regions, "segments": []}, RATE)

    def test_invalid_source_spans_fail_before_serialization(self):
        for regions in ([Span(0, RATE + 1)], [Span(10, 10)], [Span(0, 20), Span(19, 30)]):
            with self.subTest(regions=regions), self.assertRaises(ContractError):
                merge_with_length(RATE, [], [], vad_regions=regions)


if __name__ == "__main__":
    unittest.main()
