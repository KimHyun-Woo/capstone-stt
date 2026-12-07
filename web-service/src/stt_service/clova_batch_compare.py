"""Compare three CLOVA transmission policies using a saved web result; no audio or network."""

import argparse
import json
import wave
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import ValidationError

from stt_service.adapters.engines.clova import parse_recognition, render_batch_wav
from stt_service.domain.clova import CLOVA_UNIT_MS, ClovaTarget
from stt_service.domain.clova_batch import MODES, BatchClip, plan_clips
from stt_service.domain.clova_mapping import Assignment, assign_response
from stt_service.domain.clova_plan import choose_targets
from stt_service.domain.models import ServiceError, estimated_budget_units
from stt_service.domain.results import PipelineResult
from stt_service.domain.transcript_v2 import V2Region

# Upper endpoints are inclusive. The last bucket also supports custom clip limits.
DURATION_BOUNDS_MS = (15_000, 30_000, 60_000, 120_000)


@dataclass(frozen=True)
class Estimate:
    requests: int
    audio_ms: int
    units: int
    length_counts: tuple[int, ...]
    longest_ms: int
    max_segments: int


def compare_targets(
    segment_ids: Sequence[str],
    targets: Sequence[ClovaTarget],
    vad_regions: Sequence[V2Region],
    *,
    max_gap_ms: int = 1000,
    max_clip_ms: int = 300_000,
) -> dict[str, Estimate]:
    """Use the same selected intervals for every policy, in original transcript order."""
    estimates = {}
    for mode in MODES:
        clips = plan_clips(
            mode, segment_ids, targets, vad_regions, max_gap_ms=max_gap_ms, max_clip_ms=max_clip_ms
        )
        length_counts = [0] * (len(DURATION_BOUNDS_MS) + 1)
        for clip in clips:
            length_counts[bisect_left(DURATION_BOUNDS_MS, clip.duration_ms)] += 1
        estimates[mode] = Estimate(
            length_counts=tuple(length_counts),
            longest_ms=max((clip.duration_ms for clip in clips), default=0),
            max_segments=max(
                (sum(p.segment_id is not None for p in clip.pieces) for clip in clips), default=0
            ),
            requests=len(clips),
            audio_ms=sum(c.duration_ms for c in clips),
            units=sum(c.estimated_units for c in clips),
        )
    return estimates


def timeline(mode: str, clips: Sequence[BatchClip], job_id: str | None) -> dict:
    manifest = []
    for i, clip in enumerate(clips, 1):
        manifest.append(
            {
                "file": f"clip-{i:04d}.wav",
                "duration_ms": clip.duration_ms,
                "pieces": [asdict(p) | {"clip_end_ms": p.clip_end_ms} for p in clip.pieces],
            }
        )
    return {"mode": mode, "job_id": job_id, "clips": manifest}


