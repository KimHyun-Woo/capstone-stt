import io
import json
import wave
from uuid import uuid4

import pytest
from test_comparison import _local_hybrid_result

from stt_service.adapters.engines.clova import render_batch_wav
from stt_service.clova_batch_compare import compare_targets, export_clips, main
from stt_service.domain.clova import ClovaAttempt, ClovaTarget, ClovaWindow
from stt_service.domain.clova_batch import plan_clips
from stt_service.domain.models import ServiceError
from stt_service.domain.transcript_v2 import V2Region


def target(i, start, end):
    return ClovaTarget(window_id=f"w{i:04d}", segment_id=str(i), start_ms=start, end_ms=end)


def test_three_hour_timeline_respects_cap_and_counts_only_selected_speech():
    # Three clusters of selected speech; the final segment ends exactly at three hours.
    targets = [
        target(group * 40 + index + 1, start + index * 15_000, start + (index + 1) * 15_000)
        for group, start in enumerate((0, 3_600_000, 10_200_000))
        for index in range(40)
    ]
    plans = compare_targets([t.segment_id for t in targets], targets, [])
    assert plans["individual"].length_counts == (120, 0, 0, 0, 0)
    batch = plans["concatenated"]
    assert (batch.requests, batch.longest_ms, batch.max_segments) == (6, 300_000, 20)
    assert batch.length_counts == (0, 0, 0, 0, 6)
    assert batch.units == plans["individual"].units == 120


def test_distribution_counts_silence_in_duration_only():
    targets = [target(1, 0, 15000), target(2, 16000, 31000)]
    speech = [V2Region(start_sec=0, end_sec=15), V2Region(start_sec=16, end_sec=31)]
    plans = compare_targets(["1", "2"], targets, speech)
    assert plans["continuous"].length_counts == (0, 0, 1, 0, 0)
    assert plans["concatenated"].length_counts == (0, 1, 0, 0, 0)
    assert plans["continuous"].max_segments == 2


def test_each_request_is_rounded_after_grouping():
    targets = [target(1, 0, 15000), target(2, 16000, 31000)]
    speech = [V2Region(start_sec=0, end_sec=15), V2Region(start_sec=16, end_sec=31)]
    plans = compare_targets(["1", "2"], targets, speech)
    assert [(p.requests, p.audio_ms, p.units) for p in plans.values()] == [
        (2, 30000, 2),
        (1, 31000, 3),
        (1, 30000, 2),
    ]


@pytest.mark.parametrize("vad", [[], [V2Region(start_sec=6.1, end_sec=6.4)]])
def test_missing_vad_or_speech_in_gap(vad):
    plans = compare_targets(["1", "2"], [target(1, 0, 6000), target(2, 6500, 12500)], vad)
    assert plans["continuous"].requests == 2
    assert plans["concatenated"].units == 1


def test_intervening_unselected_segment_overlap_and_duration_limit():
    targets = [target(1, 0, 6000), target(3, 6500, 12500), target(4, 12499, 18499)]
    assert all(p.requests == 3 for p in compare_targets(["1", "2", "3", "4"], targets, []).values())
    plans = compare_targets(
        ["1", "2"], [target(1, 0, 8000), target(2, 8000, 16000)], [], max_clip_ms=15000
    )
    assert all(p.requests == 2 for p in plans.values())


def test_long_target_respects_custom_request_limit():
    selected = [target(1, 0, 16246)]
    with pytest.raises(ValueError, match="요청 길이 상한"):
        compare_targets(["1"], selected, [], max_clip_ms=15000)
    assert compare_targets(["1"], selected, [])["individual"].units == 2


def test_saved_local_result_cli(tmp_path, capsys):
    path = tmp_path / "result.json"
    path.write_text(_local_hybrid_result(uuid4()).model_dump_json(), encoding="utf-8")
    for budget, units in [("0", 0), ("0.5", 1)]:
        assert main([str(path), "--unit-price-krw", "5", "--budget", budget]) == 0
        output = capsys.readouterr().out
        assert f"선택 {units}구간" in output
        assert f"\t{units}\t{units * 5}\t범위 내" in output


def test_empty_distribution_without_pricing(tmp_path, capsys):
    path = tmp_path / "result.json"
    path.write_text(_local_hybrid_result(uuid4()).model_dump_json(), encoding="utf-8")
    assert main([str(path), "--budget", "0"]) == 0
    output = capsys.readouterr().out
    assert "미설정" in output
    assert "선택 구간 연결\t0건\t0.000\t0\t0\t0\t0\t0\t0" in output


