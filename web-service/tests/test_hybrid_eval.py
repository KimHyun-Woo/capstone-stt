import csv
import json
import wave
import zipfile

import pytest
from test_hybrid_llm import CONFIG, fake_gemini

from stt_service.adapters.engines.clova import ClipResult
from stt_service.adapters.transcript_v2 import load_v2
from stt_service.hybrid_eval import (
    edit_distance,
    main,
    normalize,
    pick_ids,
    references_by_segment,
    split_reference,
)


def word(start, end, text, nll):
    return {"start_sec": start, "end_sec": end, "text": text, "token_indices": [0], "nll": nll}


# Two 10 s segments. Local got segment 2 wrong ("나쁜"), CLOVA gets it right.
STT = {
    "segments": [
        {"segment_id": 1, "tokens": [{"token_id": 1, "nll": 0.1}],
         "words": [word(0, 9, "좋은 아침", 0.1)]},
        {"segment_id": 2, "tokens": [{"token_id": 1, "nll": 0.3}],
         "words": [word(10, 19, "나쁜 저녁", 0.3)]},
    ]
}  # fmt: skip
LABEL = {
    "utterance": [
        {"start": 0.0, "end": 9.0, "form": "좋은 아침."},
        {"start": 10.0, "end": 19.0, "form": "좋은 저녁!"},
    ]
}


def test_normalize_and_distance():
    assert normalize("좋은 아침, A!") == "좋은아침a"
    assert edit_distance("kitten", "sitting") == 3
    assert edit_distance("", "abc") == 3


def test_reference_split_follows_text_not_time():
    segments, _ = load_v2(STT)
    # One answer utterance runs across both segments; text alignment still splits it right.
    refs = references_by_segment(
        [{"start": 0.0, "end": 19.0, "form": "좋은 아침, 좋은 저녁!"}], segments
    )
    assert refs == {"1": "좋은아침", "2": "좋은저녁"}


def test_split_reference_keeps_every_char():
    pieces = ["가나다", "라마", "바사아"]
    parts = split_reference("가나x다라마바사아자", pieces, band=3)
    assert "".join(parts) == "가나x다라마바사아자" and parts[1] == "라마"


def test_pick_ids_mixes_topics():
    assert pick_ids(["A1", "A2", "A3", "B1", "C1"], 3, None) == ["A1", "B1", "C1"]
    with pytest.raises(SystemExit):
        pick_ids(["A1"], None, "Z9")


class FakeClova:
    calls = 0

    def __init__(self, url, key):
        pass

    def transcribe(self, clip):
        FakeClova.calls += 1  # segments are sent in time order
        text = "좋은 아침" if FakeClova.calls % 2 else "좋은 저녁"
        return ClipResult(text=text, error=None, attempts=1, http_status=200)


