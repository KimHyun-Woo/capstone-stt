"""Contract and failure tests. No model weights or GPU are required."""

from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Barrier, Timer
import unittest
from unittest.mock import patch

from transcription_pipeline import audio, storage
from transcription_pipeline.chunking import build_chunks, quarter_chunk, subdivide_chunk
from transcription_pipeline.contracts import Chunk, InvalidUtf8Chunk, Span, SttResult, Token, TruncatedChunk, Word, mean_nll, validate_document
from transcription_pipeline.errors import BatchOOM, Cancelled, ContractError, FatalWorkerError, PipelineError, TransientError
from transcription_pipeline.merge import map_interval, merge_with_length, repair_words
from transcription_pipeline.runner import _transcribe_batches_with_recovery, recover_low_density_chunks, retry_transient, transcribe_batches
from transcription_pipeline.runtime import Cancellation, RATE, ROOT, Settings
from transcription_pipeline.stt import classify_word_references, compact_timestamps, local_interval, replay_nll, selected_nll, winning_path, word_references
from transcription_pipeline.vad import PyannoteVad, window_starts


TOKENS = tuple(Token(i + 1, nll) for i, nll in enumerate((0.1, 0.3, 0.2, 0.4, 0.6)))


def word(start, end, text="오늘", refs=(0, 1), tokens=TOKENS):
    return Word(start, end, text, refs, mean_nll(tokens, refs))


