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
from run_long90 import write_outputs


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


if __name__ == "__main__":
    test_whisper_json_loaders()
    test_recovery_safety_and_dedup()
    test_full_pipeline_mock_and_cli_dry_run()
    print("ALL_STANDALONE_LONG90_ENGINE_AND_CLI_TESTS_PASSED")
