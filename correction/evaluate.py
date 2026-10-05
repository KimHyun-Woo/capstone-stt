"""세 조건 CER 비교표 만들기 (중간발표용).

    python evaluate.py --ref 정답전사.txt --stt 전사결과.json --glossary terms.txt

- --ref: 녹음을 듣고 실제로 한 말을 그대로 받아적은 텍스트 (UTF-8)
- --stt: STT 담당의 transcribe 응답 JSON (docs/integration/integration-examples/02 형식)
- --glossary: 용어 목록 (한 줄에 하나)

조건
1. STT 그대로
2. STT + LLM 교정       (용어 목록 없이)
3. STT + LLM 교정 + 용어

앱과 같은 방식으로 review.required가 true인 구간만 교정하고, 앞뒤 구간 원문을 문맥으로 넣는다.
교정이 실패한 구간은 원문을 그대로 쓴다. 결과는 results/ 폴더에 마크다운으로도 저장한다.
"""
import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

from cer import cer
from main import load_terms


def load_segments(path: str) -> list[dict]:
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    segments = data["payload"]["segments"] if "payload" in data else data["segments"]
    return sorted(segments, key=lambda s: s["start_ms"])


def correct_all(segments: list[dict], terms: list[str], correct_fn) -> tuple[list[str], list[tuple]]:
    """검토 구간만 교정한 구간별 텍스트와, 바뀐 구간 목록 (id, 원문, 교정문)을 돌려준다."""
    texts, changes = [], []
    for i, seg in enumerate(segments):
        text = seg["original_text"]
        if seg.get("review", {}).get("required"):
            before = segments[i - 1]["original_text"] if i > 0 else None
            after = segments[i + 1]["original_text"] if i + 1 < len(segments) else None
            try:
                fixed = (correct_fn(text, before, after, terms) or "").strip()
            except Exception as e:
                print(f"  {seg['segment_id']} 교정 실패, 원문 유지: {e}", file=sys.stderr)
                fixed = ""
            if fixed and fixed != text.strip():
                changes.append((seg["segment_id"], text, fixed))
                text = fixed
        texts.append(text)
    return texts, changes


def evaluate(reference: str, segments: list[dict], terms: list[str], correct_fn) -> dict:
    stt = [s["original_text"] for s in segments]
    plain, plain_changes = correct_all(segments, [], correct_fn)
    with_terms, term_changes = correct_all(segments, terms, correct_fn)
    rows = [
        ("STT 그대로", stt, []),
        ("STT + LLM 교정", plain, plain_changes),
        (f"STT + LLM 교정 + 용어({len(terms)}개)", with_terms, term_changes),
    ]
    return {
        "segments": len(segments),
        "review": sum(bool(s.get("review", {}).get("required")) for s in segments),
        "rows": [(name, cer(reference, " ".join(texts)), changes) for name, texts, changes in rows],
    }


def to_markdown(result: dict, meta: dict) -> str:
    lines = [f"# CER 비교 ({meta['date']})", "",
             f"- 정답: `{meta['ref']}`, STT: `{meta['stt']}`, 용어: `{meta['glossary']}`",
             f"- 모델 `{meta['model']}`, 프롬프트 `{meta['prompt']}`",
             f"- 구간 {result['segments']}개 중 검토 대상 {result['review']}개, 교정 소요 {meta['seconds']:.0f}초",
             "- CER은 공백·문장부호를 빼고 계산", "",
             "| 조건 | CER | 바뀐 구간 |", "|---|---|---|"]
    lines += [f"| {name} | {value:.2%} | {len(changes)} |" for name, value, changes in result["rows"]]
    for name, _, changes in result["rows"][1:]:
        lines += ["", f"## {name}: 바뀐 구간", ""]
        lines += [f"- `{sid}` {orig} → **{fixed}**" for sid, orig, fixed in changes] or ["- 없음"]
    return "\n".join(lines) + "\n"


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="세 조건 CER 비교")
    parser.add_argument("--ref", required=True, help="정답 전사 텍스트 파일")
    parser.add_argument("--stt", required=True, help="transcribe 응답 JSON")
    parser.add_argument("--glossary", required=True, help="용어 목록 파일")
    parser.add_argument("--out-dir", default="results", help="결과 마크다운 저장 폴더")
    args = parser.parse_args()

    import correction  # 올라마 클라이언트는 실제로 돌릴 때만 만든다

    reference = Path(args.ref).read_text(encoding="utf-8-sig")
    segments = load_segments(args.stt)
    terms = load_terms(args.glossary)

    start = time.time()
    result = evaluate(reference, segments, terms, correction.correct)
    meta = {"date": datetime.now().strftime("%Y-%m-%d %H:%M"), "ref": args.ref, "stt": args.stt,
            "glossary": args.glossary, "model": correction.MODEL_VERSION, "prompt": correction.PROMPT_VERSION,
            "seconds": time.time() - start}
    report = to_markdown(result, meta)
    print(report)

    out = Path(args.out_dir) / f"cer-{datetime.now():%Y%m%d-%H%M%S}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report, encoding="utf-8")
    print(f"저장: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
