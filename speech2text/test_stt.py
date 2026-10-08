import math
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import numpy as np
import soundfile as sf
import torch

from main import document, generation_path, read_wav, score_words, selected_nll, split_ranges
from word_candidates import WordCompleter, parse_partial


class SttTests(unittest.TestCase):
    def test_audio_conversion_and_invalid_input(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "stereo.wav"
            sf.write(path, np.tile([.5, -.25], (4800, 1)), 48000, subtype="FLOAT")
            audio = read_wav(path)
            self.assertEqual(len(audio), 1600)
            np.testing.assert_allclose(audio[100:-100], .125, atol=1e-5)
            sf.write(path, np.array([float("nan")]), 16000, subtype="FLOAT")
            with self.assertRaises(ValueError):
                read_wav(path)
            with self.assertRaises(ValueError):
                read_wav(Path(folder) / "missing.wav")

    def test_partition_keeps_all_samples(self):
        self.assertEqual(split_ranges(400, [40, 120, 200], rate=10),
                         [(0, 122), (122, 202), (202, 352), (352, 400)])
        for count, ends in [(310, []), (620, [20]), (151, [1]), (149, [])]:
            chunks = split_ranges(count, ends, rate=10)
            self.assertEqual(chunks[0][0], 0)
            self.assertEqual(chunks[-1][1], count)
            self.assertTrue(all(0 < b - a <= 150 for a, b in chunks))
            self.assertTrue(all(a[1] == b[0] for a, b in zip(chunks, chunks[1:])))
            self.assertEqual(sum(b - a for a, b in chunks), count)

    def test_raw_nll_and_beam_ancestry(self):
        raw = (torch.tensor([[0., 0., 0.], [0., 2., 0.], [0., 0., 0.]]),
               torch.tensor([[0., 0., 0.], [0., 0., 0.], [0., 0., 3.]]), torch.ones(3, 3))
        out = SimpleNamespace(sequences=torch.tensor([[9, 8, 1, 2]]), logits=raw,
                              beam_indices=torch.tensor([[1, 2, -1]]))
        prefix, ids, path = generation_path(out, eos=2)
        self.assertEqual(prefix, [9, 8])
        np.testing.assert_allclose(selected_nll(path, ids),
            [math.log(1 + 2 * math.exp(-2)), math.log(1 + 2 * math.exp(-3))], atol=1e-6)
        logits = torch.tensor([[0., math.log(3), math.log(6)]])
        self.assertAlmostEqual(selected_nll(logits, [1])[0], -math.log(.3), places=6)
        with self.assertRaisesRegex(ValueError, "without EOS"):
            generation_path(out, eos=7)
        with self.assertRaises(ValueError):
            selected_nll(torch.tensor([[float("nan"), 0.]]), [0])

    def test_utf8_fragments_and_shared_token(self):
        ko = "안녕".encode("utf-8")
        pieces = [b" ", ko[:2], ko[2:3], ko[3:5], ko[5:], b"  ", b"world", b"!"]
        words, mean, _ = score_words(" 안녕  world!", pieces, [99., 1., 3., 2., 4., 99., 5., 7.])
        self.assertEqual([w["top_n"][0]["text"] for w in words], ["안녕", "world!"])
        self.assertEqual([w["token_count"] for w in words], [4, 2])
        self.assertEqual([w["nll"] for w in words], [2.5, 6.])
        self.assertAlmostEqual(mean, 22 / 6)
        self.assertTrue(all(w["top_n"][0]["completion_mass"] is None for w in words))
        words, mean, spans = score_words("alpha beta gamma", [b"alpha beta", b" gamma"], [1., 3.])
        self.assertEqual([w["nll"] for w in words], [1., 1., 3.])
        self.assertEqual(mean, 2.)
        self.assertEqual(spans[1], (0, 0, b"alpha "))
        words, _, _ = score_words("Can't pay 21.", [b"Can", b"'t", b" pay", b" 21", b"."], [1.] * 5)
        self.assertEqual([w["top_n"][0]["text"] for w in words], ["Can't", "pay", "21."])
        self.assertEqual(score_words("   ", [b"   "], [9.]), ([], None, []))
        with self.assertRaises(ValueError):
            score_words("wrong", [b"different"], [1.])

    def test_low_half_odd_ties_single_and_empty(self):
        segments = [{"id": i, "text": str(i), "nll": value, "words": []}
                    for i, value in enumerate([1., 3., 3., 2., 2.])]
        result = document({}, segments)
        self.assertEqual([s["id"] for s in result["segments"] if s["low_confidence"]], [1, 2, 3])
        self.assertEqual(result["text"], "0 1 2 3 4")
        self.assertTrue(document({}, segments[:1])["segments"][0]["low_confidence"])
        empty = {"id": 5, "text": "", "nll": None, "words": []}
        self.assertFalse(document({}, [empty])["segments"][0]["low_confidence"])
        self.assertEqual(document({}, [])["text"], "")

    def test_partial_utf8_and_boundaries(self):
        b = " 같이".encode()
        self.assertEqual(parse_partial(b[:3], b" "), ("partial", None))
        self.assertEqual(parse_partial(b, b" "), ("open", "같이"))
        self.assertEqual(parse_partial(b + b" " + b"\xea", b" "), ("complete", "같이"))
        self.assertEqual(parse_partial(b"bad", b" "), ("invalid", None))
        self.assertEqual(parse_partial(b" \xff", b" "), ("invalid", None))
        self.assertEqual(parse_partial(b"alpha beta next", b"alpha "), ("complete", "beta"))

    def test_boundary_mass_original_order_and_forced_path(self):
        class Cache:
            def batch_select_indices(self, indices):
                pass

        class Fake(WordCompleter):
            def next_logits(self, encoder, input_ids, cache=None):
                probs = []
                for row in input_ids.tolist():
                    last = row[-1]
                    probs.append([.2, .5, 0., .2, 0., .1] if last == 99 else
                                 [0., 0., .25, .25, .25, .25] if last == 0 else [0., 0., 0., 0., 0., 1.])
                return torch.tensor(probs).log(), Cache()

        f = Fake(None, "cpu", [b"a", b"b", b"c", b" ", b" next"], 5, beam=4, topk=5, max_tokens=3)
        rows = f.complete(None, [99], b"", [0], "a", 3)
        self.assertEqual([c["text"] for c in rows], ["a", "b", "ac"])
        np.testing.assert_allclose([c["completion_mass"] for c in rows], [.15, .5, .05], atol=1e-6)
        self.assertAlmostEqual(sum(c["completion_mass"] for c in rows), .7, places=6)
        # Original is retained even when the alternative wins top-k and beam pruning.
        f.beam = f.topk = 1
        self.assertEqual(f.complete(None, [99], b"", [0], "a", 3)[0]["text"], "a")


if __name__ == "__main__":
    unittest.main()