class OwnedDirectory(unittest.TestCase):
    def setUp(self):
        base = ROOT / ".cache"
        base.mkdir(exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(prefix="transcription-test-", dir=base)
        self.directory = Path(self.temporary.name).resolve()
        self.assertTrue(self.directory.is_relative_to(base.resolve()))
        self.addCleanup(self.temporary.cleanup)


class ChunkTests(unittest.TestCase):
    def test_default_excludes_long_non_speech_prefix_and_tail(self):
        chunks = build_chunks(1000 * RATE, [Span(400 * RATE, 405 * RATE)])
        self.assertEqual(chunks, [Chunk(1, (Span(round(399.8 * RATE), round(405.2 * RATE)),))])

    def test_quarters_partition_packed_audio_across_source_gaps(self):
        parent = Chunk(9, (Span(0, 3), Span(10, 15)))
        self.assertEqual(quarter_chunk(parent), [
            (0, Chunk(1, (Span(0, 2),))),
            (2, Chunk(2, (Span(2, 3), Span(10, 11)))),
            (4, Chunk(3, (Span(11, 13),))),
            (6, Chunk(4, (Span(13, 15),)))])
        for length in (1, 2, 3, 7):
            parts = quarter_chunk(Chunk(1, (Span(10, 10 + length),)))
            self.assertEqual(sum(child.length for _, child in parts), length)
            self.assertTrue(all(child.length > 0 for _, child in parts))
            self.assertEqual([c.segment_id for _, c in parts], list(range(1, len(parts) + 1)))

    def test_preserve_every_sample_and_use_vad_end(self):
        chunks = build_chunks(40 * RATE, [Span(RATE, 5 * RATE), Span(8 * RATE, 13 * RATE)],
                              replace(Settings(), chunk_policy="preserve_all", max_samples=15 * RATE))
        self.assertEqual(chunks[0].spans, (Span(0, round(13.2 * RATE)),))
        self.assertEqual(chunks[-1].spans[-1].end_sample, 40 * RATE)
        self.assertEqual(sum(c.length for c in chunks), 40 * RATE)
        self.assertTrue(all(c.length <= 15 * RATE for c in chunks))
        self.assertTrue(all(a.spans[-1].end_sample == b.spans[0].start_sample for a, b in zip(chunks, chunks[1:])))

    def test_no_speech_and_short_audio(self):
        self.assertEqual(build_chunks(100, []), [])
        self.assertEqual(build_chunks(100, [Span(2, 99)]), [Chunk(1, (Span(0, 100),))])

    def test_default_continuous_speech_avoids_splicing_short_pauses_and_skips_long_gaps(self):
        self.assertEqual(Settings().chunk_policy, "continuous_speech")
        self.assertEqual(Settings().max_samples, 28 * RATE)
        # Short 4s pause stays a single continuous span (no 0ms splicing)
        short_gap = [Span(RATE, 4 * RATE), Span(8 * RATE, 12 * RATE)]
        chunks = build_chunks(20 * RATE, short_gap)
        self.assertEqual(chunks, [Chunk(1, (Span(round(0.8 * RATE), round(12.2 * RATE)),))])
        # Long 20s non-speech gap splits into separate continuous chunks without splicing
        long_gap = [Span(RATE, 4 * RATE), Span(25 * RATE, 29 * RATE)]
        chunks2 = build_chunks(40 * RATE, long_gap)
        self.assertEqual(chunks2, [
            Chunk(1, (Span(round(0.8 * RATE), round(4.2 * RATE)),)),
            Chunk(2, (Span(round(24.8 * RATE), round(29.2 * RATE)),)),
        ])

    def test_hard_split_long_speech_and_tail(self):
        chunks = build_chunks(31 * RATE, [Span(0, 31 * RATE)])
        self.assertEqual([c.length for c in chunks], [28 * RATE, 3 * RATE])

    def test_packing_and_separate_ranges(self):
        regions = [Span(RATE, 4 * RATE), Span(8 * RATE, 12 * RATE)]
        config = replace(Settings(), chunk_policy="skip_non_speech", padding_samples=0)
        chunks = build_chunks(20 * RATE, regions, config)
        self.assertEqual(chunks, [Chunk(1, tuple(regions))])
        self.assertEqual(chunks[0].length, 7 * RATE)
        separate = build_chunks(20 * RATE, regions, replace(config, pack_spans=False))
        self.assertEqual(len(separate), 2)

    def test_padding_union_and_packed_limit(self):
        regions = [Span(100, 4000), Span(5000, 8000), Span(20_000, 55_000)]
        config = replace(Settings(), chunk_policy="skip_non_speech", max_samples=16_000)
        chunks = build_chunks(60_000, regions, config)
        self.assertEqual(sum(c.length for c in chunks), 11_200 + 41_400)
        self.assertTrue(all(c.length <= 16_000 for c in chunks))
        self.assertEqual(chunks[0].spans, (Span(0, 11_200), Span(16_800, 21_600)))

    def test_invalid_vad_is_not_empty_success(self):
        for regions in ([Span(0, 50), Span(40, 70)], [Span(0, 101)], [Span(3, 3)]):
            with self.subTest(regions=regions), self.assertRaises(ContractError):
                build_chunks(100, regions)


class MergeTests(unittest.TestCase):
    def setUp(self):
        self.chunk = Chunk(1, (Span(RATE, 4 * RATE), Span(8 * RATE, 12 * RATE)))

    def test_half_open_seams_and_crossing(self):
        self.assertEqual(map_interval(self.chunk, 0, 3 * RATE), (RATE, 4 * RATE))
        self.assertEqual(map_interval(self.chunk, 3 * RATE, 7 * RATE), (8 * RATE, 12 * RATE))
        self.assertEqual(map_interval(self.chunk, 44_800, 51_200), (60_800, 131_200))

    def test_overlap_uses_token_union_mean(self):
        words = (word(8000, 20_000), word(16_000, 24_000, "회의를", (2, 3, 4)))
        result = merge_with_length(20 * RATE, [self.chunk], [SttResult(1, TOKENS, words)], vad_regions=[Span(0, 20 * RATE)])
        merged = result["segments"][0]["words"][0]
        self.assertEqual(merged["text"], "오늘 회의를")
        self.assertAlmostEqual(merged["nll"], 0.32)
        self.assertNotAlmostEqual(merged["nll"], 0.3)
        self.assertEqual(merged["token_indices"], [0, 1, 2, 3, 4])
        self.assertEqual(result["segments"][0]["tokens"], [{"token_id": t.token_id, "nll": t.nll} for t in TOKENS])

    def test_shared_token_is_not_double_counted(self):
        repaired = repair_words([word(0, 20, refs=(0, 1)), word(10, 30, "회의", (1, 2))], TOKENS, 100)
        self.assertEqual(repaired[0].token_indices, (0, 1, 2))
        self.assertAlmostEqual(repaired[0].nll, 0.2)

    def test_null_run_uses_previous_end_and_next_start(self):
        repaired = repair_words([word(0, 10), word(None, None, "가"), word(None, None, "나"), word(50, 60)], TOKENS, 100)
        self.assertEqual([(w.start_sample, w.end_sample) for w in repaired], [(0, 10), (10, 50), (50, 60)])
        self.assertEqual(repaired[1].text, "가 나")

    def test_all_missing_and_no_room_for_missing_time(self):
        repaired = repair_words([word(None, None), word(None, None, "회의를")], TOKENS, 100)
        self.assertEqual((repaired[0].start_sample, repaired[0].end_sample), (0, 100))
        self.assertEqual(repaired[0].text, "오늘 회의를")
        repaired = repair_words([word(None, None), word(0, 100, "회의를"), word(None, None, "진행")], TOKENS, 100)
        self.assertEqual(len(repaired), 1)
        self.assertEqual(repaired[0].text, "오늘 회의를 진행")

    def test_reversed_order_is_merged_without_text_loss(self):
        repaired = repair_words([word(60, 90, "가"), word(10, 20, "나"), word(30, 40, "다")], TOKENS, 100)
        self.assertEqual([(w.start_sample, w.end_sample, w.text) for w in repaired], [(10, 90, "가 나 다")])

    def test_empty_chunk_omitted_without_renumbering(self):
        chunks = [Chunk(1, (Span(0, 100),)), Chunk(2, (Span(100, 200),))]
        results = [SttResult(2, TOKENS, (word(0, 100),)), SttResult(1, (), ())]
        document = merge_with_length(200, chunks, results, vad_regions=[Span(0, 200)])
        self.assertEqual([s["segment_id"] for s in document["segments"]], [2])
        self.assertEqual(document["segments"][0]["words"][0]["start_sec"], 100 / RATE)

    def test_missing_and_duplicate_results_fail(self):
        for results in ([], [SttResult(1, (), ()), SttResult(1, (), ())], [SttResult(2, (), ())]):
            with self.subTest(results=results), self.assertRaises(ContractError):
                merge_with_length(20 * RATE, [self.chunk], results, vad_regions=[Span(0, 20 * RATE)])

    def test_invalid_score_reference_and_time_fail(self):
        bad = [replace(word(0, 10), nll=float("nan")), replace(word(0, 10), token_indices=(0, 0)), word(0, 10, refs=(0,)), replace(word(0, 10), end_sample=None)]
        bad[2] = replace(bad[2], nll=99.0)
        for unit in bad:
            with self.subTest(unit=unit), self.assertRaises(ContractError):
                merge_with_length(20 * RATE, [self.chunk], [SttResult(1, TOKENS, (unit,))], vad_regions=[Span(0, 20 * RATE)])

    def test_smart_split_28s_segment_prefers_vad_silence_and_sentence_end(self):
        chunk = Chunk(1, (Span(0, 26 * RATE),))
        toks = tuple(Token(i + 1, 0.1 + 0.05 * i) for i in range(4))
        words = (
            Word(1 * RATE, 5 * RATE, "첫번째", (0,), toks[0].nll),
            Word(6 * RATE, 11 * RATE, "문장입니다.", (1,), toks[1].nll),
            Word(13 * RATE, 19 * RATE, "두번째", (2,), toks[2].nll),
            Word(20 * RATE, 25 * RATE, "문장입니다.", (3,), toks[3].nll),
        )
        vad = [Span(1 * RATE, 11 * RATE), Span(13 * RATE, 25 * RATE)]
        doc = merge_with_length(26 * RATE, [chunk], [SttResult(1, toks, words)], vad_regions=vad)
        self.assertEqual(len(doc["segments"]), 2)
        self.assertEqual([w["text"] for w in doc["segments"][0]["words"]], ["첫번째", "문장입니다."])
        self.assertEqual([w["text"] for w in doc["segments"][1]["words"]], ["두번째", "문장입니다."])
        self.assertEqual([s["segment_id"] for s in doc["segments"]], [1, 2])
        for seg in doc["segments"]:
            dur = seg["words"][-1]["end_sec"] - seg["words"][0]["start_sec"]
            self.assertLessEqual(dur, 15.0)
        validate_document(doc, 26 * RATE)


class TokenTests(unittest.TestCase):
    def test_invalid_utf8_is_classified_from_whole_bytes_not_display_text(self):
        for pieces in ([b"\xeb"], [b"abc\xec", b"\xb9"], [b"\xa8\xec\x95\x88"]):
            raw = b"".join(pieces)
            result = classify_word_references(7, raw.decode("utf-8", errors="replace"), pieces)
            self.assertIsInstance(result, InvalidUtf8Chunk)
            self.assertEqual(result.segment_id, 7)
            self.assertEqual(result.code, "STT_INVALID_UTF8")
            self.assertEqual(result.byte_length, len(raw))
            self.assertLess(result.byte_start, result.byte_end)
        pieces = [b"\xef", b"\xbf", b"\xbd \xea", b"\xb0\x80"]
        self.assertEqual(classify_word_references(7, "� 가", pieces), [("�", (0, 1, 2)), ("가", (2, 3))])
        self.assertEqual(classify_word_references(7, "가", [b"\xea", b"\xb0", b"\x80"]), [("가", (0, 1, 2))])
        with self.assertRaises(ContractError):
            classify_word_references(7, "나", ["가".encode("utf-8")])

    def test_partial_utf8_and_shared_token(self):
        refs = word_references("가 나", [b"\xea", b"\xb0\x80 \xeb", b"\x82\x98"])
        self.assertEqual(refs, [("가", (0, 1)), ("나", (1, 2))])

    def test_whitespace_token_can_remain_unreferenced(self):
        self.assertEqual(word_references(" hello  world", [b" ", b"hello  world"]), [("hello", (1,)), ("world", (1,))])

    def test_cross_sample_ancestry_and_missing_eos_fail(self):
        seq = [100, 101, 102, 103, 1, 2, 99, 99]
        self.assertEqual(winning_path(seq, [3, 4, 5, -1], 4, 1, 3, 99), (4, [1, 2, 99], [3, 4, 5]))
        with self.assertRaises(ContractError):
            winning_path(seq, [0, 1, 2, -1], 4, 1, 3, 99)
        with self.assertRaises(PipelineError) as raised:
            winning_path([100, 1, 2], [0, 1], 2, 0, 3, 99)
        self.assertEqual(raised.exception.code, "STT_TRUNCATED")

    def test_invalid_timestamp_pair_becomes_null(self):
        self.assertEqual(local_interval([0.0, 0.1], 0, 1, 1600), (0, 1600))
        for times in ([0.1, 0.1], [float("nan"), 0.1], [0, 0.11], [0.1, 0]):
            self.assertEqual(local_interval(times, 0, 1, 1600), (None, None))

    @unittest.skipUnless(importlib.util.find_spec("torch"), "torch is optional for pure contract tests")
    def test_raw_nll_includes_full_vocabulary(self):
        import torch
        logits = torch.tensor([[0.0, 1.0, 2.0], [3.0, -1.0, 0.0]], dtype=torch.float16)
        actual = selected_nll(logits, [1, 0])
        self.assertAlmostEqual(actual[0], math.log(1 + math.e + math.e**2) - 1, places=6)
        self.assertAlmostEqual(actual[1], math.log(math.e**3 + math.e**-1 + 1) - 3, places=6)

    @unittest.skipUnless(importlib.util.find_spec("torch"), "torch is optional for pure contract tests")
    def test_replay_follows_beam_switches_and_bounds_projection(self):
        import torch
        hidden = [torch.arange(24, dtype=torch.float32).reshape(6, 4) / (i + 1) for i in range(5)]
        weight = torch.arange(28, dtype=torch.float32).reshape(7, 4) / 31
        path, ids = [3, 5, 4, 3, 5], [1, 0, 6, 3, 2]
        calls = []

        def project(value):
            calls.append(tuple(value.shape))
            return torch.nn.functional.linear(value, weight)

        actual = replay_nll(project, hidden, path, ids, rows_per_block=2)
        expected = selected_nll(torch.stack([hidden[i][p] @ weight.T for i, p in enumerate(path)]), ids)
        self.assertEqual(calls, [(2, 4), (2, 4), (1, 4)])
        torch.testing.assert_close(torch.tensor(actual), torch.tensor(expected))
        with self.assertRaises(ContractError):
            replay_nll(project, hidden, path, ids[:-1])

    @unittest.skipUnless(importlib.util.find_spec("transformers"), "transformers is optional for contract tests")
    def test_compact_attention_matches_full_trace_with_prompt_and_padding(self):
        from types import SimpleNamespace
        import torch
        from transformers.generation.utils import GenerateBeamEncoderDecoderOutput
        from transformers.models.whisper.generation_whisper import WhisperGenerationMixin

        torch.manual_seed(42)
        model = SimpleNamespace(config=SimpleNamespace(decoder_layers=2, median_filter_width=3))
        heads = [(1, 3), (0, 2), (1, 0)]
        full = tuple(tuple(torch.rand(6, 4, q, 12) for _ in range(2)) for q in (3, 1, 1, 1))
        ancestry = torch.tensor([[0, 1, 0, -1], [3, 5, 4, 3]])
        sequences = torch.zeros(2, 7, dtype=torch.long)
        frames = torch.tensor([24, 20])

        def extract(output, heads, **kw):
            return WhisperGenerationMixin._extract_token_timestamps(model, output, heads, **kw)

        raw = GenerateBeamEncoderDecoderOutput(sequences=sequences, beam_indices=ancestry, cross_attentions=full)
        expected = extract(raw, heads, num_frames=frames, num_input_ids=3)
        kept = {layer: [step[layer][:, [head for l, head in heads if l == layer]] for step in full]
                for layer in (0, 1)}
        actual = compact_timestamps(model, extract, sequences, ancestry, kept, heads, frames)
        self.assertTrue(torch.equal(actual, expected))
        # Filtering out failed samples must retain the original global beam
        # indices of successful rows, rather than renumbering their parents.
        subset = compact_timestamps(model, extract, sequences[1:], ancestry[1:], kept, heads, frames[1:])
        self.assertTrue(torch.equal(subset, expected[1:]))


class ExecutionTests(unittest.TestCase):
    def test_mixed_recovery_causes_share_one_quarter_budget(self):
        invalid = lambda sid: InvalidUtf8Chunk(sid, 0, 1, 1)
        for initial, child in ((TruncatedChunk(2, 444), invalid(2)), (invalid(2), TruncatedChunk(2, 444))):
            with self.subTest(initial=initial.code, child=child.code):
                calls, logs = [], []
                peer = SttResult(1, (), ())

                class Adapter:
                    def decode_batch(self, _, chunks):
                        calls.append(chunks)
                        if len(calls) == 1:
                            return [peer, initial]
                        return [SttResult(1, (), ()), child,
                                SttResult(3, (Token(30, 0.4),), (Word(None, None, "정상", (0,), 0.4),)),
                                SttResult(4, (), ())]

                chunks = [Chunk(1, (Span(0, 8),)), Chunk(2, (Span(10, 18),))]
                results = transcribe_batches(None, chunks, Adapter(), Settings(), Cancellation(), logs.append)
                self.assertEqual([len(c) for c in calls], [2, 4])
                self.assertIs(results[0], peer)
                self.assertEqual(results[1].words, (Word(4, 6, "정상", (0,), 0.4),))
                self.assertEqual(sum(line.startswith("STT_SPLIT:") for line in logs), 1)
                self.assertTrue(any(f"reason={initial.code}" in line for line in logs if line.startswith("STT_SPLIT:")))
                self.assertTrue(any(f"reason={child.code}" in line for line in logs if line.startswith("STT_EXCLUDED:")))

    def test_all_invalid_utf8_children_are_dropped_without_recursion(self):
        calls, logs = [], []

        class Adapter:
            def decode_batch(self, _, chunks):
                calls.append(len(chunks))
                return [InvalidUtf8Chunk(c.segment_id, 0, 1, 1) for c in chunks]

        chunk = Chunk(1, (Span(0, 100),))
        results = transcribe_batches(None, [chunk], Adapter(), Settings(), Cancellation(), logs.append)
        self.assertEqual(calls, [1, 4])
        self.assertEqual(results, [SttResult(1, (), ())])
        self.assertEqual(merge_with_length(100, [chunk], results, vad_regions=[Span(0, 100)]), {"vad_regions": [{"start_sec": 0.0, "end_sec": 100 / RATE}], "segments": []})
        self.assertEqual(sum("reason=STT_INVALID_UTF8" in line for line in logs if line.startswith("STT_EXCLUDED:")), 4)

    def test_invalid_utf8_marker_is_validated_and_unclassified_exceptions_propagate(self):
        chunk = Chunk(1, (Span(0, 100),))
        for marker in (InvalidUtf8Chunk(1, 1, 1, 2), InvalidUtf8Chunk(1, 0, 3, 2), InvalidUtf8Chunk(1, 0.0, 1, 2)):
            class Adapter:
                def decode_batch(self, *_):
                    return [marker]
            with self.subTest(marker=marker), self.assertRaises(ContractError):
                transcribe_batches(None, [chunk], Adapter(), Settings(), Cancellation(), lambda _: None)

        class UnrelatedDecodeError:
            def decode_batch(self, *_):
                raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "unrelated source error")

        with self.assertRaises(UnicodeDecodeError):
            transcribe_batches(None, [chunk], UnrelatedDecodeError(), Settings(), Cancellation(), lambda _: None)

    def test_truncation_retries_only_failed_chunk_and_preserves_gaps_and_refs(self):
        peer = Chunk(1, (Span(0, 8),))
        parent = Chunk(2, (Span(10, 18),))
        peer_result = SttResult(1, (Token(1, 0.1),), (Word(0, 8, "정상", (0,), 0.1),))
        calls, logs = [], []

        class Adapter:
            def decode_batch(self, _, chunks):
                calls.append(chunks)
                if len(calls) == 1:
                    return [peer_result, TruncatedChunk(2, 444)]
                return [SttResult(1, (Token(10, 0.2),), (Word(None, None, "하나", (0,), 0.2),)),
                        TruncatedChunk(2, 444),
                        SttResult(3, (Token(30, 0.4),), (Word(0, 2, "셋", (0,), 0.4),)),
                        SttResult(4, (), ())]

        results = transcribe_batches(None, [peer, parent], Adapter(), Settings(), Cancellation(), logs.append)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], [peer, parent])
        self.assertEqual([c.length for c in calls[1]], [2, 2, 2, 2])
        self.assertIs(results[0], peer_result)
        recovered = results[1]
        self.assertEqual(recovered.segment_id, 2)
        self.assertEqual(recovered.tokens, (Token(10, 0.2), Token(30, 0.4)))
        self.assertEqual(recovered.words, (Word(0, 2, "하나", (0,), 0.2), Word(4, 6, "셋", (1,), 0.4)))
        document = merge_with_length(18, [peer, parent], results, vad_regions=[Span(0, 18)])
        self.assertEqual([s["segment_id"] for s in document["segments"]], [1, 2])
        self.assertEqual(document["segments"][1]["words"][1]["start_sec"], 14 / RATE)
        self.assertEqual(sum(line.startswith("STT_EXCLUDED:") for line in logs), 1)
        self.assertTrue(any("segment_id=2 parts=4 excluded=1" in line for line in logs))

    def test_all_failed_quarters_become_one_empty_parent_without_recursion(self):
        calls, logs = [], []

        class Adapter:
            def decode_batch(self, _, chunks):
                calls.append(chunks)
                return [TruncatedChunk(c.segment_id, 444) for c in chunks]

        parent = Chunk(1, (Span(0, 100),))
        results = transcribe_batches(None, [parent], Adapter(), Settings(), Cancellation(), logs.append)
        self.assertEqual([len(batch) for batch in calls], [1, 4])
        self.assertEqual(results, [SttResult(1, (), ())])
        self.assertEqual(merge_with_length(100, [parent], results, vad_regions=[Span(0, 100)]), {"vad_regions": [{"start_sec": 0.0, "end_sec": 100 / RATE}], "segments": []})
        self.assertEqual(sum(line.startswith("STT_EXCLUDED:") for line in logs), 4)

    def test_quarter_oom_halves_batch_instead_of_excluding_audio(self):
        calls, logs = [], []

        class Adapter:
            def decode_batch(self, _, chunks):
                calls.append(len(chunks))
                if len(calls) == 1:
                    return [TruncatedChunk(1, 444)]
                if len(chunks) > 2:
                    raise BatchOOM()
                return [SttResult(c.segment_id, (), ()) for c in chunks]

            def release_failed_batch(self):
                pass

        results = transcribe_batches(None, [Chunk(1, (Span(0, 100),))], Adapter(), Settings(), Cancellation(), logs.append)
        self.assertEqual(calls, [1, 4, 2, 2])
        self.assertEqual(results, [SttResult(1, (), ())])
        self.assertFalse(any(line.startswith("STT_EXCLUDED:") for line in logs))

    def test_other_child_errors_and_false_exhaustion_are_not_omitted(self):
        parent = Chunk(1, (Span(0, 100),))
        for error in (BatchOOM(), PipelineError("MODEL_ERROR", "broken"), ContractError("invalid NLL")):
            calls, logs = [], []

            class Adapter:
                def decode_batch(self, _, chunks):
                    calls.append(len(chunks))
                    if len(calls) == 1:
                        return [TruncatedChunk(1, 444)]
                    raise error

                def release_failed_batch(self):
                    pass

            with self.subTest(error=error), self.assertRaises(type(error)):
                transcribe_batches(None, [parent], Adapter(), Settings(), Cancellation(), logs.append)
            self.assertFalse(any(line.startswith("STT_EXCLUDED:") for line in logs))

        class FalseExhaustion:
            def decode_batch(self, _, chunks):
                return [TruncatedChunk(1, 1)]

        with self.assertRaises(ContractError):
            transcribe_batches(None, [parent], FalseExhaustion(), Settings(), Cancellation(), lambda _: None)

    def test_oom_halves_batch_and_preserves_completed_results(self):
        class Adapter:
            def __init__(self):
                self.calls, self.releases = [], 0

            def decode_batch(self, path, chunks):
                self.calls.append([c.segment_id for c in chunks])
                if len(chunks) > 2:
                    raise BatchOOM()
                return [SttResult(c.segment_id, (), ()) for c in chunks]

            def release_failed_batch(self):
                self.releases += 1

        adapter = Adapter()
        chunks = [Chunk(i + 1, (Span(i, i + 1),)) for i in range(5)]
        results = transcribe_batches(None, chunks, adapter, replace(Settings(), batch_size=4), Cancellation(), lambda _: None)
        self.assertEqual([r.segment_id for r in results], [1, 2, 3, 4, 5])
        self.assertEqual(adapter.calls, [[1, 2, 3, 4], [1, 2], [3, 4], [5]])
        self.assertEqual(adapter.releases, 1)

    def test_single_item_oom_is_failure(self):
        class Adapter:
            def decode_batch(self, *_):
                raise BatchOOM()
        with self.assertRaises(BatchOOM):
            transcribe_batches(None, [Chunk(1, (Span(0, 1),))], Adapter(), Settings(), Cancellation(), lambda _: None)

    def test_only_classified_transient_error_is_retried_once(self):
        calls = []

        def temporary():
            calls.append(1)
            raise TransientError("TEMPORARY", "temporary")

        with self.assertRaises(TransientError):
            retry_transient(temporary, Cancellation(), lambda _: None)
        self.assertEqual(len(calls), 2)
        calls.clear()

        def permanent():
            calls.append(1)
            raise PipelineError("PERMANENT", "permanent")

        with self.assertRaises(PipelineError):
            retry_transient(permanent, Cancellation(), lambda _: None)
        self.assertEqual(len(calls), 1)


