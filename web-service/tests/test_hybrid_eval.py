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
    args += ["--lambdas", "0,3", "--budgets", "0.34"]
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
    assert float(summary[("clova_all", "-")]["cer"]) == 0
    # 20 s = 2 units, int(2 * 0.34) = 0 -> nothing sent
    assert summary[("nll_only", "0")]["sent_units"] == "0"
    tokens = _rows(work / "gemini_tokens.csv")
    assert tokens[0]["flagged_segments"] == "1"
    assert "좋은" not in (work / "summary.csv").read_text(encoding="utf-8-sig")

    # Second run: no CLOVA/Gemini options, everything comes from the cache.
    code = main(
        ["--zip", str(archive), "--audio-dir", str(audio), "--work", str(work),
         "--lambdas", "0,3", "--budgets", "0.5"],
        gemini_transport=fake_gemini({}),
        clova_factory=lambda *a: pytest.fail("CLOVA called"),
    )  # fmt: skip
    assert code == 0
    summary = {(r["mode"], r["lambda"]): r for r in _rows(work / "summary.csv")}
    # budget 0.5 -> 1 unit. NLL alone picks segment 2 (higher NLL) -> fixed.
    assert float(summary[("nll_only", "0")]["cer"]) == 0
    assert float(summary[("nll_llm", "3.0")]["cer"]) == 0
    assert summary[("nll_llm", "3.0")]["estimated_won"] == "5"
