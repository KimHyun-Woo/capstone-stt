"""Check the actual PCM sent by the standalone worker against its offline plan."""
import io
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
import wave

from long90_engine import EngineOptions, VertexConfig, _make_seg_payloads, run_long90_pipeline
from long90_guards_standalone import SegmentSlot


class WindowTests(unittest.TestCase):
    def exercise(self, ranges, frames, *, cap=105, gaps=False, reject=False):
        segs = [SegmentSlot(s, e, f"draft number {i}") for i, (s, e) in enumerate(ranges)]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.wav"
            with wave.open(str(path), "wb") as wav:
                wav.setparams((1, 2, 16000, 0, "NONE", ""))
                block = bytes(32000)
                for _ in range(frames // 16000):
                    wav.writeframesraw(block)
                wav.writeframesraw(block[:2 * (frames % 16000)])
            args = dict(run_id="test", wav_path=path, base_segs=segs, cfg=VertexConfig("dummy"),
                        opts=EngineOptions(max_chunk_sec=cap, enable_gap_slots=gaps, workers=1),
                        log=lambda _: None)
            plan = run_long90_pipeline(**args, dry_run=True)
            calls = {}

            def capture(cfg, headers, *, wav_bytes, cache_key, ch_segs, clip_start_ms, duration_ms, **kw):
                with wave.open(io.BytesIO(wav_bytes)) as clip:
                    size = clip.getnframes()
                self.assertLessEqual(size, int(Decimal(str(cap)) * 16000))
                self.assertEqual(size, duration_ms * 16)
                self.assertGreater(size, 0)
                self.assertLessEqual(clip_start_ms, ch_segs[0].start_ms)
                self.assertGreaterEqual((clip_start_ms + duration_ms) * 16,
                                        min(frames, max(s.end_ms for s in ch_segs) * 16))
                for item in _make_seg_payloads(ch_segs, clip_start_ms, duration_ms):
                    self.assertLess(item["rel_start_sec"], item["rel_end_sec"])
                    self.assertLessEqual(item["rel_end_sec"], size / 16000)
                calls[cache_key] = (clip_start_ms, size, len(ch_segs))
                items = [{"id": i, "text": s.local_text} for i, s in enumerate(ch_segs)]
                return dict(finish_reason="STOP", elapsed_ms=1,
                            segments=[] if reject and "_h" not in cache_key else items)

            result = run_long90_pipeline(**args, headers_factory=lambda *_: {}, call_fn=capture)
            for i, (p, r) in enumerate(zip(plan["chunks"], result["chunks"], strict=True)):
                start, size, _ = calls[f"test_c{i:02d}"]
                for row in [p, r]:
                    self.assertEqual(round(row["clip_start_s"] * 16000), start * 16)
                    self.assertEqual(round(row["clip_end_s"] * 16000), start * 16 + size)
                    self.assertEqual(round(row["dur_s"] * 16000), size)
            aligned = result["segments"]
            self.assertEqual([s["segment_id"] for s in aligned], list(range(1, len(aligned) + 1)))
            self.assertEqual([(s["start_ms"], s["end_ms"], s["long90_text"]) for s in aligned if not s["is_gap"]],
                             [(s.start_ms, s.end_ms, s.local_text) for s in segs])
            return calls

    def test_exact_cap_and_short_tail_one_ms_over(self):
        ranges = [(i * 15000, (i + 1) * 15000) for i in range(7)]
        calls = self.exercise(ranges, 105000 * 16)
        self.assertEqual(len(calls), 1)
        calls = self.exercise(ranges + [(105000, 105001)], 105001 * 16)
        self.assertEqual(len(calls), 2)

    def test_fifty_minutes_with_ten_seconds_of_speech(self):
        calls = self.exercise([(1500000, 1510000)], 3000 * 16000)
        _, frames, _ = calls["test_c00"]
        self.assertLessEqual(frames, 14 * 16000)

    def test_internal_gap_and_custom_cap(self):
        calls = self.exercise([(10000, 13000), (22000, 25000)], 40 * 16000, cap=18)
        self.assertEqual(len(calls), 2)
        self.exercise([(10000, 13000), (22000, 25000)], 40 * 16000, cap=7, gaps=True)

    def test_fractional_last_millisecond(self):
        calls = self.exercise([(0, 1100)], 17600 - 3, cap=1.1)
        self.assertEqual(calls["test_c00"][1], 17597)
        self.exercise([(0, 1001)], 16016, cap=1.001)

    def test_nested_segments_keep_covering_audio(self):
        calls = self.exercise([(0, 18000), (1000, 4000), (10000, 12000), (18000, 22000)],
                              22000 * 16, cap=20, gaps=True, reject=True)
        self.assertEqual(calls["test_c00"][2], 3)

    def test_retry_near_time_midpoint(self):
        calls = self.exercise([(0, 2000), (2000, 3000), (3000, 4000), (4000, 14000), (14000, 30000)],
                              30 * 16000, reject=True)
        self.assertEqual(calls["test_c00_h0"][2], 4)

    def test_oversized_indivisible_draft(self):
        with self.assertRaisesRegex(ValueError, "max_chunk_sec"):
            self.exercise([(0, 5001)], 5001 * 16, cap=5)


if __name__ == "__main__":
    unittest.main()