class StorageTests(OwnedDirectory):
    def setUp(self):
        super().setUp()
        self.source = self.directory / "원본 오디오.wav"
        self.source.write_bytes(b"source must remain unchanged")
        self.output = self.directory / "결과 파일.json"
        self.warnings = []
        self.document = merge_with_length(100, [Chunk(1, (Span(0, 100),))], [SttResult(1, TOKENS, (word(0, 100),))], vad_regions=[Span(0, 100)])

    def test_success_is_utf8_complete_and_cleans_only_owned_files(self):
        with storage.Workspace(self.output, self.warnings.append) as workspace:
            owned = workspace.path
            workspace.publish(self.document, 100)
            self.assertTrue(workspace.committed)
        self.assertFalse(owned.exists())
        self.assertEqual(json.loads(self.output.read_bytes()), self.document)
        self.assertFalse(self.output.read_bytes().startswith(b"\xef\xbb\xbf"))
        self.assertIn("오늘".encode(), self.output.read_bytes())
        self.assertEqual(self.source.read_bytes(), b"source must remain unchanged")

    def test_invalid_vad_cannot_publish_a_partial_result(self):
        invalid = json.loads(json.dumps(self.document))
        invalid["vad_regions"][0]["end_sec"] = 101 / RATE
        with storage.Workspace(self.output, self.warnings.append) as workspace:
            with self.assertRaises(ContractError):
                workspace.publish(invalid, 100)
        self.assertFalse(self.output.exists())
        self.assertFalse(workspace.path.exists())

    def test_preflight_existing_file_directory_and_missing_parent(self):
        for path in (self.source, self.directory):
            with self.subTest(path=path), self.assertRaises(PipelineError) as raised:
                storage.preflight(self.source, path)
            self.assertEqual(raised.exception.code, "OUTPUT_EXISTS")
        with self.assertRaises(PipelineError):
            storage.preflight(self.source, self.directory / "absent/result.json")
        self.assertFalse((self.directory / "absent").exists())

    def test_publication_race_preserves_winning_file(self):
        real_publish = storage.publish_no_replace

        def racing_publish(staging, target):
            self.assertEqual(json.loads(staging.read_text(encoding="utf-8")), self.document)
            target.write_bytes(b"other job")
            return real_publish(staging, target)

        with storage.Workspace(self.output, self.warnings.append) as workspace:
            with patch.object(storage, "publish_no_replace", racing_publish), self.assertRaises(PipelineError) as raised:
                workspace.publish(self.document, 100)
            self.assertEqual(raised.exception.code, "OUTPUT_EXISTS")
        self.assertEqual(self.output.read_bytes(), b"other job")
        self.assertFalse(workspace.path.exists())

    def test_two_concurrent_publishers_commit_exactly_one_complete_file(self):
        barrier = Barrier(2)
        original = storage.publish_no_replace

        def simultaneous(staging, output):
            barrier.wait(timeout=5)
            return original(staging, output)

        def contender(_):
            try:
                with storage.Workspace(self.output, self.warnings.append) as workspace:
                    workspace.publish(self.document, 100)
                return "committed"
            except PipelineError as error:
                return error.code

        with patch.object(storage, "publish_no_replace", simultaneous), ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(contender, range(2)))
        self.assertCountEqual(outcomes, ["committed", "OUTPUT_EXISTS"])
        self.assertEqual(json.loads(self.output.read_bytes()), self.document)
        self.assertEqual(list(self.directory.glob(".stt-work-*")), [])

    def test_failed_write_and_cancel_do_not_publish(self):
        with storage.Workspace(self.output, self.warnings.append) as workspace:
            with patch.object(storage.os, "fsync", side_effect=OSError("disk full")), self.assertRaises(PipelineError):
                workspace.publish(self.document, 100)
        self.assertFalse(self.output.exists())
        cancellation = Cancellation()
        cancellation.request()
        with storage.Workspace(self.output, self.warnings.append) as workspace:
            with self.assertRaises(Cancelled):
                workspace.publish(self.document, 100, cancellation)
        self.assertFalse(self.output.exists())

    def test_post_commit_cancellation_keeps_complete_result(self):
        cancellation = Cancellation()
        real_publish = storage.publish_no_replace

        def request_after_publish(staging, target):
            real_publish(staging, target)
            cancellation.request()

        with storage.Workspace(self.output, self.warnings.append) as workspace:
            with patch.object(storage, "publish_no_replace", request_after_publish):
                workspace.publish(self.document, 100, cancellation)
            self.assertTrue(workspace.committed)
        self.assertEqual(json.loads(self.output.read_bytes()), self.document)

    def test_cleanup_refuses_a_path_outside_owned_directory(self):
        with storage.Workspace(self.output, self.warnings.append) as workspace:
            owned = workspace.path
            workspace.path = self.directory
            try:
                with self.assertRaises(PipelineError):
                    workspace.cleanup()
                self.assertTrue(self.source.exists())
            finally:
                workspace.path = owned

    def test_cleanup_warning_does_not_mask_primary_error_or_commit(self):
        with patch.object(storage.Workspace, "cleanup", side_effect=OSError("locked temporary file")):
            with storage.Workspace(self.output, self.warnings.append) as workspace:
                workspace.publish(self.document, 100)
        workspace.cleanup()
        self.assertTrue(self.output.exists())
        self.assertIn("CLEANUP_WARNING", self.warnings[0])
        with patch.object(storage.Workspace, "cleanup", side_effect=OSError("secondary")):
            with self.assertRaisesRegex(PipelineError, "primary"):
                with storage.Workspace(self.directory / "other.json", self.warnings.append) as workspace:
                    raise PipelineError("PRIMARY", "primary")
        workspace.cleanup()