def export_clips(
    audio: Path, directory: Path, mode: str, clips: Sequence[BatchClip], job_id: str | None = None
) -> None:
    """Publish complete WAVs and their time maps together, to a new directory."""
    if directory.exists():
        raise ValueError("출력 폴더는 새 경로로 지정하세요.")
    with TemporaryDirectory(dir=directory.parent) as temp:
        staged = Path(temp) / "clips"
        staged.mkdir()
        manifest = timeline(mode, clips, job_id)
        for item, clip in zip(manifest["clips"], clips, strict=True):
            (staged / item["file"]).write_bytes(render_batch_wav(audio, clip))
        (staged / "timeline.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        staged.rename(directory)


def replay_responses(directory, result, manifest, clips):
    """Map saved provider responses onto the local baseline without altering the job."""
    expected = timeline(manifest.get("mode"), clips, str(result.job_id))
    if "job_id" not in manifest:
        del expected["job_id"]  # Older exports can only be checked against their full timeline.
    if manifest != expected:
        raise ValueError("작업 또는 클립 시각 대응표가 현재 전송 계획과 다릅니다.")
    assignments = {}
    for item, clip in zip(expected["clips"], clips, strict=True):
        path = directory / Path(item["file"]).with_suffix(".json")
        body = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(body, dict):
            raise ValueError(f"{path.name}: CLOVA 응답 객체가 필요합니다.")
        if body.get("result") == "FAILED":
            assignments.update(
                {
                    p.segment_id: Assignment("failed", reason="provider_failed")
                    for p in clip.pieces
                    if p.segment_id is not None
                }
            )
        else:
            assignments.update(assign_response(clip, parse_recognition(body)))
    rows = []
    for segment in result.segments:
        choice = assignments.get(segment.segment_id, Assignment("not_selected"))
        rows.append(
            {
                "segment_id": segment.segment_id,
                "start_ms": segment.start_ms,
                "end_ms": segment.end_ms,
                "local_text": segment.local_text,
                "text": choice.replacement if choice.state == "replaced" else segment.local_text,
                "state": choice.state,
                "reason": choice.reason,
            }
        )
    return {
        "job_id": str(result.job_id),
        "mode": manifest["mode"],
        "segments": rows,
        "text": "\n".join(row["text"] for row in rows),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="저장한 웹 결과의 CLOVA 전송 방식별 무호출 비교")
    parser.add_argument("result", type=Path, help="웹 작업의 result.json")
    parser.add_argument(
        "--budget", type=Decimal, help="CLOVA 실행 기록이 없는 로컬 결과의 예산 비율(0~1)"
    )
    parser.add_argument("--unit-price-krw", type=Decimal, help="15초당 비교 단가(원)")
    parser.add_argument("--max-gap-ms", type=int, default=1000)
    parser.add_argument("--max-clip-ms", type=int, default=300_000)
    parser.add_argument("--export-mode", choices=MODES)
    parser.add_argument("--audio", type=Path, help="작업에 사용한 정규화 WAV (16 kHz mono PCM16)")
    parser.add_argument("--export-dir", type=Path, help="클립과 시각 대응표를 저장할 새 폴더")
    parser.add_argument(
        "--replay-dir", type=Path, help="timeline.json 및 클립별 CLOVA 응답 JSON 폴더"
    )
    args = parser.parse_args(argv)
    export_args = (args.export_mode, args.audio, args.export_dir)
    if any(export_args) and not all(export_args):
        parser.error("--export-mode, --audio, --export-dir를 함께 지정하세요.")
    price = args.unit_price_krw
    if args.replay_dir and any(export_args):
        parser.error("응답 재생과 WAV 내보내기는 따로 실행하세요.")
    if price is not None and (not price.is_finite() or price < 0):
        parser.error("단가는 0 이상의 유한한 숫자여야 합니다.")
    if args.budget is not None and (not args.budget.is_finite() or not 0 <= args.budget <= 1):
        parser.error("예산 비율은 0~1이어야 합니다.")
    try:
        result = PipelineResult.model_validate_json(args.result.read_bytes())
        if result.clova is not None:
            if args.budget is not None:
                parser.error("CLOVA 실행 기록이 있는 작업은 저장된 예산과 선택 구간을 사용합니다.")
            allowed = result.clova.allowed_units
            targets = [window.target for window in result.clova.windows]
        else:
            if args.budget is None:
                parser.error("CLOVA 실행 기록이 없는 작업에는 --budget이 필요합니다.")
            allowed = estimated_budget_units(result.duration_ms, args.budget, CLOVA_UNIT_MS)
            targets = choose_targets(result, allowed)
        regions = result.transcription_v2.vad_regions if result.transcription_v2 else []
        if args.replay_dir:
            manifest = json.loads(
                (args.replay_dir / "timeline.json").read_text(encoding="utf-8-sig")
            )
            if not isinstance(manifest, dict):
                raise ValueError("클립 시각 대응표의 형식이 올바르지 않습니다.")
            clips = plan_clips(
                manifest.get("mode"),
                [s.segment_id for s in result.segments],
                targets,
                regions,
                max_gap_ms=args.max_gap_ms,
                max_clip_ms=args.max_clip_ms,
            )
            report = replay_responses(args.replay_dir, result, manifest, clips)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0
        estimates = compare_targets(
            [s.segment_id for s in result.segments],
            targets,
            regions,
            max_gap_ms=args.max_gap_ms,
            max_clip_ms=args.max_clip_ms,
        )
        if args.export_mode:
            if estimates[args.export_mode].units > allowed:
                parser.error("선택한 전송 계획이 예산을 초과합니다.")
            clips = plan_clips(
                args.export_mode,
                [s.segment_id for s in result.segments],
                targets,
                regions,
                max_gap_ms=args.max_gap_ms,
                max_clip_ms=args.max_clip_ms,
            )
            export_clips(args.audio, args.export_dir, args.export_mode, clips, str(result.job_id))
    except ValidationError:
        parser.error("지원되는 웹 작업 결과 JSON인지 확인하세요.")
    except (OSError, ValueError, wave.Error, EOFError, ServiceError) as exc:
        parser.error(str(exc))

    price_note = f" · 단위당 {price}원" if price is not None else ""
    print(
        f"원본 {result.duration_ms / 1000:.3f}초 · 선택 {len(targets)}구간 · CLOVA 예산 {allowed}단위{price_note}"
    )
    print("방식\t요청 수\t전송 초\t15초 단위\t예상 비용(원)\t예산")
    labels = {
        "individual": "개별 전송",
        "continuous": "연속 묶음",
        "concatenated": "선택 구간 연결",
    }
    for mode, estimate in estimates.items():
        status = "범위 내" if estimate.units <= allowed else "초과"
        amount = f"{estimate.units * price:f}" if price is not None else "미설정"
        print(
            f"{labels[mode]}\t{estimate.requests}\t{estimate.audio_ms / 1000:.3f}\t"
            f"{estimate.units}\t{amount}\t{status}"
        )
    print("\n요청 길이 분포 (계획 건수, 구간별 상한 포함)")
    print(
        "방식\t개별 대비 감소\t최장(초)\t요청당 최대 원본 구간\t≤15초\t15~30초\t30~60초\t60~120초\t>120초"
    )
    individual = estimates["individual"].requests
    for mode, estimate in estimates.items():
        saved = individual - estimate.requests
        reduction = f"{saved}건 ({saved / individual:.1%})" if individual else "0건"
        counts = "\t".join(str(count) for count in estimate.length_counts)
        print(
            f"{labels[mode]}\t{reduction}\t{estimate.longest_ms / 1000:.3f}\t{estimate.max_segments}\t{counts}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
