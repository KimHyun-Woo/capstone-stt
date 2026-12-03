"""Standalone CLI to run `Whisper 28s+FB2 -> Gemini long90_v3` on ANY local audio recording.

Examples:
  # 1) 0-KRW dry-run (checks local Whisper draft + shows chunk count & estimated KRW)
  python docs/experiments/long90_v2/code/standalone/run_long90.py --audio my_lecture.m4a --dry-run

  # 2) Full 2-stage run (auto-discovers web-service/var/vertex.json & local-engine-v2.json)
  python docs/experiments/long90_v2/code/standalone/run_long90.py --audio my_lecture.m4a

  # 3) Run Stage 2 only from an existing Whisper v2 JSON or web-service result.json
  python docs/experiments/long90_v2/code/standalone/run_long90.py --audio my_lecture.wav --whisper-json whisper_v2.json --enable-gap-slots

Outputs are written to `docs/experiments/long90_v2/runs/<stem>/` (gitignored).
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import wave

sys.path.insert(0, str(Path(__file__).resolve().parent))

from long90_engine import (
    EngineOptions,
    VertexConfig,
    load_segments_from_whisper_json,
    run_long90_pipeline,
)


def find_repo_root() -> Path:
    here = Path(__file__).resolve()
    for p in here.parents:
        if (p / "web-service").is_dir() and (p / "speech2text-v2").is_dir():
            return p
    return here.parents[4]


def is_16k_mono_pcm16_wav(path: Path) -> bool:
    if path.suffix.lower() != ".wav":
        return False
    try:
        with wave.open(str(path), "rb") as wf:
            return (wf.getframerate(), wf.getnchannels(), wf.getsampwidth()) == (16000, 1, 2)
    except Exception:
        return False


def load_json_if_exists(path: Path | None) -> dict:
    if path and path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


def resolve_ffmpeg(repo_root: Path, local_cfg: dict, cli_ffmpeg: str | None, cli_ffmpeg_dir: str | None) -> str | None:
    if cli_ffmpeg and Path(cli_ffmpeg).is_file():
        return cli_ffmpeg
    dirs: list[Path] = []
    if cli_ffmpeg_dir:
        dirs.append(Path(cli_ffmpeg_dir))
    env_dir = (local_cfg.get("environment") or {}).get("STTP_FFMPEG_DIR") or os.environ.get("STTP_FFMPEG_DIR")
    if env_dir:
        dirs.append(Path(env_dir))
    dirs.append(repo_root / "web-service" / "var" / "tools")
    for d in dirs:
        for exe in ("ffmpeg.exe", "ffmpeg"):
            cand = d / exe
            if cand.is_file():
                return str(cand)
    return shutil.which("ffmpeg")


def ensure_16k_wav(audio_path: Path, out_dir: Path, ffmpeg_exe: str | None) -> Path:
    if is_16k_mono_pcm16_wav(audio_path):
        return audio_path
    dst = out_dir / "input_16k.wav"
    if dst.is_file() and is_16k_mono_pcm16_wav(dst):
        return dst
    if not ffmpeg_exe:
        raise RuntimeError(
            "ffmpeg not found. Pass --ffmpeg <path> or --ffmpeg-dir <dir>, or supply a 16kHz mono 16-bit WAV."
        )
    cmd = [ffmpeg_exe, "-y", "-i", str(audio_path), "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(dst)]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0 or not dst.is_file():
        raise RuntimeError(f"ffmpeg conversion failed (exit={proc.returncode}): {proc.stderr[-300:]}")
    return dst


def resolve_whisper_runtime(
    repo_root: Path,
    local_cfg: dict,
    cli_python: str | None,
    cli_asset_root: str | None,
    cli_ffmpeg_dir: str | None,
) -> tuple[Path, dict[str, str]]:
    py_cands: list[Path] = []
    if cli_python:
        py_cands.append(Path(cli_python))
    cmd_list = local_cfg.get("command") or []
    if isinstance(cmd_list, list) and cmd_list:
        py_cands.append(Path(str(cmd_list[0])))
    py_cands.extend(
        [
            repo_root / "speech2text-v2" / ".venv" / "Scripts" / "python.exe",
            repo_root / "speech2text-v2" / ".venv" / "bin" / "python",
            repo_root / ".venv-eval" / "Scripts" / "python.exe",
        ]
    )
    py_exe = next((p for p in py_cands if p.is_file()), None)
    if py_exe is None:
        raise RuntimeError(
            "Could not find speech2text-v2 Python runtime. Pass --whisper-python <path> "
            "or provide --whisper-json <existing_v2.json>."
        )

    env = os.environ.copy()
    env.update({k: str(v) for k, v in (local_cfg.get("environment") or {}).items()})
    if cli_asset_root:
        env["STTP_ASSET_ROOT"] = cli_asset_root
    elif "STTP_ASSET_ROOT" not in env and (repo_root / "stt-assets").is_dir():
        env["STTP_ASSET_ROOT"] = str(repo_root / "stt-assets")
    if cli_ffmpeg_dir:
        env["STTP_FFMPEG_DIR"] = cli_ffmpeg_dir
    elif "STTP_FFMPEG_DIR" not in env and (repo_root / "web-service" / "var" / "tools").is_dir():
        env["STTP_FFMPEG_DIR"] = str(repo_root / "web-service" / "var" / "tools")

    s2t_dir = repo_root / "speech2text-v2"
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{s2t_dir}{os.pathsep}{existing_pp}" if existing_pp else str(s2t_dir)
    env["PYTHONUTF8"] = "1"
    env["HF_HUB_OFFLINE"] = "1"
    env["TRANSFORMERS_OFFLINE"] = "1"
    env["HF_HUB_DISABLE_TELEMETRY"] = "1"
    return py_exe, env


def run_local_whisper_v2(
    repo_root: Path,
    wav_16k: Path,
    out_json: Path,
    local_cfg: dict,
    *,
    cli_python: str | None,
    cli_asset_root: str | None,
    cli_ffmpeg_dir: str | None,
) -> dict:
    if out_json.is_file():
        print(f"[whisper] reusing cached local draft: {out_json.name}", flush=True)
        return json.loads(out_json.read_text(encoding="utf-8"))

    py_exe, env = resolve_whisper_runtime(repo_root, local_cfg, cli_python, cli_asset_root, cli_ffmpeg_dir)
    tmp_out = out_json.with_suffix(".json.tmp")
    if tmp_out.exists():
        tmp_out.unlink()
    cmd = [
        str(py_exe),
        "-X",
        "utf8",
        "-m",
        "transcription_pipeline.cli",
        "--audio-path",
        str(wav_16k),
        "--output-path",
        str(tmp_out),
    ]
    print("[whisper] running local speech2text-v2 (28s+FB2)...", flush=True)
    t0 = time.monotonic()
    proc = subprocess.run(cmd, cwd=str(repo_root / "speech2text-v2"), env=env)
    dt = round(time.monotonic() - t0, 1)
    if proc.returncode != 0 or not tmp_out.is_file():
        raise RuntimeError(f"speech2text-v2 failed (exit={proc.returncode}) after {dt}s.")
    tmp_out.replace(out_json)
    print(f"[whisper] done in {dt}s -> {out_json.name}", flush=True)
    return json.loads(out_json.read_text(encoding="utf-8"))


def resolve_vertex_config(repo_root: Path, args: argparse.Namespace) -> VertexConfig | None:
    if args.dry_run:
        return None
    vpath = Path(args.vertex_config) if args.vertex_config else (repo_root / "web-service" / "var" / "vertex.json")
    vdoc = load_json_if_exists(vpath)
    project_id = (
        args.project_id
        or vdoc.get("project_id")
        or os.environ.get("VERTEX_PROJECT_ID")
        or os.environ.get("GOOGLE_CLOUD_PROJECT")
    )
    if not project_id or str(project_id).startswith("replace-with"):
        raise RuntimeError(
            "Vertex project_id not configured. Pass --project-id <ID>, set VERTEX_PROJECT_ID, "
            "or configure web-service/var/vertex.json."
        )
    location = args.location or vdoc.get("location") or os.environ.get("VERTEX_LOCATION") or "global"
    model = args.model or vdoc.get("model") or os.environ.get("VERTEX_MODEL") or "gemini-3.8-flash"
    return VertexConfig(project_id=str(project_id), location=str(location), model=str(model))


def write_outputs(out_dir: Path, result: dict) -> None:
    summary = result["summary"]
    segs = result["segments"]
    chunks = result["chunks"]

    # 1. Numeric-only report (no transcript text)
    report_obj = {"summary": summary, "chunks": chunks}
    (out_dir / "long90_report.json").write_text(json.dumps(report_obj, ensure_ascii=False, indent=2), encoding="utf-8")

    # 2. Full timestamped segments JSON
    (out_dir / "long90_result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    # 3. Clean final transcript
    final_txt = "\n".join(s["long90_text"] for s in segs if s["long90_text"].strip())
    (out_dir / "long90_transcript.txt").write_text(final_txt + "\n", encoding="utf-8")

    # 4. Side-by-side LOCAL vs LONG90 comparison
    lines = [
        f"=== LONG90 COMPARISON ({summary['dur_min']} min, {summary['n_total_segs']} segs, {summary['primary_chunks']} chunks) ===",
        f"Cost (2026-12-03): {summary['krw_2026']} KRW ({summary['cost_ratio_vs_clova_2026_pct']}% of CLOVA {summary['clova_full_ref_krw']} KRW) | 2027 ref: {summary['krw_2027_ref']} KRW",
        f"Latency p50/p90/p95/max: {summary['lat_p50_p90_p95_max_s']}s | wall: {summary['wall_s']}s | safety_blocks: {summary['safety_blocks']}",
        "",
    ]
    for s in segs:
        gap_tag = " [GAP]" if s["is_gap"] else ""
        lines.append(
            f"[seg #{s['segment_id']:03d} | c{s['chunk']:02d} | {s['start_ms']/1000:6.1f}-{s['end_ms']/1000:6.1f}s{gap_tag} | dLen={s['delta_chars']:+d}]"
        )
        lines.append(f"  LOCAL : {s['local_text']}")
        lines.append(f"  LONG90: {s['long90_text']}")
        lines.append("")
    (out_dir / "long90_compare.txt").write_text("\n".join(lines), encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Run standalone Whisper 28s+FB2 -> Gemini long90_v3 on local audio.")
    p.add_argument("--audio", required=True, help="Input audio file (.m4a, .wav, .mp3, etc.)")
    p.add_argument("--whisper-json", default=None, help="Existing speech2text-v2 JSON or web-service result.json (skips local Whisper)")
    p.add_argument("--out-dir", default=None, help="Output directory (default: docs/experiments/long90_v2/runs/<stem>)")
    p.add_argument("--dry-run", action="store_true", help="0-KRW plan only: print chunk count & estimated cost without calling Vertex")

    # Vertex configuration (auto-loaded from web-service/var/vertex.json if present)
    p.add_argument("--vertex-config", default=None, help="Path to vertex.json (default: web-service/var/vertex.json)")
    p.add_argument("--project-id", default=None, help="Override GCP project_id")
    p.add_argument("--location", default=None, help="Override Vertex location (default: global)")
    p.add_argument("--model", default=None, help="Override Gemini model (default: gemini-3.8-flash)")

    # Local Whisper / ffmpeg overrides (auto-loaded from web-service/var/local-engine-v2.json if present)
    p.add_argument("--local-engine-config", default=None, help="Path to local-engine-v2.json")
    p.add_argument("--whisper-python", default=None, help="Python executable for speech2text-v2")
    p.add_argument("--asset-root", default=None, help="Override STTP_ASSET_ROOT directory")
    p.add_argument("--ffmpeg", default=None, help="Path to ffmpeg executable")
    p.add_argument("--ffmpeg-dir", default=None, help="Directory containing ffmpeg executable")

    # Tuning / bug-fixing flags
    p.add_argument("--enable-gap-slots", action="store_true", help="Insert empty-draft gap slots for >=min-gap-ms Whisper gaps (P1)")
    p.add_argument("--min-gap-ms", type=int, default=4000, help="Minimum gap ms for empty-slot insertion (default: 4000)")
    p.add_argument("--chunk-sec", type=float, default=90.0, help="Target long-chunk duration in seconds (default: 90)")
    p.add_argument("--max-chunk-sec", type=float, default=105.0, help="Maximum long-chunk duration in seconds (default: 105)")
    p.add_argument("--workers", type=int, default=6, help="Parallel chunk worker threads (default: 6)")
    p.add_argument("--timeout", type=float, default=45.0, help="Per-request HTTP timeout seconds (default: 45)")
    p.add_argument("--safety-half-retries", type=int, default=1, help="Extra retries on a SAFETY-blocked 45s half (default: 1)")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo_root = find_repo_root()
    audio_path = Path(args.audio).resolve()
    if not audio_path.is_file():
        print(f"ERROR: audio file not found: {audio_path}", file=sys.stderr)
        return 1

    run_id = audio_path.stem
    out_dir = Path(args.out_dir).resolve() if args.out_dir else (
        repo_root / "docs" / "experiments" / "long90_v2" / "runs" / run_id
    )
    out_dir.mkdir(parents=True, exist_ok=True)

    local_cfg_path = (
        Path(args.local_engine_config)
        if args.local_engine_config
        else (repo_root / "web-service" / "var" / "local-engine-v2.json")
    )
    local_cfg = load_json_if_exists(local_cfg_path)
    ffmpeg_exe = resolve_ffmpeg(repo_root, local_cfg, args.ffmpeg, args.ffmpeg_dir)
    wav_16k = ensure_16k_wav(audio_path, out_dir, ffmpeg_exe)

    if args.whisper_json:
        wdoc = json.loads(Path(args.whisper_json).resolve().read_text(encoding="utf-8"))
    else:
        wdoc = run_local_whisper_v2(
            repo_root,
            wav_16k,
            out_dir / "whisper_v2.json",
            local_cfg,
            cli_python=args.whisper_python,
            cli_asset_root=args.asset_root,
            cli_ffmpeg_dir=args.ffmpeg_dir,
        )

    base_segs = load_segments_from_whisper_json(wdoc, max_seg_sec=15.0)
    if not base_segs:
        print("ERROR: no speech segments found in Whisper JSON.", file=sys.stderr)
        return 1

    opts = EngineOptions(
        target_chunk_sec=args.chunk_sec,
        max_chunk_sec=args.max_chunk_sec,
        workers=args.workers,
        timeout_sec=args.timeout,
        safety_half_retries=args.safety_half_retries,
        enable_gap_slots=args.enable_gap_slots,
        min_gap_ms=args.min_gap_ms,
    )
    vcfg = resolve_vertex_config(repo_root, args)

    res = run_long90_pipeline(
        run_id=run_id,
        wav_path=wav_16k,
        base_segs=base_segs,
        cfg=vcfg,
        opts=opts,
        cache_dir=out_dir / "cache_gemini",
        dry_run=args.dry_run,
    )

    if args.dry_run:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    write_outputs(out_dir, res)
    print("\n=== LONG90 SUMMARY ===")
    print(json.dumps(res["summary"], ensure_ascii=False, indent=2))
    print(f"\nOutputs saved to: {out_dir}")
    print("  - long90_compare.txt    (LOCAL vs LONG90 side-by-side)")
    print("  - long90_transcript.txt (final text)")
    print("  - long90_result.json    (timestamped segments)")
    print("  - long90_report.json    (numeric telemetry)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