class CliTests(OwnedDirectory):
    def test_required_arguments_and_no_abbreviation(self):
        for args in ([], ["--audio", "x.wav", "--output-path", "y.json"]):
            result = subprocess.run([sys.executable, "-m", "transcription_pipeline.cli", *args], cwd=ROOT, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 1)
            self.assertIn(b"INVALID_ARGUMENTS", result.stderr)
            self.assertEqual(result.stdout, b"")

    def test_existing_output_fails_before_loading_models(self):
        source, output = self.directory / "source.wav", self.directory / "existing.json"
        source.write_bytes(b"not even decodable")
        output.write_bytes(b"keep this")
        result = subprocess.run([sys.executable, "-m", "transcription_pipeline.cli", "--audio-path", str(source),
                                "--output-path", str(output)], cwd=ROOT, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"OUTPUT_EXISTS", result.stderr)
        self.assertEqual(output.read_bytes(), b"keep this")
        self.assertEqual(list(self.directory.glob(".stt-work-*")), [])


HAVE_AUDIO = importlib.util.find_spec("soundfile") and importlib.util.find_spec("numpy")


@unittest.skipUnless(HAVE_AUDIO and shutil.which("ffmpeg") and shutil.which("ffprobe"), "audio conversion dependencies unavailable")
class AudioTests(OwnedDirectory):
    def test_cancellation_terminates_the_running_child(self):
        cancellation = Cancellation()
        started = []
        original = subprocess.Popen

        def capture(*args, **kwargs):
            process = original(*args, **kwargs)
            started.append(process)
            return process

        timer = Timer(0.2, cancellation.request)
        timer.start()
        try:
            with patch.object(audio.subprocess, "Popen", capture), self.assertRaises(Cancelled):
                audio.run_process([sys.executable, "-c", "import time; time.sleep(60)"], cancellation)
        finally:
            timer.cancel()
        self.assertTrue(started)
        self.assertIsNotNone(started[0].poll())

    def test_wav_flac_mp3_stereo_resampling(self):
        import numpy as np
        import soundfile as sf
        stereo = np.zeros((11_025, 2), dtype=np.float32)
        stereo[:, 0] = np.sin(np.arange(len(stereo)) * 0.02) * 0.25
        wav, flac, mp3 = [self.directory / name for name in ("한글 원본.wav", "input.flac", "input.mp3")]
        sf.write(wav, stereo, 44_100, subtype="FLOAT")
        sf.write(flac, stereo, 44_100, subtype="PCM_16")
        audio.run_process([shutil.which("ffmpeg"), "-v", "error", "-nostdin", "-i", str(wav), str(mp3)])
        for index, source in enumerate((wav, flac, mp3)):
            with self.subTest(source=source):
                workdir = self.directory / str(index)
                workdir.mkdir()
                result = audio.convert_audio(source, workdir)
                self.assertEqual(audio.standard_sample_count(result, check_samples=True), 4000)

    def test_corrupt_and_empty_audio_fail(self):
        import soundfile as sf
        import numpy as np
        for name, payload in (("empty.mp3", b""), ("broken.wav", b"broken")):
            source = self.directory / name
            source.write_bytes(payload)
            with self.assertRaises(PipelineError):
                audio.convert_audio(source, self.directory)
            self.assertFalse((self.directory / "standard.wav").exists())
        source = self.directory / "zero.wav"
        sf.write(source, np.empty(0), RATE, subtype="FLOAT")
        with self.assertRaises(PipelineError):
            audio.convert_audio(source, self.directory)

    def test_nonfinite_standard_samples_fail(self):
        import soundfile as sf
        sf.write(self.directory / "nonfinite.wav", [float("nan")], RATE, subtype="FLOAT")
        with self.assertRaises(PipelineError):
            audio.standard_sample_count(self.directory / "nonfinite.wav", check_samples=True)


