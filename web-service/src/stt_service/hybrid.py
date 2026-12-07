"""Hybrid demo: local result -> choose segments -> CLOVA -> merged result.

Runs outside the web worker so the service's result contract stays untouched.

    uv run python -m stt_service.hybrid ^
        --audio recording.wav ^
        --transcript 서우결과.json ^
        --clova var\\clova.json ^
        --budget 0.5 ^
        --out hybrid-result.json

--transcript: 서우 speech2text-v2 result JSON (default scorer nll_word, word-level NLL).
--segments: instead, the JSON from GET /api/jobs/{job_id}/segments (default scorer nll).
--clova: JSON file with "invoke_url" and "key" (or set CLOVA_INVOKE_URL /
CLOVA_SECRET_KEY). The key is never printed or written to the output.
--gemini: Vertex config JSON (same as var/vertex.json) -> Gemini risk spans,
default scorer becomes nll_word_llm / nll_llm. The spans are saved in the report.
--llm-from: reuse the "llm" block of an earlier report (no Gemini call), handy
for trying other --llm-weight / --budget values on the same file.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from stt_service.adapters.engines.clova import ClipResult, ClovaClient, ClovaStopped, cut_wav
from stt_service.adapters.transcript_v2 import load_v2
from stt_service.domain.models import ServiceError, mock_allowed_units
from stt_service.domain.results import Segment
from stt_service.domain.selection import (
    SCORERS,
    SelectionConfig,
    WordScore,
    billable_units,
    select_segments,
)

WON_PER_UNIT = 5  # CLOVA: 15초당 5원 (VAT 별도)


def run_hybrid(
    segments: Sequence[Segment],
    duration_ms: int,
    budget_ratio: float,
    config: SelectionConfig,
    send: Callable[[int, int], ClipResult],
    words: Mapping[str, Sequence[WordScore]] | None = None,
) -> dict:
    """Pure merge logic. `send(start_ms, end_ms)` returns the CLOVA result for that clip.

    Failure rule (점검표): a clip that still fails after its retry, or an auth
    error, ends the job as failed; results so far are kept and returned.
    """
    budget_units = mock_allowed_units(duration_ms, budget_ratio)
    chosen = select_segments(segments, budget_units, config, words)
    texts = {s.segment_id: s.local_text for s in segments}
    sources = {s.segment_id: "local" for s in segments}
    windows, failure = [], None
    for number, item in enumerate(chosen, 1):
        window = {
            "window_id": f"w{number:04d}",
            "segment_id": item.segment_id,
            "start_ms": item.start_ms,
            "end_ms": item.end_ms,
            "score": round(item.score, 4),
            "used_llm": item.used_llm,
            "units": item.units,
        }
        try:
            result = send(item.start_ms, item.end_ms)
        except ClovaStopped as stop:
            window.update(status="failed", attempts=1, error=stop.error.model_dump())
            windows.append(window)
            failure = stop.error.model_dump()
            break
        window["attempts"] = result.attempts
        if result.error is not None:
            window.update(status="failed", error=result.error.model_dump())
            windows.append(window)
            failure = result.error.model_dump()
            break
        if result.text:
            texts[item.segment_id] = result.text
            sources[item.segment_id] = "retranscribed"
            window["status"] = "success"
        else:
            window["status"] = "empty"  # keep local text
        windows.append(window)

    sent = windows
    sent_units = sum(w["units"] for w in sent)
    baseline_units = billable_units(duration_ms)
    return {
        "outcome": "failed" if failure else "success",
        "error": failure,
        "selection": config.model_dump(),
        "budget": {
            "ratio": budget_ratio,
            "allowed_units": budget_units,
            "selected_count": len(chosen),
            "sent_count": len(sent),
            "not_sent_count": len(chosen) - len(sent),
        },
        "cost": {
            "billable_seconds": 15 * sent_units,
            "estimated_won": WON_PER_UNIT * sent_units,
            "cloud_only_estimated_won": WON_PER_UNIT * baseline_units,
            "note": "15초 단위 올림, 15초당 5원, VAT 별도, 추정",
        },
        "windows": windows,
        "segments": [
            {
                "segment_id": s.segment_id,
                "start_ms": s.start_ms,
                "end_ms": s.end_ms,
                "local_text": s.local_text,
                "text": texts[s.segment_id],
                "source": sources[s.segment_id],
            }
            for s in segments
        ],
        "text": "\n".join(texts[s.segment_id] for s in segments),
    }


def _load_clova(path: Path | None) -> tuple[str, str]:
    data = json.loads(path.read_text(encoding="utf-8")) if path else {}
    url = data.get("invoke_url") or os.environ.get("CLOVA_INVOKE_URL")
    key = data.get("key") or data.get("secret_key") or os.environ.get("CLOVA_SECRET_KEY")
    if not url or not key:
        sys.exit("CLOVA invoke_url·key가 없습니다 (--clova 파일 또는 환경변수).")
    return url, key


def _normalize(audio: Path, folder: Path, ffmpeg: str) -> Path:
    target = folder / "audio.wav"
    command = [ffmpeg, "-nostdin", "-v", "error", "-i", str(audio), "-map", "0:a:0", "-vn"]
    command += ["-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-y", str(target)]
    subprocess.run(command, check=True)
    return target


def _duration_ms(path: Path) -> int:
    import wave

    with wave.open(str(path), "rb") as audio:
        return audio.getnframes() * 1000 // audio.getframerate()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="고르기 → CLOVA → 병합 한 바퀴")
    parser.add_argument("--audio", type=Path, required=True)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--transcript", type=Path, help="서우 speech2text-v2 결과 JSON")
    source.add_argument("--segments", type=Path, help="웹 GET /api/jobs/{id}/segments 결과 JSON")
    parser.add_argument("--clova", type=Path)
    llm = parser.add_mutually_exclusive_group()
    llm.add_argument("--gemini", type=Path, help="Vertex Gemini 설정 JSON (위험 위치 판별)")
    llm.add_argument("--llm-from", type=Path, help="이전 결과 JSON의 LLM 판별 재사용")
    parser.add_argument("--budget", type=float, default=0.5)
    parser.add_argument(
        "--scorer",
        choices=sorted(SCORERS),
        help="기본: --transcript면 nll_word, --segments면 nll (LLM 있으면 뒤에 _llm)",
    )
    parser.add_argument("--selector", choices=["segment_top"], default="segment_top")
    parser.add_argument("--llm-weight", type=float, default=3.0)
    parser.add_argument(
        "--llm-max-output-tokens", type=int, help="Gemini 출력 토큰 상한 덮어쓰기 (생각 토큰 포함)"
    )
    parser.add_argument("--ffmpeg", default=shutil.which("ffmpeg") or "ffmpeg")
    parser.add_argument("--dry-run", action="store_true", help="CLOVA 호출 없이 고른 구간만 출력")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.out.exists():
        sys.exit(f"출력 파일이 이미 있습니다: {args.out}")

    if args.transcript:
        segments, words = load_v2(json.loads(args.transcript.read_text(encoding="utf-8")))
        scorer = "nll_word"
    else:
        payload = json.loads(args.segments.read_text(encoding="utf-8"))
        segments, words = [Segment.model_validate(s) for s in payload["segments"]], None
        scorer = "nll"
    llm_block = None
    if args.gemini or args.llm_from:
        from stt_service import hybrid_llm

        if args.gemini:
            overrides = {}
            if args.llm_max_output_tokens:
                overrides["max_output_tokens"] = args.llm_max_output_tokens
            try:
                assessor = hybrid_llm.load_gemini(args.gemini, overrides=overrides)
                llm_block = hybrid_llm.assess(assessor, segments)
            except ServiceError as exc:
                usage = getattr(exc, "usage", None) or {}
                requests = [
                    {
                        k: r.get(k)
                        for k in (
                            "state",
                            "http_status",
                            "output_tokens",
                            "thoughts_tokens",
                            "total_tokens",
                        )
                    }
                    for r in usage.get("requests", [])
                ]
                sys.exit(
                    f"Gemini 판별 실패 ({exc.info.code}): {exc.info.message}\n"
                    f"  원인: {hybrid_llm.explain(exc) or '-'}\n"
                    f"  요청 {len(requests)}개, 마지막: {requests[-1] if requests else '-'}\n"
                    "  CLOVA 호출 안 함"
                )
            if llm_block.get("repairs"):
                print(f"Gemini 답 일부 보정: {llm_block['repairs']}")
        else:
            llm_block = json.loads(args.llm_from.read_text(encoding="utf-8")).get("llm")
            if not llm_block:
                sys.exit(f"{args.llm_from}에 llm 판별 결과가 없습니다.")
        segments = hybrid_llm.attach(segments, llm_block["assessments"])
        scorer += "_llm"
    scorer = args.scorer or scorer
    config = SelectionConfig(scorer=scorer, selector=args.selector, llm_weight=args.llm_weight)
    with tempfile.TemporaryDirectory(prefix="hybrid-") as folder:
        wav = _normalize(args.audio, Path(folder), args.ffmpeg)
        duration = _duration_ms(wav)
        if args.dry_run:

            def send(_start, _end):
                return ClipResult(text="", error=None, attempts=0, http_status=None)
        else:
            url, key = _load_clova(args.clova)
            client = ClovaClient(url, key)

            def send(start, end):
                return client.transcribe(cut_wav(wav, start, end))

        report = run_hybrid(segments, duration, args.budget, config, send, words)
    report["dry_run"] = args.dry_run
    report["llm"] = llm_block
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    b, c = report["budget"], report["cost"]
    print(
        ("[CLOVA 호출 없음] " if args.dry_run else "")
        + f"결과 {report['outcome']} · 고른 구간 {b['selected_count']}개 / 예산 {b['allowed_units']}단위 · "
        f"교체 {sum(w['status'] == 'success' for w in report['windows'])}개 · "
        f"추정 {c['estimated_won']}원 (전량 {c['cloud_only_estimated_won']}원) → {args.out}"
    )
    return 0 if report["outcome"] == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