def _setup(tmp_path):
    archive = tmp_path / "samples.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("stt/A1.json", json.dumps(STT, ensure_ascii=False))
        z.writestr("label/A1.json", json.dumps(LABEL, ensure_ascii=False))
    audio_dir = tmp_path / "audio" / "sub"
    audio_dir.mkdir(parents=True)
    with wave.open(str(audio_dir / "A1.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(bytes(32000 * 20))
    clova = tmp_path / "clova.json"
    clova.write_text(json.dumps({"invoke_url": "https://x", "key": "k"}), encoding="utf-8")
    gemini = tmp_path / "vertex.json"
    gemini.write_text(json.dumps(CONFIG), encoding="utf-8")
    return archive, tmp_path / "audio", clova, gemini


def _rows(path):
    with path.open(encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def test_without_yes_only_prints_cost(tmp_path, capsys):
    archive, audio, clova, gemini = _setup(tmp_path)
    args = ["--zip", str(archive), "--audio-dir", str(audio), "--work", str(tmp_path / "w")]
    code = main(
        args + ["--clova", str(clova)], clova_factory=lambda *a: pytest.fail("CLOVA called")
    )
    assert code == 0
    assert "약 10원" in capsys.readouterr().out  # 2 segments x 1 unit x 5원
    with pytest.raises(SystemExit, match="gemini 파일이 없습니다"):
        main(args + ["--gemini", str(tmp_path / "none.json")])


def test_full_run_then_cached_rerun(tmp_path, capsys):
    archive, audio, clova, gemini = _setup(tmp_path)
    work = tmp_path / "work"
    spans = {"2": [{"start_char": 0, "end_char": 2, "risk_score": 1.0, "reasons": ["x"]}]}
    args = ["--zip", str(archive), "--audio-dir", str(audio), "--work", str(work)]
    args += ["--lambdas", "0,3", "--budgets", "0.34", "--usd-krw", "1400"]
    FakeClova.calls = 0
    code = main(
        args + ["--clova", str(clova), "--gemini", str(gemini), "--yes"],
        gemini_transport=fake_gemini(spans),
        clova_factory=FakeClova,
    )
    assert code == 0
    assert FakeClova.calls == 2  # every segment once
    summary = {(r["mode"], r["lambda"]): r for r in _rows(work / "summary.csv")}
    assert float(summary[("local_only", "-")]["cer"]) == pytest.approx(2 / 8)
    assert float(summary[("clova_segments", "-")]["cer"]) == 0
    # 20 s = 2 units, int(2 * 0.34) = 0 -> nothing sent
    assert summary[("nll_only", "0")]["sent_units"] == "0"
    tokens = _rows(work / "gemini_tokens.csv")
    assert tokens[0]["flagged_segments"] == "1"
    assert "좋은" not in (work / "summary.csv").read_text(encoding="utf-8-sig")

    # Second run: no CLOVA/Gemini options, everything comes from the cache.
    code = main(
        ["--zip", str(archive), "--audio-dir", str(audio), "--work", str(work),
         "--lambdas", "0,3", "--budgets", "0.5", "--usd-krw", "1400"],
        gemini_transport=fake_gemini({}),
        clova_factory=lambda *a: pytest.fail("CLOVA called"),
    )  # fmt: skip
    assert code == 0
    summary = {(r["mode"], r["lambda"]): r for r in _rows(work / "summary.csv")}
    # budget 0.5 -> 1 unit. NLL alone picks segment 2 (higher NLL) -> fixed.
    assert float(summary[("nll_only", "0")]["cer"]) == 0
    assert float(summary[("nll_llm", "3.0")]["cer"]) == 0
    assert summary[("nll_llm", "3.0")]["clova_won"] == "5"


class FullClova(FakeClova):
    def transcribe(self, clip):
        if len(clip) > 32000 * 15:  # the whole 20 s recording
            FakeClova.calls += 1
            return ClipResult(text="좋은 아침 좋은 저녁", error=None, attempts=1, http_status=200)
        return super().transcribe(clip)


def test_clova_full_baseline_random_and_cost_metrics(tmp_path):
    archive, audio, clova, gemini = _setup(tmp_path)
    work = tmp_path / "work"
    FakeClova.calls = 0
    args = ["--zip", str(archive), "--audio-dir", str(audio), "--work", str(work)]
    args += ["--budgets", "0.5", "--clova", str(clova), "--clova-full", "--yes"]
    assert main(args, clova_factory=FullClova) == 0
    assert FakeClova.calls == 3  # 2 segments + whole file once
    summary = {r["mode"]: r for r in _rows(work / "summary.csv")}
    full = summary["clova_full"]
    assert full["edits"] == "0" and full["clova_won"] == "10"  # 20 s = 2 units
    nll = summary["nll_only"]  # 1 unit: fixes segment 2 -> all the gain for half the price
    assert float(nll["recovery"]) == 1 and float(nll["cost_ratio"]) == 0.5
    assert float(nll["efficiency"]) == 2 and float(nll["won_per_fixed_error"]) == 2.5
    rand = summary["random"]  # picks either segment: on average about half the gain
    assert 0.3 < float(rand["recovery"]) < 0.7 and float(rand["sent_units"]) == 1
    # Cached: second run sends nothing.
    assert main(args[:-4] + ["--budgets", "0.5"], clova_factory=lambda *a: pytest.fail()) == 0
    assert (work / "metrics.csv").exists()


def test_gemini_won_counts_thinking_as_output():
    from stt_service.hybrid_eval import gemini_won

    block = {"prompt_tokens": 1_000_000, "output_tokens": 500_000, "thoughts_tokens": 500_000}
    assert gemini_won(block, 1000, 1.0, 2.0) == 3000  # (1 + 1 x 2) USD x 1000
    assert gemini_won(None, 1000) == 0


def test_thinking_level_variant_reaches_request_and_is_reset(tmp_path):
    from stt_service.adapters.engines import vertex

    archive, audio, clova, gemini = _setup(tmp_path)
    prompts = tmp_path / "prompts.json"
    prompts.write_text(json.dumps([{"name": "nothink", "thinking_level": "minimal"}]))
    seen = []
    args = ["--zip", str(archive), "--audio-dir", str(audio), "--work", str(tmp_path / "w")]
    args += ["--gemini", str(gemini), "--prompts", str(prompts), "--yes", "--usd-krw", "1400"]
    assert main(args, gemini_transport=fake_gemini({}, seen=seen)) == 0
    config = json.loads(seen[0].content)["generationConfig"]
    assert config["thinkingConfig"] == {"thinkingLevel": "minimal"}
    assert config["responseMimeType"] == "application/json"
    assert vertex.EXTRA_GENERATION_CONFIG == {}


class RunClova(FakeClova):
    def transcribe(self, clip):
        if len(clip) > 32000 * 12:  # both 9 s segments as one clip (0-19 s)
            FakeClova.calls += 1
            return ClipResult(text="좋은 아침 좋은 저녁", error=None, attempts=1, http_status=200)
        return super().transcribe(clip)


def test_merge_adjacent_picked_segments_into_one_clip(tmp_path, capsys):
    archive, audio, clova, gemini = _setup(tmp_path)
    work = tmp_path / "work"
    args = ["--zip", str(archive), "--audio-dir", str(audio), "--work", str(work)]
    args += ["--budgets", "1", "--clova", str(clova), "--merge-budgets", "1"]
    args += ["--merge-gap-ms", "2000"]
    FakeClova.calls = 0
    assert main(args, clova_factory=lambda *a: pytest.fail("CLOVA called")) == 0
    assert "약 20원" in capsys.readouterr().out  # 2 segments (2 units) + one 19 s run (2 units)
    assert main(args + ["--yes"], clova_factory=RunClova) == 0
    assert FakeClova.calls == 3  # 2 segments + 1 merged clip
    rows = {r["mode"]: r for r in _rows(work / "metrics.csv")}
    merged = rows["merged_nll"]
    assert merged["chosen"] == "1" and merged["sent_units"] == "2" and merged["edits"] == "0"
    # Cached: nothing sent again.
    FakeClova.calls = 0
    assert main(args + ["--yes"], clova_factory=RunClova) == 0
    assert FakeClova.calls == 0