@unittest.skipUnless(HAVE_AUDIO, "audio dependencies unavailable")
class VadTests(OwnedDirectory):
    def test_window_plan_covers_short_exact_and_padded_tail(self):
        for count in (1, 1000, 159_999, 160_000, 160_001, 176_001, 1_000_000):
            starts = window_starts(count, 160_000, 16_000)
            self.assertEqual(starts[0], 0)
            self.assertLess(starts[-1], count)
            self.assertGreaterEqual(starts[-1] + 160_000, count)

    def test_padded_tail_never_leaks_and_silence_is_empty(self):
        import numpy as np
        import soundfile as sf

        class Model:
            def __init__(self, speech):
                self.speech = speech

            def infer(self, batch):
                logits = np.zeros((len(batch), 589, 7), dtype=np.float32)
                logits[:, :, int(self.speech)] = 1
                return logits

        for count in (1, 3200, 159_999, 160_001, 176_001):
            path = self.directory / f"{count}.wav"
            sf.write(path, np.zeros(count, dtype=np.float32), RATE, subtype="FLOAT")
            for speech in (False, True):
                vad = PyannoteVad(self.directory / "unused-model.pt")
                vad.model, vad.window, vad.shift, vad.field = Model(speech), 160_000, 270, 991
                vad._infer = vad.model.infer
                regions = vad.detect(path)
                if not speech or count < 1600:
                    self.assertEqual(regions, [])
                else:
                    self.assertTrue(regions)
                    self.assertTrue(all(0 <= s.start_sample < s.end_sample <= count for s in regions))


@unittest.skipUnless(HAVE_AUDIO, "audio dependencies unavailable")
class RunnerTests(OwnedDirectory):
    def test_late_chunk_failure_does_not_publish_partial_transcript(self):
        import soundfile as sf
        from transcription_pipeline import runner

        source, output = self.directory / "source.wav", self.directory / "result.json"
        source.write_bytes(b"source content")

        def convert(_, workdir, cancellation):
            wav = workdir / "standard.wav"
            sf.write(wav, [0.0, 0.1, 0.2], RATE, subtype="FLOAT")
            return wav

        class Vad:
            def detect(self, _):
                return [Span(0, 3)]

        class Adapter:
            def __init__(self):
                self.calls, self.closed = [], False

            def decode_batch(self, _, chunks):
                self.calls.append(chunks[0].segment_id)
                if chunks[0].segment_id == 2:
                    raise PipelineError("STT_FAILED", "injected second chunk failure")
                return [SttResult(1, TOKENS, (word(0, 1),))]

            def close(self):
                self.closed = True
                raise OSError("injected model cleanup failure")

        adapter = Adapter()
        with patch.object(runner, "convert_audio", convert), patch("transcription_pipeline.vad.PyannoteVad", return_value=Vad()), \
                patch("transcription_pipeline.stt.WhisperStt", return_value=adapter):
            with self.assertRaises(PipelineError) as raised:
                runner.run(source, output, settings=replace(Settings(), max_samples=1, batch_size=1), log=lambda _: None)
        self.assertEqual(raised.exception.code, "STT_FAILED")
        self.assertEqual(adapter.calls, [1, 2])
        self.assertTrue(adapter.closed)
        self.assertFalse(output.exists())
        self.assertEqual(list(self.directory.glob(".stt-work-*")), [])
        self.assertEqual(source.read_bytes(), b"source content")


