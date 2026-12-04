"""Exercise the HTTP boundary using local synthetic PCM and scripted Vertex responses."""
from dataclasses import replace
from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import wave

import httpx

from long90_engine import EngineOptions, VertexConfig, run_long90_pipeline
from long90_guards_standalone import SegmentSlot
from run_long90 import main, write_outputs


class VertexFailureTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.wav = self.root / "synthetic.wav"
        with wave.open(str(self.wav), "wb") as out:
            out.setparams((1, 2, 16000, 0, "NONE", ""))
            out.writeframes(bytes(32000 * 15))
        self.slots = [SegmentSlot(s, s + 500, t) for s, t in
                      [(0, "one"), (1000, "two"), (7000, "three"), (13000, "four")]]
        self.opts = EngineOptions(workers=1, http_retries=1)

    def pipeline(self, post, *, headers=lambda *_: {}, slots=None, opts=None):
        with patch.object(httpx.Client, "post", side_effect=post):
            return run_long90_pipeline(run_id="test", wav_path=self.wav, base_segs=slots or self.slots,
                                       cfg=VertexConfig("private-project"), opts=opts or self.opts,
                                       headers_factory=headers, log=lambda _: None)

    @staticmethod
    def drafts(kwargs):
        parts = kwargs["json"]["contents"][0]["parts"]
        return [s["draft"] for s in json.loads(parts[1]["text"])["segments"]]

    @staticmethod
    def candidate(text):
        return httpx.Response(200, json={"candidates": [
            {"finishReason": "STOP", "content": {"parts": [{"text": text}]}}]})

    def test_broken_envelope_then_one_bad_half(self):
        def post(url, **kwargs):
            drafts = self.drafts(kwargs)
            if len(drafts) == 2:
                return httpx.Response(200, content=b"{")
            if drafts == ["two"]:
                return self.candidate("{")
            return self.candidate(json.dumps({"segments": [{"id": 0, "text": drafts[0] + " checked"}]}))

        result = self.pipeline(post)
        self.assertEqual([s["long90_text"] for s in result["segments"]],
                         ["one checked", "two", "three checked", "four checked"])
        self.assertIn("response_json", result["chunks"][0]["primary_reason"])
        self.assertIn("model_json", result["segments"][1]["fallback_reason"])
        self.assertEqual(result["summary"]["verification_status"], "partial_success")

    def test_invalid_shapes_and_invalid_segment_id(self):
        for reply in [httpx.Response(200, json=[]), httpx.Response(200, json={"candidates": [1]}),
                      httpx.Response(200, json={"candidates": [{"content": []}]}),
                      self.candidate('{"segments":[{"id":9,"text":"invalid"}]}')]:
            with self.subTest(reply=reply):
                result = self.pipeline(lambda *_a, **_kw: reply, slots=self.slots[:1])
                self.assertEqual(result["segments"][0]["source"], "whisper")
                self.assertEqual(result["summary"]["verification_status"], "failed")

    def test_transient_failure_and_timeout(self):
        responses = iter((httpx.Response(503), self.candidate('{"segments":[{"id":0,"text":"one ok"}]}')))
        result = self.pipeline(lambda *_a, **_kw: next(responses), slots=self.slots[:1],
                               opts=replace(self.opts, http_retries=2))
        self.assertEqual(result["segments"][0]["long90_text"], "one ok")
        self.assertEqual(result["summary"]["total_api_calls"], 2)
        self.assertEqual(result["chunks"][0]["calls"], 2)
        self.assertEqual(result["summary"]["unknown_usage_attempts"], 2)
        self.assertIsNone(result["summary"]["krw_2026"])
        def timeout(*args, **kwargs):
            raise httpx.ReadTimeout("private details")
        result = self.pipeline(timeout, slots=self.slots[:1])
        self.assertIn("ReadTimeout", result["segments"][0]["fallback_reason"])
        self.assertEqual(result["chunks"][0]["http_attempts"][0]["usage_issue"], "ReadTimeout")
        self.assertIsNone(result["summary"]["savings_vs_clova_pct"])
        write_outputs(self.root, result)
        comparison = (self.root / "long90_compare.txt").read_text(encoding="utf-8")
        self.assertIn("전체 비용 미확인", comparison)
        self.assertNotIn("None", comparison)

    def test_usage_on_rejected_response_and_partial_totals(self):
        rejected = {"promptFeedback": {"blockReason": "SAFETY"},
                    "usageMetadata": {"promptTokenCount": 1000, "totalTokenCount": 1000}}
        bad = self.pipeline(lambda *_a, **_kw: httpx.Response(200, json=rejected), slots=self.slots[:1])
        summary = bad["summary"]
        self.assertEqual(summary["unknown_usage_attempts"], 0)
        self.assertAlmostEqual(summary["krw_2026"], 1.001175, places=5)
        self.assertIsNotNone(summary["savings_vs_clova_pct"])
        responses = iter((httpx.Response(503, json=rejected),
                          httpx.Response(200, json={"usageMetadata": {"promptTokenCount": 500}})))
        result = self.pipeline(lambda *_a, **_kw: next(responses), slots=self.slots[:1],
                               opts=replace(self.opts, http_retries=2))
        self.assertEqual(result["summary"]["total_api_calls"], 2)
        self.assertEqual(result["summary"]["unknown_usage_attempts"], 1)
        self.assertAlmostEqual(result["summary"]["reported_krw_2026"], 1.5017625, places=5)
        self.assertIsNone(result["summary"]["cost_ratio_vs_clova_2026_pct"])

    def test_zero_missing_and_invalid_cost_inputs(self):
        for usage, status in [
            ({}, "unknown"), ({"totalTokenCount": 0}, "complete"),
            ({"promptTokenCount": False, "candidatesTokenCount": -1}, "unknown"),
            ({"promptTokenCount": 10, "totalTokenCount": 1}, "unknown"),
            ({"promptTokenCount": 10, "totalTokenCount": 10, "cachedContentTokenCount": 3}, "unknown"),
        ]:
            with self.subTest(usage=usage):
                body = {"promptFeedback": {"blockReason": "SAFETY"}, "usageMetadata": usage}
                r = self.pipeline(lambda *_a, **_kw: httpx.Response(200, json=body), slots=self.slots[:1])
                self.assertEqual(r["summary"]["cost_status"], status)
                self.assertEqual(r["summary"]["krw_2026"], 0 if status == "complete" else None)

    def test_job_errors_stop_queued_work(self):
        for status in (401, 403, 404):
            with self.subTest(status=status):
                calls = []
                def post(url, **kwargs):
                    calls.append(self.drafts(kwargs))
                    return httpx.Response(status, request=httpx.Request("POST", url))
                with self.assertRaisesRegex(RuntimeError, str(status)) as err:
                    self.pipeline(post)
                self.assertNotIn("private-project", str(err.exception))
                self.assertEqual(len(calls), 1)

    def test_credentials_failure_sends_no_audio(self):
        lookups = []
        def headers(*args):
            lookups.append(1)
            raise ValueError("private credential path")
        with self.assertRaisesRegex(RuntimeError, "credentials") as err:
            self.pipeline(lambda *_a, **_kw: self.fail("unexpected POST"), headers=headers)
        self.assertNotIn("private credential", str(err.exception))
        self.assertEqual(len(lookups), 1)

    def test_explicit_config_error_and_clip_specific_400(self):
        def bad_field(field):
            return httpx.Response(400, json={"error": {"details": [{"fieldViolations": [{"field": field}]}]}})
        with self.assertRaisesRegex(RuntimeError, "400"):
            self.pipeline(lambda *_a, **_kw: bad_field("generation_config.thinking_config"))
        def post(url, **kwargs):
            drafts = self.drafts(kwargs)
            if len(drafts) > 1:
                return bad_field("contents[0].parts[0].inline_data")
            return self.candidate(json.dumps({"segments": [{"id": 0, "text": drafts[0]}]}))
        result = self.pipeline(post)
        self.assertEqual(result["summary"]["verification_status"], "success")
        self.assertEqual(result["chunks"][0]["final_status"], "retry_full_ok")

    def test_cli_reports_job_error_without_new_result(self):
        draft = self.root / "draft.json"
        draft.write_text(json.dumps({"segments": [
            {"start_ms": 0, "end_ms": 500, "local_text": "word"}]}), encoding="utf-8")
        out = self.root / "out"
        stderr = io.StringIO()
        with (patch("run_long90.find_repo_root", return_value=self.root),
              patch("long90_engine.AdcHeaderFactory.__call__", return_value={}),
              patch.object(httpx.Client, "post", return_value=httpx.Response(401)),
              redirect_stderr(stderr)):
            code = main(["--audio", str(self.wav), "--whisper-json", str(draft), "--out-dir", str(out),
                         "--project-id", "private-project"])
        self.assertEqual(code, 1)
        self.assertIn("401", stderr.getvalue())
        self.assertNotIn("private-project", stderr.getvalue())
        self.assertFalse((out / "long90_result.json").exists())
        report = json.loads((out / "long90_aborted_report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["summary"]["total_api_calls"], 1)
        self.assertIsNone(report["summary"]["krw_2026"])
        self.assertEqual(report["http_attempts"][0]["http_status"], 401)

    def test_parallel_auth_failure_stops_retry_and_queue(self):
        first_post = threading.Event()
        fatal_handled = threading.Event()
        local = threading.local()
        calls = []
        close = httpx.Client.__exit__
        def exiting(client, *exc):
            try:
                return close(client, *exc)
            finally:
                if getattr(local, "fatal", False):
                    fatal_handled.set()
        def post(url, **kwargs):
            drafts = self.drafts(kwargs)
            calls.append(drafts)
            if drafts == ["one", "two"]:
                first_post.set()
                self.assertTrue(fatal_handled.wait(5))
                return httpx.Response(503)
            self.assertTrue(first_post.wait(5))
            local.fatal = True
            return httpx.Response(403, request=httpx.Request("POST", url))
        with patch.object(httpx.Client, "__exit__", exiting):
            with self.assertRaisesRegex(RuntimeError, "403"):
                self.pipeline(post, opts=replace(self.opts, workers=2, http_retries=2))
        self.assertCountEqual(calls, [["one", "two"], ["three"]])

    def test_read_timeout_triggers_immediate_half_split_while_503_still_retries(self):
        # 1) Primary ReadTimeout on splittable 2-seg chunk skips duplicate 90s retry -> immediate 45s half-split.
        seen_timeout = []

        def timeout_primary(url, **kwargs):
            drafts = self.drafts(kwargs)
            seen_timeout.append(drafts)
            if len(drafts) == 2:
                raise httpx.ReadTimeout("slow primary")
            return httpx.Response(200, json={
                "candidates": [{"finishReason": "STOP", "content": {"parts": [
                    {"text": json.dumps({"segments": [{"id": 0, "text": drafts[0] + " ok"}]})}]}}],
                "usageMetadata": {"promptTokenCount": 500, "candidatesTokenCount": 20, "totalTokenCount": 520},
            })

        res = self.pipeline(
            timeout_primary,
            slots=self.slots[:2],
            opts=replace(self.opts, http_retries=2, timeout_half_split=True, hedge_after_sec=0.0),
        )
        self.assertEqual(sum(1 for d in seen_timeout if len(d) == 2), 1)
        self.assertEqual(res["summary"]["total_api_calls"], 3)
        self.assertEqual(res["summary"]["unknown_usage_attempts"], 1)
        self.assertIsNone(res["summary"]["krw_2026"])
        self.assertEqual(res["chunks"][0]["final_status"], "retry_full_ok")
        self.assertEqual([s["long90_text"] for s in res["segments"]], ["one ok", "two ok"])

        # 2) HTTP 503 on the same 2-seg chunk still retries primary once without unnecessary half-split.
        seen_503 = []

        def flaky_503(url, **kwargs):
            drafts = self.drafts(kwargs)
            seen_503.append(drafts)
            if len(seen_503) == 1:
                return httpx.Response(503)
            return self.candidate(json.dumps({"segments": [
                {"id": i, "text": t + " ok"} for i, t in enumerate(drafts)]}))

        res_503 = self.pipeline(
            flaky_503,
            slots=self.slots[:2],
            opts=replace(self.opts, http_retries=2, timeout_half_split=True, hedge_after_sec=0.0),
        )
        self.assertEqual(len(seen_503), 2)
        self.assertFalse(res_503["chunks"][0]["retry_used"])
        self.assertEqual(res_503["chunks"][0]["final_status"], "primary_ok")

        # 3) Unsplittable 1-seg chunk still retries on ReadTimeout.
        seen_single = []

        def flaky_single_timeout(url, **kwargs):
            seen_single.append(self.drafts(kwargs))
            if len(seen_single) == 1:
                raise httpx.ReadTimeout("single slow")
            return self.candidate('{"segments":[{"id":0,"text":"one ok"}]}')

        res_single = self.pipeline(
            flaky_single_timeout,
            slots=self.slots[:1],
            opts=replace(self.opts, http_retries=2, timeout_half_split=True, hedge_after_sec=0.0),
        )
        self.assertEqual(len(seen_single), 2)
        self.assertEqual(res_single["segments"][0]["long90_text"], "one ok")

    def test_straggler_hedge_wins_and_records_unconfirmed_loser(self):
        release_primary = threading.Event()
        call_num = 0
        lock = threading.Lock()

        def slow_primary_fast_hedge(url, **kwargs):
            nonlocal call_num
            with lock:
                call_num += 1
                idx = call_num
            if idx == 1:
                release_primary.wait(5.0)
                return self.candidate('{"segments":[{"id":0,"text":"late primary"}]}')
            return httpx.Response(200, json={
                "candidates": [{"finishReason": "STOP", "content": {"parts": [
                    {"text": '{"segments":[{"id":0,"text":"hedge win"}]}'}]}}],
                "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 50, "totalTokenCount": 1050},
            })

        try:
            res = self.pipeline(
                slow_primary_fast_hedge,
                slots=self.slots[:1],
                opts=replace(
                    self.opts,
                    workers=1,
                    http_retries=1,
                    timeout_sec=5.0,
                    hedge_after_sec=0.05,
                    hedge_max_calls=1,
                    hedge_straggler_remaining=1,
                ),
            )
        finally:
            release_primary.set()

        summary = res["summary"]
        self.assertEqual(res["segments"][0]["long90_text"], "hedge win")
        self.assertEqual(summary["hedges_started"], 1)
        self.assertEqual(summary["hedges_won"], 1)
        self.assertEqual(summary["unconfirmed_hedge_calls"], 1)
        self.assertEqual(summary["total_api_calls"], 2)
        self.assertEqual(summary["unknown_usage_attempts"], 1)
        self.assertEqual(summary["http_errors"], 0)
        self.assertIsNone(summary["krw_2026"])
        self.assertGreater(summary["reported_krw_2026"], 0)
        write_outputs(self.root, res)
        compare = (self.root / "long90_compare.txt").read_text(encoding="utf-8")
        self.assertIn("hedges: 1/1 (unconfirmed=1)", compare)

    def test_hedge_waits_for_straggler_and_primary_beats_503_hedge(self):
        # 3 chunks: chunk 0 and 1 finish immediately, chunk 2 stalls -> straggler threshold (<=1) fires hedge;
        # hedge returns 503 quickly while primary finishes 200 -> primary wins with zero cancelled calls.
        hedge_returned = threading.Event()
        chunk2_calls = 0
        lock = threading.Lock()

        def post(url, **kwargs):
            nonlocal chunk2_calls
            drafts = self.drafts(kwargs)
            if drafts == ["four"]:
                with lock:
                    chunk2_calls += 1
                    idx = chunk2_calls
                if idx == 1:
                    self.assertTrue(hedge_returned.wait(5.0))
                    return httpx.Response(200, json={
                        "candidates": [{"finishReason": "STOP", "content": {"parts": [
                            {"text": '{"segments":[{"id":0,"text":"four primary"}]}'}]}}],
                        "usageMetadata": {"promptTokenCount": 400, "candidatesTokenCount": 10, "totalTokenCount": 410},
                    })
                hedge_returned.set()
                return httpx.Response(503)
            return httpx.Response(200, json={
                "candidates": [{"finishReason": "STOP", "content": {"parts": [
                    {"text": json.dumps({"segments": [{"id": i, "text": t} for i, t in enumerate(drafts)]})}]}}],
                "usageMetadata": {"promptTokenCount": 400, "candidatesTokenCount": 10, "totalTokenCount": 410},
            })

        res = self.pipeline(
            post,
            slots=self.slots,
            opts=replace(
                self.opts,
                workers=3,
                http_retries=1,
                timeout_sec=5.0,
                hedge_after_sec=0.05,
                hedge_max_calls=1,
                hedge_straggler_remaining=1,
            ),
        )
        summary = res["summary"]
        self.assertEqual(res["segments"][-1]["long90_text"], "four primary")
        self.assertEqual(summary["hedges_started"], 1)
        self.assertEqual(summary["hedges_won"], 0)
        self.assertEqual(summary["unconfirmed_hedge_calls"], 0)
        self.assertEqual(summary["total_api_calls"], 4)

    def test_double_timeout_hedge_reports_zero_wins_and_caps_timeout(self):
        hedge_seen = threading.Event()
        primary_timeouts: list[float] = []
        lock = threading.Lock()

        def post(url, **kwargs):
            drafts = self.drafts(kwargs)
            if len(drafts) == 2:
                with lock:
                    idx = len(primary_timeouts)
                    primary_timeouts.append(kwargs["timeout"].read)
                if idx == 0:
                    self.assertTrue(hedge_seen.wait(3.0))
                    raise httpx.ReadTimeout("primary slow")
                hedge_seen.set()
                raise httpx.ReadTimeout("hedge slow")
            return httpx.Response(200, json={
                "candidates": [{"finishReason": "STOP", "content": {"parts": [
                    {"text": json.dumps({"segments": [{"id": 0, "text": drafts[0] + " ok"}]})}]}}],
                "usageMetadata": {"promptTokenCount": 400, "candidatesTokenCount": 15, "totalTokenCount": 415},
            })

        res = self.pipeline(
            post,
            slots=self.slots[:2],
            opts=replace(
                self.opts,
                workers=1,
                http_retries=2,
                timeout_sec=1.0,
                timeout_half_split=True,
                hedge_after_sec=0.15,
                hedge_max_calls=1,
                hedge_straggler_remaining=1,
            ),
        )
        summary = res["summary"]
        self.assertEqual(len(primary_timeouts), 2)
        self.assertAlmostEqual(primary_timeouts[0], 1.0, places=2)
        self.assertLess(primary_timeouts[1], 0.90)
        self.assertEqual(summary["hedges_started"], 1)
        self.assertEqual(summary["hedges_won"], 0)
        self.assertEqual(summary["unconfirmed_hedge_calls"], 0)
        self.assertEqual(res["chunks"][0]["final_status"], "retry_full_ok")
        self.assertEqual([s["long90_text"] for s in res["segments"]], ["one ok", "two ok"])

    def test_late_straggler_skips_hedge_near_primary_deadline(self):
        chunk0_started = threading.Event()
        chunk1_done = threading.Event()

        def post(url, **kwargs):
            drafts = self.drafts(kwargs)
            if drafts == ["one", "two"]:
                chunk0_started.set()
                self.assertTrue(chunk1_done.wait(3.0))
                # Wait briefly so wait_for_hedge_slot wakes up with < min_hedge_window left, then finish.
                threading.Event().wait(0.05)
                return self.candidate('{"segments":[{"id":0,"text":"one"},{"id":1,"text":"two"}]}')
            self.assertTrue(chunk0_started.wait(3.0))
            # Hold chunk 1 until >0.42s of chunk 0's 0.60s timeout has elapsed (rem < 0.25s min window).
            threading.Event().wait(0.42)
            chunk1_done.set()
            return self.candidate('{"segments":[{"id":0,"text":"three"}]}')

        res = self.pipeline(
            post,
            slots=self.slots[:3],
            opts=replace(
                self.opts,
                workers=2,
                http_retries=1,
                timeout_sec=0.60,
                hedge_after_sec=0.10,
                hedge_max_calls=1,
                hedge_straggler_remaining=1,
            ),
        )
        self.assertEqual(res["summary"]["hedges_started"], 0)
        self.assertEqual(res["summary"]["total_api_calls"], 2)


if __name__ == "__main__":
    unittest.main()
