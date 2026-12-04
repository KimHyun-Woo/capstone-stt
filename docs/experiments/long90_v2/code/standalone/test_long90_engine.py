"""Zero-KRW unit & mock integration tests for `long90_engine.py` and `run_long90.py`.

Runs with Python standard library only (no Vertex calls, no GPU, no external packages):
  python docs/experiments/long90_v2/code/standalone/test_long90_engine.py
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import wave

sys.path.insert(0, str(Path(__file__).resolve().parent))

from long90_engine import (
    EngineOptions,
    VertexConfig,
    group_segments_into_chunks,
    load_segments_from_whisper_json,
    process_chunk_with_recovery,
    run_long90_pipeline,
)
from long90_guards_standalone import SegmentSlot
from run_long90 import resolve_ffmpeg, write_outputs


def _write_silence_wav(path: Path, dur_sec: float = 120.0) -> None:
    sr = 16000
    n_frames = int(round(sr * dur_sec))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x00\x00" * n_frames)


def _fake_rec(
    texts: list[str],
    *,
    finish_reason: str | None = "STOP",
    parse_error: str | None = None,
    block_reason: str | None = None,
    out_tok: int = 120,
) -> dict:
    return {
        "duration_ms": 90000,
        "elapsed_ms": 5000.0,
        "block_reason": block_reason,
        "finish_reason": finish_reason,
        "parse_error": parse_error,
        "prompt_tokens": 3000,
        "audio_tokens": 2250,
        "text_tokens": 750,
        "output_tokens": out_tok,
        "thoughts_tokens": 0,
        "n_segs": len(texts),
        "segments": [{"id": i, "text": t} for i, t in enumerate(texts)],
    }


def test_whisper_json_loaders() -> None:
    # 1) Raw speech2text-v2 word-level doc (>15s single seg should smart-split into <=15s)
    words = []
    for i in range(24):
        t0 = i * 1.0
        words.append({"start_sec": t0, "end_sec": t0 + 0.9, "text": f"단어{i}." if i == 11 else f"단어{i}"})
    raw_v2 = {
        "vad_regions": [{"start_sec": 0.0, "end_sec": 11.9}, {"start_sec": 12.1, "end_sec": 24.0}],
        "segments": [{"segment_id": 1, "words": words}],
    }
    slots = load_segments_from_whisper_json(raw_v2, max_seg_sec=15.0)
    assert len(slots) == 2, slots
    assert all((s.end_ms - s.start_ms) <= 15001 for s in slots), slots

    # 2) web-service result.json format
    web_doc = {
        "segments": [
            {"segment_id": 1, "start_ms": 0, "end_ms": 12000, "local_text": "첫 번째 문장입니다."},
            {"segment_id": 2, "start_ms": 12500, "end_ms": 25000, "local_text": "두 번째 문장입니다."},
        ]
    }
    slots2 = load_segments_from_whisper_json(web_doc)
    assert len(slots2) == 2 and slots2[0].local_text == "첫 번째 문장입니다.", slots2


def test_recovery_safety_and_dedup() -> None:
    with tempfile.TemporaryDirectory(prefix="long90-test-") as td:
        wav_path = Path(td) / "sample.wav"
        _write_silence_wav(wav_path, dur_sec=95.0)
        segs = [
            SegmentSlot(
                i * 15000,
                (i + 1) * 15000 - 200,
                f"오늘은 세그먼트{i} 구간에서 음향 신호 처리와 주파수 분석 개념을 차근차근 설명합니다.",
            )
            for i in range(6)
        ]
        cfg = VertexConfig(project_id="dummy-project")
        opts = EngineOptions(safety_half_retries=1)

        # Case A: Primary hits SAFETY -> half-split -> h1 hits SAFETY once then recovers on retry!
        call_counts: dict[str, int] = {}

        def fake_safety_then_recover(cfg, hf, *, cache_key, ch_segs, **kwargs):
            call_counts[cache_key] = call_counts.get(cache_key, 0) + 1
            if cache_key.endswith("_c00"):
                return _fake_rec([], finish_reason=None, block_reason="SAFETY", out_tok=400)
            if cache_key.endswith("_h1") and call_counts[cache_key] == 1:
                return _fake_rec([], finish_reason=None, block_reason="SAFETY", out_tok=200)
            return _fake_rec([s.local_text + " 복원" for s in ch_segs])

        res = process_chunk_with_recovery(
            cfg,
            lambda u, p: {},
            run_id="t1",
            ci=0,
            ch_segs=segs,
            wav_path=wav_path,
            s_ms=0,
            e_ms=90000,
            ctx_before="",
            ctx_after="",
            cache_dir=None,
            opts=opts,
            call_fn=fake_safety_then_recover,
        )
        assert not res["primary_ok"] and res["primary_reason"] == "prompt_blocked:SAFETY", res
        assert res["final_status"] == "retry_full_ok", res
        assert call_counts["t1_c00_h1"] == 2, call_counts
        assert all(t.endswith("복원") for t in res["final_texts"]), res["final_texts"]

        # Case B: Whisper repetition loop cleaned up by Gemini -> passes 1st try via v3 dedup guard
        loop_segs = [
            SegmentSlot(0, 15000, "소리를 측정하는데 " + "반복 환각 루프 " * 18),
            SegmentSlot(15000, 30000, "반복 환각 루프 " * 20),
            SegmentSlot(30000, 45000, "정상 문장이 여기 들어 있습니다 세그먼트3입니다."),
            SegmentSlot(45000, 60000, "정상 문장이 여기 들어 있습니다 세그먼트4입니다."),
        ]

        def fake_clean_loop(cfg, hf, *, ch_segs, **kwargs):
            return _fake_rec(
                [
                    "소리를 측정하는데 기준 레벨이 있습니다.",
                    "전체적으로 듣는 소리의 기준은 0 dB입니다.",
                    "정상 문장이 여기 들어 있습니다 세그먼트3입니다.",
                    "정상 문장이 여기 들어 있습니다 세그먼트4입니다.",
                ]
            )

        res_b = process_chunk_with_recovery(
            cfg,
            lambda u, p: {},
            run_id="t2",
            ci=0,
            ch_segs=loop_segs,
            wav_path=wav_path,
            s_ms=0,
            e_ms=60000,
            ctx_before="",
            ctx_after="",
            cache_dir=None,
            opts=opts,
            call_fn=fake_clean_loop,
        )
        assert res_b["primary_ok"] and res_b["final_status"] == "primary_ok" and not res_b["retry_used"], res_b

        # Case C: Partial recovery when h1 fails HTTP_ERROR -> h0 adopted, h1 falls back to draft
        def fake_partial(cfg, hf, *, cache_key, ch_segs, **kwargs):
            if cache_key.endswith("_c00"):
                return _fake_rec([s.local_text if i < 2 else "" for i, s in enumerate(ch_segs)])
            if cache_key.endswith("_h0"):
                return _fake_rec([s.local_text + " 좌복구" for s in ch_segs])
            return _fake_rec([], finish_reason="HTTP_ERROR", parse_error="http_exc:ReadTimeout", out_tok=0)

        res_c = process_chunk_with_recovery(
            cfg,
            lambda u, p: {},
            run_id="t3",
            ci=0,
            ch_segs=segs,
            wav_path=wav_path,
            s_ms=0,
            e_ms=90000,
            ctx_before="",
            ctx_after="",
            cache_dir=None,
            opts=opts,
            call_fn=fake_partial,
        )
        assert res_c["final_status"] == "retry_partial_ok", res_c
        assert all(t.endswith("좌복구") for t in res_c["final_texts"][:3])
        assert res_c["final_texts"][3:] == [s.local_text for s in segs[3:]]


def test_full_pipeline_mock_and_cli_dry_run() -> None:
    with tempfile.TemporaryDirectory(prefix="long90-cli-") as td:
        td_path = Path(td)
        wav_path = td_path / "demo_lecture.wav"
        _write_silence_wav(wav_path, dur_sec=110.0)

        # Include an 8s Whisper gap between seg 1 and seg 2 to verify pre-chunking gap insertion
        wdoc = {
            "segments": [
                {"segment_id": 1, "start_ms": 0, "end_ms": 14000, "local_text": "첫 번째 강의 구간에서는 소리의 압력 변화 원리를 소개합니다."},
                {"segment_id": 2, "start_ms": 22000, "end_ms": 36000, "local_text": "공백 뒤 두 번째 구간에서는 데시벨과 로그 스케일 정의를 설명합니다."},
                {"segment_id": 3, "start_ms": 36500, "end_ms": 51000, "local_text": "세 번째 강의 구간에서는 청각 가청 주파수 대역을 다룹니다."},
                {"segment_id": 4, "start_ms": 51500, "end_ms": 66000, "local_text": "네 번째 강의 구간에서는 음량과 물리적 진폭 차이를 비교합니다."},
                {"segment_id": 5, "start_ms": 66500, "end_ms": 81000, "local_text": "다섯 번째 강의 구간에서는 등가청 곡선 그래프 해석을 진행합니다."},
                {"segment_id": 6, "start_ms": 81500, "end_ms": 96000, "local_text": "여섯 번째 강의 구간에서는 고음과 저음의 감도 차이를 살펴봅니다."},
                {"segment_id": 7, "start_ms": 96500, "end_ms": 109000, "local_text": "마지막 강의 구간에서는 오늘 핵심 내용을 요약하고 질문받습니다."},
            ]
        }
        wjson = td_path / "whisper_v2.json"
        wjson.write_text(json.dumps(wdoc, ensure_ascii=False), encoding="utf-8")

        # 1) Mock full pipeline with gap slots enabled
        base_segs = load_segments_from_whisper_json(wdoc)
        opts = EngineOptions(enable_gap_slots=True, min_gap_ms=4000, workers=2)
        res = run_long90_pipeline(
            run_id="demo",
            wav_path=wav_path,
            base_segs=base_segs,
            cfg=VertexConfig(project_id="dummy-project"),
            opts=opts,
            dry_run=False,
            log=lambda _m: None,
            headers_factory=lambda u, p: {},
            call_fn=lambda cfg, hf, *, ch_segs, **kw: _fake_rec(
                ["공백 복구 문장입니다." if s.is_gap else s.local_text for s in ch_segs]
            ),
        )
        assert res["summary"]["n_gap_slots"] == 1, res["summary"]
        assert res["summary"]["n_total_segs"] == 8, res["summary"]
        assert res["segments"][1]["is_gap"] and res["segments"][1]["long90_text"] == "공백 복구 문장입니다."

        out_dir = td_path / "out"
        out_dir.mkdir()
        write_outputs(out_dir, res)
        for fname in ("long90_report.json", "long90_result.json", "long90_transcript.txt", "long90_compare.txt"):
            assert (out_dir / fname).is_file(), fname

        # 2) Real CLI subprocess --dry-run (0 KRW, no google-auth needed)
        cli = Path(__file__).resolve().parent / "run_long90.py"
        proc = subprocess.run(
            [
                sys.executable,
                str(cli),
                "--audio",
                str(wav_path),
                "--whisper-json",
                str(wjson),
                "--out-dir",
                str(td_path / "cli_out"),
                "--enable-gap-slots",
                "--dry-run",
            ],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stderr
        plan = json.loads(proc.stdout)
        assert plan["dry_run"] is True and plan["n_gap_slots"] == 1 and plan["primary_chunks"] >= 1, plan


def test_selective_empty_speech_recovery() -> None:
    with tempfile.TemporaryDirectory() as td:
        wav = Path(td) / "test.wav"
        _write_silence_wav(wav, dur_sec=8)
        drafts = ["아닙니다", "30", "한지민", "", "파이프 라인", "오늘 마무리합니다"]
        slots = [SegmentSlot(i * 1000, (i + 1) * 1000, t, is_gap=(i == 3)) for i, t in enumerate(drafts)]

        def run(outputs, *, segments=slots, retry=False, **options):
            def respond(cfg, hf, *, cache_key, ch_segs, **kw):
                if retry and "_h" not in cache_key:
                    return _fake_rec([], finish_reason=None, block_reason="SAFETY")
                return _fake_rec([outputs[s.start_ms // 1000] for s in ch_segs])
            return run_long90_pipeline(run_id="test", wav_path=wav, base_segs=segments,
                                       cfg=VertexConfig("test"), opts=EngineOptions(**options),
                                       headers_factory=lambda *_: {}, call_fn=respond, log=lambda _: None)

        outputs = ["", " \t", "", "", "파이프라인", drafts[-1]]
        for retry in (False, True):
            r = run(outputs, retry=retry)
            rows = r["segments"]
            assert [s["long90_text"] for s in rows] == drafts[:4] + outputs[4:]
            assert [s["fallback_reason"] for s in rows] == ["empty_speech"] * 3 + [None] * 3
            assert [s["source"] for s in rows] == ["whisper"] * 3 + ["gemini"] * 3
            assert r["summary"]["empty_speech_restored"] == 3
            assert r["summary"]["total_api_calls"] == (3 if retry else 1)
            assert r["chunks"][0]["final_status"] == ("retry_partial_ok" if retry else "primary_partial_ok")

        # An isolated long omission must not discard an independently valid short edit.
        long_draft = "이 구간은 확인한 원문으로 보존해야 하는 긴 발화입니다. " * 4
        pair = [SegmentSlot(0, 1000, long_draft), SegmentSlot(1000, 2000, "설멍")]
        r = run(["", "설명"], segments=pair)
        assert [s["long90_text"] for s in r["segments"]] == [long_draft, "설명"]
        assert r["summary"]["total_api_calls"] == 1

        # Restore a shifted phrase to its original timestamp exactly once, even across chunks.
        pair = [SegmentSlot(0, 1000, "금액은"), SegmentSlot(1000, 2000, "30")]
        for texts, expected, note in [
            (["금액은 30", ""], "금액은", "boundary_realigned"),
            (["금액은 300", ""], "금액은 300", None),
            (["예상액은 30", ""], "예상액은 30", "boundary_review"),
        ]:
            rows = run(texts, segments=pair, max_chunk_sec=1)["segments"]
            assert [s["long90_text"] for s in rows] == [expected, "30"]
            assert rows[0]["boundary_note"] == note
        pair = [SegmentSlot(0, 1000, "30"), SegmentSlot(1000, 2000, "금액은")]
        rows = run(["", "30 금액은"], segments=pair)["segments"]
        assert [s["long90_text"] for s in rows] == ["30", "금액은"]
        repeated = [SegmentSlot(0, 1000, "다시 30"), SegmentSlot(1000, 2000, "30")]
        rows = run(["다시 30", ""], segments=repeated)["segments"]
        assert [s["long90_text"] for s in rows] == ["다시 30", "30"]

        # Quoted moved phrase is still realigned, and sandwiched cases preserve boundary notes.
        quoted = [SegmentSlot(0, 1000, "금액은"), SegmentSlot(1000, 2000, "30")]
        rows = run(['금액은 "30"', ""], segments=quoted)["segments"]
        assert [s["long90_text"] for s in rows] == ["금액은", "30"]
        assert rows[0]["boundary_note"] == "boundary_realigned"

        sandwiched = [
            SegmentSlot(0, 1000, "앞말"),
            SegmentSlot(1000, 2000, "중간"),
            SegmentSlot(2000, 3000, "뒷말"),
        ]
        rows = run(["", "앞말 중간 뒷말", ""], segments=sandwiched)["segments"]
        assert rows[1]["boundary_note"] == "boundary_review"

        rows = run(["", "앞말 중간", "뒷말"], segments=sandwiched)["segments"]
        assert rows[1]["long90_text"] == "중간" and rows[1]["boundary_note"] == "boundary_realigned"


def test_all_blank_retry_option_validation_and_dry_run_rates() -> None:
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        wav = td_path / "short.wav"
        _write_silence_wav(wav, dur_sec=60.0)
        short_segs = [
            SegmentSlot(i * 5000, i * 5000 + 4000, t)
            for i, t in enumerate(["네 맞아요", "그렇습니다", "알겠습니다", "다음으로", "넘어가죠"])
        ]

        # 1) All-blank short speech chunk MUST trigger half-split retry instead of silently falling back
        def blank_then_recover(cfg, hf, *, cache_key, ch_segs, **kw):
            if "_h" not in cache_key:
                return _fake_rec(["" for _ in ch_segs])
            return _fake_rec([s.local_text + "!" for s in ch_segs])

        res = run_long90_pipeline(
            run_id="blank",
            wav_path=wav,
            base_segs=short_segs,
            cfg=VertexConfig("test"),
            opts=EngineOptions(workers=1),
            headers_factory=lambda *_: {},
            call_fn=blank_then_recover,
            log=lambda _: None,
        )
        assert res["chunks"][0]["retry_used"] is True, res["chunks"][0]
        assert res["chunks"][0]["final_status"] == "retry_full_ok", res["chunks"][0]
        assert res["summary"]["total_api_calls"] == 3, res["summary"]
        assert all(s["long90_text"].endswith("!") for s in res["segments"])

        # 2) Invalid options fail fast with ValueError
        for bad_opts in [
            EngineOptions(min_gap_ms=0),
            EngineOptions(min_gap_ms=499),
            EngineOptions(timeout_sec=0),
            EngineOptions(workers=0),
            EngineOptions(http_retries=0),
            EngineOptions(hedge_after_sec=-1.0),
            EngineOptions(hedge_max_calls=-1),
            EngineOptions(hedge_straggler_remaining=-1),
            EngineOptions(safety_half_retries=-1),
        ]:
            try:
                run_long90_pipeline(
                    run_id="bad", wav_path=wav, base_segs=short_segs, cfg=None, opts=bad_opts, dry_run=True
                )
                raise AssertionError(f"Expected ValueError for {bad_opts}")
            except ValueError:
                pass

        # 2b) LPT scheduling orders heaviest speech chunk first while preserving chronological output
        from long90_engine import _chunk_work_order

        lpt_segs = [
            SegmentSlot(0, 1000, "짧음"),
            SegmentSlot(8000, 22000, "이 구간은 두 번째 청크이지만 오디오 길이와 글자 수가 훨씬 길어서 가장 무거운 작업입니다."),
            SegmentSlot(30000, 35000, "중간 길이 세그먼트입니다."),
        ]
        lpt_chunks = group_segments_into_chunks(lpt_segs, target_sec=90.0, max_sec=105.0, gap_ms=4000, audio_end_ms=60000)
        assert _chunk_work_order(lpt_chunks, [(0, 3500), (5500, 24500), (27500, 37500)]) == [1, 2, 0]

        res_lpt = run_long90_pipeline(
            run_id="lpt",
            wav_path=wav,
            base_segs=lpt_segs,
            cfg=VertexConfig("test"),
            opts=EngineOptions(workers=2, min_gap_ms=4000),
            headers_factory=lambda *_: {},
            call_fn=lambda cfg, hf, *, ch_segs, **kw: _fake_rec([s.local_text for s in ch_segs]),
            log=lambda _: None,
        )
        assert [s["chunk"] for s in res_lpt["segments"]] == [0, 1, 2]
        assert [c["chunk"] for c in res_lpt["chunks"]] == [0, 1, 2]

        # 3) Explicit nonexistent --ffmpeg raises FileNotFoundError instead of silent PATH fallback
        try:
            resolve_ffmpeg(td_path, {}, str(td_path / "missing_ffmpeg.exe"), None)
            raise AssertionError("Expected FileNotFoundError for missing --ffmpeg")
        except FileNotFoundError:
            pass

        # 4) --dry-run est_krw_2026 scales with configured Vertex pricing rates
        p1 = run_long90_pipeline(
            run_id="rate1", wav_path=wav, base_segs=short_segs, cfg=None, opts=EngineOptions(), dry_run=True
        )
        p2 = run_long90_pipeline(
            run_id="rate2",
            wav_path=wav,
            base_segs=short_segs,
            cfg=None,
            opts=EngineOptions(in_usd_per_1m=1.50, out_usd_per_1m=7.50),
            dry_run=True,
        )
        assert abs(p2["est_krw_2026"] - p1["est_krw_2026"] * 2.0) <= 0.2, (p1["est_krw_2026"], p2["est_krw_2026"])


if __name__ == "__main__":
    test_selective_empty_speech_recovery()
    test_all_blank_retry_option_validation_and_dry_run_rates()
    test_whisper_json_loaders()
    test_recovery_safety_and_dedup()
    test_full_pipeline_mock_and_cli_dry_run()
    print("ALL_STANDALONE_LONG90_ENGINE_AND_CLI_TESTS_PASSED")