class LowDensityFallbackTests(unittest.TestCase):
    @staticmethod
    def _make_result(segment_id, chunk_len, text_words):
        n = max(1, len(text_words))
        toks = tuple(Token(i + 1, 0.1) for i in range(n))
        step = max(1, chunk_len // n)
        words = tuple(
            Word(i * step, min(chunk_len, (i + 1) * step), w, (i,), 0.1)
            for i, w in enumerate(text_words)
        )
        return SttResult(segment_id, toks, words)

    def _four_24s_setup(self, bad_words):
        dur = 24 * RATE
        chunks = [Chunk(i + 1, (Span(i * dur, (i + 1) * dur),)) for i in range(4)]
        vad_regions = [
            Span(i * dur + 1 * RATE, i * dur + 11 * RATE) for i in range(4)
        ] + [
            Span(i * dur + 12 * RATE, i * dur + 23 * RATE) for i in range(4)
        ]
        vad_regions.sort(key=lambda s: s.start_sample)
        normal_words = [f"정상단어{i}입니다" for i in range(16)]  # ~128 alnum chars / 21s VAD -> ~6.1 cps
        results = [
            self._make_result(1, dur, normal_words),
            self._make_result(2, dur, bad_words),
            self._make_result(3, dur, normal_words),
            self._make_result(4, dur, normal_words),
        ]
        return chunks, results, vad_regions, 4 * dur

    def test_subdivide_chunk_prefers_internal_vad_boundary_and_covers_chunk(self):
        chunk = Chunk(1, (Span(0, 24 * RATE),))
        vad = [Span(1 * RATE, 11 * RATE), Span(13 * RATE, 23 * RATE)]
        parts2 = subdivide_chunk(chunk, vad, parts=2, padding_samples=RATE // 5, max_child_samples=15 * RATE)
        self.assertEqual(len(parts2), 2)
        self.assertEqual(parts2[0][1].length, round(11.2 * RATE))
        self.assertEqual(sum(c.length for _, c in parts2), chunk.length)
        self.assertTrue(all(c.length <= 15 * RATE for _, c in parts2))

        parts3 = subdivide_chunk(chunk, vad, parts=3, padding_samples=RATE // 5)
        self.assertEqual(len(parts3), 3)
        self.assertEqual(sum(c.length for _, c in parts3), chunk.length)

    def test_low_density_2way_recovery_replaces_skipped_chunk_and_validates(self):
        chunks, results, vad, total = self._four_24s_setup(["짧은", "누락문장"])
        calls = []

        class FakeAdapter:
            def decode_batch(self, _, batch):
                calls.append(len(batch))
                out = []
                for idx, ch in enumerate(batch):
                    words = [f"복구어절{idx}_{k}" for k in range(10)]  # 2 halves -> ~120 chars (dRat ~ 0.94 >= 0.75)
                    out.append(LowDensityFallbackTests._make_result(ch.segment_id, ch.length, words))
                return out

        logs = []
        recovered = recover_low_density_chunks(
            Path("unused.wav"), chunks, results, vad, FakeAdapter(), Settings(), Cancellation(), logs.append
        )
        self.assertEqual(calls, [2])  # 2-way succeeded with high density -> no 3-way needed
        self.assertTrue(any("STT_FALLBACK_ACCEPTED: segment_id=2 mode=2way" in m for m in logs))
        self.assertGreater(len(recovered[1].words), len(results[1].words))
        doc = merge_with_length(total, chunks, recovered, vad_regions=vad, max_samples=28 * RATE, segment_max_sec=15.0)
        validate_document(doc, total)

    def test_low_density_cascades_to_3way_on_half_recovery(self):
        chunks, results, vad, total = self._four_24s_setup(["짧은", "누락문장"])
        calls = []

        class HalfThenFullAdapter:
            def decode_batch(self, _, batch):
                calls.append(len(batch))
                if len(batch) == 2:
                    # Half-recovery: ~64 chars total -> dRat ~ 0.50 < 0.75 residual threshold
                    return [
                        LowDensityFallbackTests._make_result(ch.segment_id, ch.length, [f"반쪽{k}문장" for k in range(6)])
                        for ch in batch
                    ]
                # 3-way full recovery: ~126 chars total -> dRat ~ 0.98
                return [
                    LowDensityFallbackTests._make_result(ch.segment_id, ch.length, [f"완전복구{ch.segment_id}_{k}" for k in range(8)])
                    for ch in batch
                ]

        logs = []
        recovered = recover_low_density_chunks(
            Path("unused.wav"), chunks, results, vad, HalfThenFullAdapter(), Settings(), Cancellation(), logs.append
        )
        self.assertEqual(calls, [2, 3])
        self.assertTrue(any("STT_FALLBACK_ACCEPTED: segment_id=2 mode=3way" in m for m in logs))
        self.assertEqual(len(recovered[1].words), 24)
        validate_document(merge_with_length(total, chunks, recovered, vad_regions=vad), total)

    def test_low_density_guard_rejects_2way_repetition_hallucination_and_rescues_via_3way(self):
        chunks, results, vad, _ = self._four_24s_setup(["짧은", "누락문장"])
        calls = []

        class LoopThenCleanAdapter:
            def decode_batch(self, _, batch):
                calls.append(len(batch))
                if len(batch) == 2:
                    return [
                        LowDensityFallbackTests._make_result(ch.segment_id, ch.length, ["고맙습니다"] * 25)
                        for ch in batch
                    ]
                return [
                    LowDensityFallbackTests._make_result(ch.segment_id, ch.length, [f"정상복구{ch.segment_id}_{k}" for k in range(7)])
                    for ch in batch
                ]

        logs = []
        recovered = recover_low_density_chunks(
            Path("unused.wav"), chunks, results, vad, LoopThenCleanAdapter(), Settings(), Cancellation(), logs.append
        )
        self.assertEqual(calls, [2, 3])
        self.assertTrue(any("STT_FALLBACK_ACCEPTED: segment_id=2 mode=3way" in m for m in logs))
        self.assertNotIn("고맙습니다", [w.text for w in recovered[1].words])

    def test_low_density_guard_keeps_pass1_when_both_2way_and_3way_fail_guard(self):
        chunks, results, vad, _ = self._four_24s_setup(["짧은", "누락문장"])

        class AlwaysLoopAdapter:
            def decode_batch(self, _, batch):
                return [
                    LowDensityFallbackTests._make_result(ch.segment_id, ch.length, ["반복환각"] * 20)
                    for ch in batch
                ]

        logs = []
        recovered = recover_low_density_chunks(
            Path("unused.wav"), chunks, results, vad, AlwaysLoopAdapter(), Settings(), Cancellation(), logs.append
        )
        self.assertEqual(recovered[1], results[1])
        self.assertTrue(any("STT_FALLBACK_REJECTED: segment_id=2" in m for m in logs))

    def test_short_chunks_under_15s_never_trigger_and_toggle_off_works(self):
        dur = 14 * RATE
        chunks = [Chunk(i + 1, (Span(i * dur, (i + 1) * dur),)) for i in range(4)]
        vad = [Span(i * dur + RATE, (i + 1) * dur - RATE) for i in range(4)]
        normal = [f"정상단어{i}" for i in range(12)]
        results = [
            self._make_result(1, dur, normal),
            self._make_result(2, dur, ["짧음"]),
            self._make_result(3, dur, normal),
            self._make_result(4, dur, normal),
        ]

        class FailIfCalledAdapter:
            def decode_batch(self, _, batch):
                raise AssertionError("Fallback should not trigger")

        out = recover_low_density_chunks(
            Path("unused.wav"), chunks, results, vad, FailIfCalledAdapter(), Settings(), Cancellation(), lambda _: None
        )
        self.assertEqual(out, results)

        # Also verify fallback_low_density=False disables fallback on 24s chunks
        c24, r24, v24, _ = self._four_24s_setup(["짧은", "누락문장"])
        out2 = recover_low_density_chunks(
            Path("unused.wav"), c24, r24, v24, FailIfCalledAdapter(),
            replace(Settings(), fallback_low_density=False), Cancellation(), lambda _: None,
        )
        self.assertEqual(out2, r24)

    def test_rejects_fallback_that_wipes_pass1_tail_speech(self):
        # Exact reviewer repro #1: Pass-1 has "오후 세 시" at [18s, 23s]; 2-way fills front 12s (152c) and wipes back 12s.
        chunks, results, vad, _ = self._four_24s_setup(["짧은", "누락문장"])
        dur = 24 * RATE
        tail_toks = tuple(Token(i + 1, 0.1) for i in range(3))
        tail_words = (
            Word(18 * RATE, 19 * RATE, "오후", (0,), 0.1),
            Word(20 * RATE, 21 * RATE, "세", (1,), 0.1),
            Word(22 * RATE, 23 * RATE, "시", (2,), 0.1),
        )
        results[1] = SttResult(2, tail_toks, tail_words)

        class FrontOnlyWipeAdapter:
            def decode_batch(self, _, batch):
                out = []
                for idx, ch in enumerate(batch):
                    if idx == 0:
                        # Front child dumps 152 chars
                        out.append(LowDensityFallbackTests._make_result(ch.segment_id, ch.length, [f"앞부분문장{k}입니다" for k in range(19)]))
                    else:
                        # Back child wipes out "오후 세 시" completely
                        out.append(SttResult(ch.segment_id, (), ()))
                return out

        logs = []
        recovered = recover_low_density_chunks(
            Path("unused.wav"), chunks, results, vad, FrontOnlyWipeAdapter(), Settings(), Cancellation(), logs.append
        )
        self.assertEqual(recovered[1], results[1])
        self.assertEqual([w.text for w in recovered[1].words], ["오후", "세", "시"])
        self.assertTrue(any("STT_FALLBACK_REJECTED: segment_id=2" in m and "source_sec=[24.000000,48.000000)" in m for m in logs))

    def test_rejects_multi_word_alternating_repetition_loop(self):
        # Exact reviewer repro #1b: 2-word alternating loop ("다음", "소식입니다") -> 105 chars must be rejected!
        chunks, results, vad, _ = self._four_24s_setup(["짧은", "누락"])

        class TwoWordLoopAdapter:
            def decode_batch(self, _, batch):
                return [
                    LowDensityFallbackTests._make_result(ch.segment_id, ch.length, ["다음", "소식입니다"] * 6)
                    for ch in batch
                ]

        logs = []
        recovered = recover_low_density_chunks(
            Path("unused.wav"), chunks, results, vad, TwoWordLoopAdapter(), Settings(), Cancellation(), logs.append
        )
        self.assertEqual(recovered[1], results[1])
        self.assertTrue(any("STT_FALLBACK_REJECTED: segment_id=2" in m for m in logs))

    def test_optional_fallback_oom_preserves_pass1_and_valid_2way_while_propagating_fatal(self):
        # Exact reviewer repro #2a: 2-way OOM keeps pass-1 without failing file.
        chunks, results, vad, _ = self._four_24s_setup(["짧은", "누락문장"])
        released = []

        class OomOn2WayAdapter:
            def decode_batch(self, _, batch):
                raise BatchOOM()

            def release_failed_batch(self):
                released.append("2way")

        logs = []
        out_2way_oom = recover_low_density_chunks(
            Path("unused.wav"), chunks, results, vad, OomOn2WayAdapter(), Settings(), Cancellation(), logs.append
        )
        self.assertEqual(out_2way_oom[1], results[1])
        self.assertTrue(released)
        self.assertTrue(any("STT_FALLBACK_ABORTED: segment_id=2 stage=2way reason=STT_OOM" in m for m in logs))

        # Exact reviewer repro #2b: valid 2-way half-recovery followed by 3-way OOM keeps valid 2-way candidate!
        class OomOn3WayAdapter:
            def __init__(self):
                self.released = 0

            def decode_batch(self, _, batch):
                if len(batch) == 2:
                    return [
                        LowDensityFallbackTests._make_result(ch.segment_id, ch.length, [f"반쪽{k}문장" for k in range(6)])
                        for ch in batch
                    ]
                raise BatchOOM()

            def release_failed_batch(self):
                self.released += 1

        adapter3 = OomOn3WayAdapter()
        logs3 = []
        out_3way_oom = recover_low_density_chunks(
            Path("unused.wav"), chunks, results, vad, adapter3, Settings(), Cancellation(), logs3.append
        )
        self.assertGreater(len(out_3way_oom[1].words), len(results[1].words))
        self.assertEqual(len(out_3way_oom[1].words), 12)
        self.assertGreater(adapter3.released, 0)
        self.assertTrue(any("STT_FALLBACK_ABORTED: segment_id=2 stage=3way reason=STT_OOM" in m for m in logs3))
        self.assertTrue(any("STT_FALLBACK_ACCEPTED: segment_id=2 mode=2way" in m for m in logs3))

        # FatalWorkerError and Cancelled MUST still propagate immediately!
        class FatalAdapter:
            def decode_batch(self, _, batch):
                raise FatalWorkerError("gpu dead")

        with self.assertRaises(FatalWorkerError):
            recover_low_density_chunks(
                Path("unused.wav"), chunks, results, vad, FatalAdapter(), Settings(), Cancellation(), lambda _: None
            )

        cancelled = Cancellation()
        cancelled.request()
        with self.assertRaises(Cancelled):
            recover_low_density_chunks(
                Path("unused.wav"), chunks, results, vad, OomOn2WayAdapter(), Settings(), cancelled, lambda _: None
            )

        # Cleanup failure during pass-2 OOM recovery MUST propagate so PipelineSession can poison a broken worker.
        class BrokenCleanupAdapter:
            def decode_batch(self, _, batch):
                raise BatchOOM()

            def release_failed_batch(self):
                raise RuntimeError("cuda context lost")

        with self.assertRaises(RuntimeError):
            recover_low_density_chunks(
                Path("unused.wav"), chunks, results, vad, BrokenCleanupAdapter(), Settings(), Cancellation(), lambda _: None
            )

    def test_already_recovered_excluded_chunk_is_never_redecoded(self):
        # Exact reviewer repro #3: pass-1 TruncatedChunk -> all 4 quarters InvalidUtf8Chunk -> excluded empty.
        # Low-density fallback MUST skip this chunk and never re-decode excluded audio.
        dur = 24 * RATE
        chunks = [Chunk(i + 1, (Span(i * dur, (i + 1) * dur),)) for i in range(4)]
        vad = [Span(i * dur + RATE, (i + 1) * dur - RATE) for i in range(4)]
        normal = [f"정상단어{i}입니다" for i in range(16)]
        decode_calls = []

        class TruncThenInvalidAdapter:
            def decode_batch(self, _, batch):
                decode_calls.append([(c.segment_id, c.length) for c in batch])
                if len(batch) == 4 and all(c.length == dur // 4 for c in batch):
                    return [InvalidUtf8Chunk(c.segment_id, 0, 1, 2) for c in batch]
                out = []
                for c in batch:
                    if c.segment_id == 2 and c.length == dur:
                        out.append(TruncatedChunk(2, Settings().max_new_tokens))
                    else:
                        out.append(LowDensityFallbackTests._make_result(c.segment_id, c.length, normal))
                return out

        logs = []
        adapter = TruncThenInvalidAdapter()
        res1, recovered_ids = _transcribe_batches_with_recovery(
            Path("unused.wav"), chunks, adapter, Settings(), Cancellation(), logs.append
        )
        self.assertEqual(recovered_ids, {2})
        self.assertEqual(res1[1].words, ())
        calls_after_pass1 = len(decode_calls)

        res2 = recover_low_density_chunks(
            Path("unused.wav"), chunks, res1, vad, adapter, Settings(), Cancellation(), logs.append,
            skip_segment_ids=recovered_ids,
        )
        self.assertEqual(len(decode_calls), calls_after_pass1)  # ZERO extra decode calls on excluded audio!
        self.assertEqual(res2[1].words, ())
        self.assertTrue(any("STT_FALLBACK_SKIPPED: segment_id=2 reason=already_recovered" in m for m in logs))

    def test_subdivide_3way_enforces_10s_cap_even_with_extreme_vad_boundaries(self):
        # Exact reviewer repro #4: 28s chunk with VAD ends only at 4s and 24s must NEVER yield 4s-20s-4s!
        chunk = Chunk(1, (Span(0, 28 * RATE),))
        vad = [Span(0, round(3.8 * RATE)), Span(4 * RATE, round(23.8 * RATE)), Span(24 * RATE, 28 * RATE)]
        parts3 = subdivide_chunk(chunk, vad, parts=3, padding_samples=RATE // 5, max_child_samples=10 * RATE)
        self.assertEqual(len(parts3), 3)
        self.assertEqual(sum(c.length for _, c in parts3), 28 * RATE)
        for _, child in parts3:
            self.assertLessEqual(child.length, 10 * RATE)

    def test_3way_cannot_wipe_speech_rescued_by_valid_2way(self):
        # Exact reviewer round-2 repro #1:
        # 24s chunk: pass-1 has only short front speech; 2-way rescues tail "다음 회의는 내일 오후세시" (24c total, valid, dr2<0.75);
        # 3-way puts 48c in front 16s and leaves last 8s completely empty -> MUST keep valid 2-way!
        chunks, results, vad, _ = self._four_24s_setup(["짧은", "앞문장"])
        results[1] = SttResult(
            2,
            (Token(1, 0.1), Token(2, 0.1)),
            (Word(1 * RATE, 2 * RATE, "짧은", (0,), 0.1), Word(2 * RATE, 3 * RATE, "앞문장", (1,), 0.1)),
        )

        class ThreeWayWipesTailAdapter:
            def decode_batch(self, _, batch):
                if len(batch) == 2:
                    # Half 1 [0..12s]: 13 chars; Half 2 [12..24s]: "다음 회의는 내일 오후세시" (11 alnum -> 24 total)
                    c1, c2 = batch
                    r1 = SttResult(
                        c1.segment_id,
                        tuple(Token(i + 1, 0.1) for i in range(4)),
                        (
                            Word(1 * RATE, 2 * RATE, "짧은", (0,), 0.1),
                            Word(2 * RATE, 3 * RATE, "앞문장", (1,), 0.1),
                            Word(4 * RATE, 6 * RATE, "일정안내", (2,), 0.1),
                            Word(7 * RATE, 9 * RATE, "전달드림", (3,), 0.1),
                        ),
                    )
                    r2 = SttResult(
                        c2.segment_id,
                        tuple(Token(i + 1, 0.1) for i in range(4)),
                        (
                            Word(6 * RATE, 7 * RATE, "다음", (0,), 0.1),
                            Word(7 * RATE, 8 * RATE, "회의는", (1,), 0.1),
                            Word(8 * RATE, 9 * RATE, "내일", (2,), 0.1),
                            Word(9 * RATE, 11 * RATE, "오후세시", (3,), 0.1),
                        ),
                    )
                    return [r1, r2]
                # 3-way: front two 8s parts have 24c each (48c total > 24c), last 8s is EMPTY!
                out = []
                for idx, ch in enumerate(batch):
                    if idx == 0:
                        out.append(LowDensityFallbackTests._make_result(ch.segment_id, ch.length, ["짧은", "앞문장", "일정안내", "전달드림", "추가내용", "강조설명", "발표자료"]))
                    elif idx == 1:
                        out.append(LowDensityFallbackTests._make_result(ch.segment_id, ch.length, ["중간부분", "보충안내", "진행순서", "확인사항", "참석안내", "준비사항"]))
                    else:
                        out.append(SttResult(ch.segment_id, (), ()))
                return out

        logs = []
        recovered = recover_low_density_chunks(
            Path("unused.wav"), chunks, results, vad, ThreeWayWipesTailAdapter(), Settings(), Cancellation(), logs.append
        )
        recovered_text = " ".join(w.text for w in recovered[1].words)
        self.assertIn("다음 회의는 내일 오후세시", recovered_text)
        self.assertTrue(any("STT_FALLBACK_ACCEPTED: segment_id=2 mode=2way" in m for m in logs))

        # Positive counterpart: when 3-way PRESERVES the tail speech AND adds front speech, 3-way IS accepted.
        class ThreeWayPreservesTailAdapter:
            def decode_batch(self, _, batch):
                if len(batch) == 2:
                    return ThreeWayWipesTailAdapter().decode_batch(None, batch)
                c1, c2, c3 = batch
                r1 = LowDensityFallbackTests._make_result(c1.segment_id, c1.length, ["짧은", "앞문장", "일정안내", "전달드림", "추가내용", "강조설명"])
                r2 = LowDensityFallbackTests._make_result(c2.segment_id, c2.length, ["중간부분", "보충안내", "진행순서", "확인사항", "참석안내"])
                r3 = SttResult(
                    c3.segment_id,
                    tuple(Token(i + 1, 0.1) for i in range(4)),
                    (
                        Word(2 * RATE, 3 * RATE, "다음", (0,), 0.1),
                        Word(3 * RATE, 4 * RATE, "회의는", (1,), 0.1),
                        Word(4 * RATE, 5 * RATE, "내일", (2,), 0.1),
                        Word(5 * RATE, 7 * RATE, "오후세시", (3,), 0.1),
                    ),
                )
                return [r1, r2, r3]

        logs_ok = []
        recovered_ok = recover_low_density_chunks(
            Path("unused.wav"), chunks, results, vad, ThreeWayPreservesTailAdapter(), Settings(), Cancellation(), logs_ok.append
        )
        self.assertIn("다음 회의는 내일 오후세시", " ".join(w.text for w in recovered_ok[1].words))
        self.assertTrue(any("STT_FALLBACK_ACCEPTED: segment_id=2 mode=3way" in m for m in logs_ok))

        # Untimed 2-way tail variant (repair_words creates a 12s envelope for the tail): 3-way still cannot wipe it!
        class UntimedTwoWayTailAdapter:
            def decode_batch(self, _, batch):
                if len(batch) == 2:
                    c1, c2 = batch
                    r1 = ThreeWayWipesTailAdapter().decode_batch(None, batch)[0]
                    seq = ["다음", "회의는", "내일", "오후세시"]
                    r2 = SttResult(
                        c2.segment_id,
                        tuple(Token(i + 1, 0.1) for i in range(len(seq))),
                        tuple(Word(None, None, w, (i,), 0.1) for i, w in enumerate(seq)),
                    )
                    return [r1, r2]
                return ThreeWayWipesTailAdapter().decode_batch(None, batch)

        logs_untimed = []
        recovered_untimed = recover_low_density_chunks(
            Path("unused.wav"), chunks, results, vad, UntimedTwoWayTailAdapter(), Settings(), Cancellation(), logs_untimed.append
        )
        self.assertIn("다음 회의는 내일 오후세시", " ".join(w.text for w in recovered_untimed[1].words))
        self.assertTrue(any("STT_FALLBACK_ACCEPTED: segment_id=2 mode=2way" in m for m in logs_untimed))

        # Interior collapse masked by neighboring child speech + stretched untimed "네" in last 8s MUST still be rejected!
        class NeighborBoundaryMaskAdapter:
            def decode_batch(self, _, batch):
                if len(batch) == 2:
                    return ThreeWayWipesTailAdapter().decode_batch(None, batch)
                c1, c2, c3 = batch
                r1 = LowDensityFallbackTests._make_result(c1.segment_id, c1.length, ["짧은", "앞문장", "일정안내", "전달드림", "추가내용", "강조설명"])
                # Pack 12 chars into the final 0.5s of child 2 ([15.5s, 16.0s]), inside +/-1.0s of child 3!
                r2 = SttResult(
                    c2.segment_id,
                    tuple(Token(i + 1, 0.1) for i in range(4)),
                    (
                        Word(1 * RATE, 3 * RATE, "중간부분보충안내", (0,), 0.1),
                        Word(4 * RATE, 6 * RATE, "진행순서확인사항", (1,), 0.1),
                        Word(int(7.4 * RATE), int(7.7 * RATE), "경계앞단어여섯자", (2,), 0.1),
                        Word(int(7.7 * RATE), c2.length, "직전추가네글자", (3,), 0.1),
                    ),
                )
                # Child 3 collapses interior 11 chars to a single untimed "네" (repair_words stretches it to [16s, 24s]).
                r3 = SttResult(c3.segment_id, (Token(1, 0.1),), (Word(None, None, "네", (0,), 0.1),))
                return [r1, r2, r3]

        logs_mask = []
        recovered_mask = recover_low_density_chunks(
            Path("unused.wav"), chunks, results, vad, NeighborBoundaryMaskAdapter(), Settings(), Cancellation(), logs_mask.append
        )
        self.assertIn("다음 회의는 내일 오후세시", " ".join(w.text for w in recovered_mask[1].words))
        self.assertTrue(any("STT_FALLBACK_ACCEPTED: segment_id=2 mode=2way" in m for m in logs_mask))

    def test_rejects_repetition_loop_even_when_all_word_timestamps_are_missing(self):
        # Exact reviewer round-2 repro #2:
        # "다음", "소식입니다" repeated 15 times (105 chars) with start_sample=None, end_sample=None.
        # repair_words merges the untimed run into a single Word containing spaces; guard MUST still reject it!
        chunks, results, vad, _ = self._four_24s_setup(["짧은", "누락"])

        class UntimedRepetitionAdapter:
            def decode_batch(self, _, batch):
                out = []
                # Split 15 repetitions evenly across children (105 alnum chars total)
                per_child = 15 // len(batch)
                rem = 15 % len(batch)
                for idx, ch in enumerate(batch):
                    count = per_child + (1 if idx < rem else 0)
                    seq = ["다음", "소식입니다"] * count
                    toks = tuple(Token(i + 1, 0.1) for i in range(len(seq)))
                    words = tuple(Word(None, None, w, (i,), 0.1) for i, w in enumerate(seq))
                    out.append(SttResult(ch.segment_id, toks, words))
                return out

        logs = []
        recovered = recover_low_density_chunks(
            Path("unused.wav"), chunks, results, vad, UntimedRepetitionAdapter(), Settings(), Cancellation(), logs.append
        )
        self.assertEqual(recovered[1], results[1])
        self.assertTrue(any("STT_FALLBACK_REJECTED: segment_id=2" in m for m in logs))

        # Also verify legitimate large numeric tokens (e.g. 100000000원) are NOT falsely flagged as glued loops.
        from transcription_pipeline.runner import _has_repetition_loop
        normal_num = (Word(0, RATE, "예산은 100000000원 규모로 책정되었습니다", (0,), 0.1),)
        self.assertFalse(_has_repetition_loop(normal_num))
        glued_loop = (Word(0, RATE, "소식입니다소식입니다소식입니다소식입니다", (0,), 0.1),)
        self.assertTrue(_has_repetition_loop(glued_loop))

    def test_recheck_reports_numeric_progress_only_when_candidates_exist(self):
        import io
        import os
        from contextlib import redirect_stderr
        from transcription_pipeline.progress import progress_request

        chunks, results, vad, _ = self._four_24s_setup(["짧은", "누락"])

        class DenseAdapter:
            def decode_batch(self, _, batch):
                return [
                    LowDensityFallbackTests._make_result(ch.segment_id, ch.length, [f"복구단어{k}" for k in range(10)])
                    for ch in batch
                ]

        buf = io.StringIO()
        old = os.environ.get("STTP_WEB_PROGRESS")
        os.environ["STTP_WEB_PROGRESS"] = "1"
        try:
            with progress_request("/tmp/out.json"), redirect_stderr(buf):
                recover_low_density_chunks(
                    Path("unused.wav"), chunks, results, vad, DenseAdapter(), Settings(), Cancellation(), lambda _: None
                )
            lines = [ln for ln in buf.getvalue().splitlines() if ln.startswith("STTP_PROGRESS ")]
            phases = [(ln.split()[2], int(ln.split()[3]), int(ln.split()[4])) for ln in lines]
            self.assertEqual(phases, [("recheck", 0, 1), ("recheck", 1, 1)])

            # Clean chunks (0 candidates) must NOT emit an empty recheck phase.
            buf_clean = io.StringIO()
            with progress_request("/tmp/out2.json"), redirect_stderr(buf_clean):
                recover_low_density_chunks(
                    Path("unused.wav"), chunks, results, vad, DenseAdapter(), Settings(), Cancellation(), lambda _: None,
                    skip_segment_ids={2},
                )
            self.assertEqual(buf_clean.getvalue(), "")
        finally:
            if old is None:
                os.environ.pop("STTP_WEB_PROGRESS", None)
            else:
                os.environ["STTP_WEB_PROGRESS"] = old


if __name__ == "__main__":
    unittest.main()
