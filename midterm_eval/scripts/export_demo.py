"""Export the user's own Test01 demo separately from the AI Hub evaluation.

Only reads the explicitly selected app snapshots; never scans dataset outputs.
"""
import argparse
import hashlib
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--before", type=Path, required=True)
    ap.add_argument("--after", type=Path, required=True)
    ap.add_argument("--prompt", type=Path, required=True)
    ap.add_argument("--ui-seconds", type=int, required=True)
    args = ap.parse_args()
    before = json.loads(args.before.read_text(encoding="utf-8"))
    after = json.loads(args.after.read_text(encoding="utf-8"))
    audio = after["transcript"]["audio"]
    assert audio["displayName"] == "Test01.wav", "Only the user's own demo is supported"
    assert audio["sha256"] == before["transcript"]["audio"]["sha256"]
    original = {s["id"]: s["originalText"] for s in after["transcript"]["segments"]}
    assert original == {s["id"]: s["originalText"] for s in before["transcript"]["segments"]}
    selections = after["selections"]
    candidates = {c["id"]: c for c in after["candidates"]}
    assert len(selections) == 3 and all(s["origin"] == "USER" for s in selections)
    changed = sum(s.get("candidateId") is not None and
                  candidates[s["candidateId"]]["text"] != original[s["segmentId"]]
                  for s in selections)
    assert changed == 2 and not after["failures"]
    out = ROOT / "deliverables" / "demo"
    private = ROOT / "results" / "runs" / "demo"
    out.mkdir(parents=True, exist_ok=True)
    private.mkdir(parents=True, exist_ok=True)
    for name, source in (("before.json", args.before), ("after.json", args.after),
                         ("correction_prompt.txt", args.prompt)):
        shutil.copyfile(source, private / name)
    for filename, snapshot in (("Test01_before_terms.txt", before),
                               ("Test01_after_review.txt", after)):
        (out / filename).write_text(snapshot["merged"]["text"].strip() + "\n", encoding="utf-8")
    term_pairs = [("캡스턴", "캡스톤"), ("젠마", "젬마"),
                  ("글자 오류", "글자 오류율"), ("전문 영어", "전문용어")]
    final = after["merged"]["text"]
    source_text = " ".join(original.values())
    assert all(a in source_text and b in final for a, b in term_pairs)
    assert "실시간 개수" in final and "실시간 계수" not in final
    summary = {
        "data_kind": "user_recorded_demo_not_aihub",
        "audio_name": audio["displayName"], "audio_sha256": audio["sha256"],
        "duration_ms": audio["durationMs"], "ui_elapsed_seconds": args.ui_seconds,
        "ui_elapsed_source": "../../screenshots/app_demo_reviewed.png",
        "segment_count": len(original), "review_confirmed": len(selections),
        "changed_segments": changed, "failures": len(after["failures"]),
        "source_snapshots": {"before": args.before.name, "after": args.after.name},
        "prompt_sha256": hashlib.sha256(args.prompt.read_bytes()).hexdigest(),
        "observed_term_changes": [{"stt": a, "final": b} for a, b in term_pairs],
        "remaining_error": {"final": "실시간 개수", "intended": "실시간 계수",
                            "selected_for_correction": False},
        "limitations": ["Single user recording; no controlled glossary-effect evaluation",
                        "Earlier prompt is not stored in the snapshot",
                        "UI time is displayed in whole seconds; not evaluation RTF"]
    }
    (out / "demo_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Demo export: {len(original)} segments, {len(selections)} user decisions, {changed} changed, failures {len(after['failures'])}")


if __name__ == "__main__":
    main()
