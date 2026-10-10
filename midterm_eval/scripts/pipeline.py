"""스모크 테스트: WAV 한 개를 앱과 같은 순서로 끝까지 돌리고 단계별 출력을 저장한다.

    오디오 → STT(speech2text/main.py) → 계약 변환 → 저신뢰 구간 추출 → 교정(correction/main.py) → 병합 → 최종 텍스트

각 파트는 앱처럼 별도 프로세스로 실행한다 (파트마다 가상환경이 다를 수 있음).

    python midterm_eval/scripts/pipeline.py sample.wav --out midterm_eval/results/smoke/sample \
        --stt-python speech2text/.venv/bin/python --correction-python correction/.venv/bin/python \
        [--glossary terms.txt] [--nll-threshold 0.5]

필요: 올라마 실행 중 + gemma4-e4b-q4 모델, Whisper 모델(첫 실행 시 내려받음 또는 --stt-model 로컬 경로)
"""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "midterm_eval" / "adapters"))
import contract  # noqa: E402


def run(cmd, cwd, stdin_text=None, timeout=None):
    start = time.perf_counter()
    proc = subprocess.run(cmd, cwd=cwd, input=stdin_text, capture_output=True, text=True,
                          encoding="utf-8", timeout=timeout)
    return proc, time.perf_counter() - start


def save(out, name, data):
    path = out / name
    if isinstance(data, str):
        path.write_text(data, encoding="utf-8")
    else:
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def main():
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("wav", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--stt-python", default=sys.executable)
    p.add_argument("--correction-python", default=sys.executable)
    p.add_argument("--stt-model", help="speech2text --model (기본: openai/whisper-large-v3-turbo)")
    p.add_argument("--glossary", help="correction --glossary 용어 파일")
    p.add_argument("--nll-threshold", type=float, help="지정 시 STT 순위 규칙 대신 절대 NLL 임계값으로 검토 구간 선택")
    p.add_argument("--transcript-id", default="tr-smoke")
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    summary = {"wav": str(args.wav), "steps": {}}

    # 1) STT
    cmd = [args.stt_python, "main.py", str(args.wav.resolve()), "--language", "ko"]
    if args.stt_model:
        cmd += ["--model", args.stt_model]
    proc, sec = run(cmd, ROOT / "speech2text")
    save(args.out, "01_stt.stderr.txt", proc.stderr)
    summary["steps"]["stt"] = {"seconds": sec, "exit_code": proc.returncode}
    if proc.returncode != 0:
        save(args.out, "summary.json", summary)
        sys.exit(f"STT 실패 (exit {proc.returncode}). {args.out / '01_stt.stderr.txt'} 참고")
    stt_doc = json.loads(proc.stdout)
    save(args.out, "01_stt_raw.json", stt_doc)

    # 2) 계약 형식 변환 + 저신뢰 구간
    transcribe = contract.to_transcribe_response(stt_doc, args.transcript_id, nll_threshold=args.nll_threshold)
    save(args.out, "02_transcribe_response.json", transcribe)
    segments = transcribe["payload"]["segments"]
    review = [s for s in segments if s["review"]["required"]]
    summary["low_confidence"] = {
        "segments_total": len(segments), "segments_review": len(review),
        "review_seconds": sum(s["end_ms"] - s["start_ms"] for s in review) / 1000,
        "audio_seconds": stt_doc["metadata"]["duration_seconds"],
        "rule": "STT low_confidence (NLL 상위 ceil(N/2))" if args.nll_threshold is None else f"nll >= {args.nll_threshold}",
    }

    # 3) 교정 (검토 구간이 있을 때만 — 앱과 같음)
    terms = []
    if args.glossary:
        terms = [l.strip() for l in open(args.glossary, encoding="utf-8-sig") if l.strip() and not l.lstrip().startswith("#")]
    correct_response = {"payload": {"outcomes": []}}
    if review:
        app_request = contract.build_app_correct_request(transcribe, terms)
        save(args.out, "03a_correct_request_app_format.json", app_request)
        v1_request, _ = contract.correct_request_v2_to_v1(app_request)
        save(args.out, "03b_correct_request_correction_format.json", v1_request)
        cmd = [args.correction_python, "main.py"] + (["--glossary", str(Path(args.glossary).resolve())] if args.glossary else [])
        proc, sec = run(cmd, ROOT / "correction", json.dumps(v1_request, ensure_ascii=False))
        save(args.out, "04_correct.stderr.txt", proc.stderr)
        summary["steps"]["correct"] = {"seconds": sec, "exit_code": proc.returncode}
        correct_response = json.loads(proc.stdout)
        save(args.out, "04_correct_response.json", correct_response)
        if correct_response.get("status") != "success":
            summary["steps"]["correct"]["error"] = correct_response.get("error")
    else:
        summary["steps"]["correct"] = {"skipped": "검토 구간 0개"}

    # 4) 병합
    candidates, selections = contract.auto_selections(correct_response)
    merged = contract.merge(segments, candidates, selections, args.transcript_id)
    save(args.out, "05_merge_response.json", merged)
    save(args.out, "06_final.txt", merged["payload"]["text"] + "\n")
    outcomes = correct_response.get("payload", {}).get("outcomes", [])
    summary["outcomes"] = {k: sum(o["status"] == k for o in outcomes) for k in ("corrected", "unchanged", "failed")}
    summary["stt_text"] = stt_doc["text"]
    summary["final_text"] = merged["payload"]["text"]
    save(args.out, "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