def test_cli_uses_recorded_selection_and_budget(tmp_path, capsys):
    t = target(1, 0, 15000)
    window = ClovaWindow(
        target=t,
        state="replaced",
        http_status=200,
        retranscribed_text="수정",
        attempt=ClovaAttempt(target=t, audio_sha256="c" * 64),
    )
    path = tmp_path / "result.json"
    path.write_text(
        _local_hybrid_result(uuid4(), clova_windows=[window]).model_dump_json(), encoding="utf-8"
    )
    assert main([str(path), "--unit-price-krw", "4.5"]) == 0
    assert "개별 전송\t1\t15.000\t1\t4.5\t범위 내" in capsys.readouterr().out
    with pytest.raises(SystemExit) as error:
        main([str(path), "--budget", "0.5", "--unit-price-krw", "5"])
    assert error.value.code == 2


def write_pcm(path, pcm):
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(pcm)


@pytest.mark.parametrize("mode,expected_ms", [("concatenated", 4), ("continuous", 7)])
def test_pcm_and_time_map_are_from_the_same_plan(tmp_path, mode, expected_ms):
    path = tmp_path / "source.wav"
    pcm = b"".join(i.to_bytes(2, "little") * 16 for i in range(8))
    write_pcm(path, pcm)
    targets = [target(1, 1, 3), target(2, 6, 8)]
    speech = [V2Region(start_sec=0.001, end_sec=0.003), V2Region(start_sec=0.006, end_sec=0.008)]
    (clip,) = plan_clips(mode, ["1", "2"], targets, speech)
    with wave.open(io.BytesIO(render_batch_wav(path, clip))) as wav:
        assert wav.getparams()[:4] == (1, 2, 16000, expected_ms * 16)
        expected = pcm[32:96] + pcm[192:] if mode == "concatenated" else pcm[32:]
        assert wav.readframes(wav.getnframes()) == expected
    assert clip.source_range(0, 2) == ("1", 1, 3)
    assert clip.source_range(expected_ms - 2, expected_ms) == ("2", 6, 8)
    assert clip.source_range(1, expected_ms) is None
    if mode == "continuous":
        assert clip.source_range(2, 5) is None
    with pytest.raises(ValueError):
        clip.source_range(expected_ms, expected_ms + 1)


def test_rounding_at_wav_eof_uses_only_available_samples(tmp_path):
    path = tmp_path / "tail.wav"
    pcm = b"\x02\x01" * 15998
    write_pcm(path, pcm)
    targets = [target(1, 0, 400), target(2, 500, 1000)]
    (clip,) = plan_clips("concatenated", ["1", "2"], targets, [])
    with wave.open(io.BytesIO(render_batch_wav(path, clip))) as wav:
        assert wav.readframes(wav.getnframes()) == pcm[: 400 * 32] + pcm[500 * 32 :]
    (too_long,) = plan_clips("individual", ["1"], [target(1, 0, 1001)], [])
    with pytest.raises(ServiceError):
        render_batch_wav(path, too_long)


def test_failed_export_leaves_no_partial_clips(tmp_path):
    audio = tmp_path / "short.wav"
    write_pcm(audio, bytes(32 * 3))
    clips = plan_clips("individual", ["1", "2"], [target(1, 0, 2), target(2, 3, 4)], [])
    directory = tmp_path / "preview"
    with pytest.raises(ServiceError):
        export_clips(audio, directory, "individual", clips)
    assert not directory.exists()
    write_pcm(audio, bytes(32 * 4))
    export_clips(audio, directory, "individual", clips)
    with pytest.raises(ValueError):
        export_clips(audio, directory, "individual", clips)


def test_cli_exports_wav_and_original_timeline(tmp_path, capsys):
    path = tmp_path / "result.json"
    path.write_text(_local_hybrid_result(uuid4()).model_dump_json(), encoding="utf-8")
    audio = tmp_path / "source.wav"
    write_pcm(audio, bytes(32 * 38911))
    directory = tmp_path / "preview"
    assert (
        main(
            [
                str(path),
                "--unit-price-krw",
                "5",
                "--budget",
                "0.5",
                "--export-mode",
                "concatenated",
                "--audio",
                str(audio),
                "--export-dir",
                str(directory),
            ]
        )
        == 0
    )
    manifest = json.loads((directory / "timeline.json").read_text(encoding="utf-8"))
    (clip,) = manifest["clips"]
    assert clip["pieces"] == [
        dict(segment_id="1", start_ms=0, end_ms=15000, clip_start_ms=0, clip_end_ms=15000)
    ]
    with wave.open(str(directory / clip["file"])) as wav:
        assert wav.getnframes() == 240000
    capsys.readouterr()
    (directory / "clip-0001.json").write_text(
        '{"result":"COMPLETED","text":"교정문"}', encoding="utf-8"
    )
    assert main([str(path), "--budget", "0.5", "--replay-dir", str(directory)]) == 0
    assert json.loads(capsys.readouterr().out)["text"] == "교정문"
