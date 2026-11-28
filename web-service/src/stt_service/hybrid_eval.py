"""Find good λ / budget / Gemini prompt values on 서우's results + AI Hub answer labels.

Expensive calls happen once and are cached in --work:
  1. Gemini, once per prompt variant per file  -> work/<id>/llm_<variant>.json (spans + tokens)
  2. CLOVA, once per segment per file           -> work/<id>/clova.json (resumes if stopped)
Then every (variant, λ, budget) combination is computed offline for free.

    .venv\\Scripts\\python -m stt_service.hybrid_eval ^
        --zip "...\\stt처리샘플500.zip" --audio-dir C:\\aihub\\71314\\Validation\\01.원천데이터 ^
        --count 10 --clova var\\clova.json --gemini var\\vertex.json ^
        --prompts hybrid-prompts.example.json --work var\\eval

Accuracy = character error rate (CER) against the label's utterance "form" text,
spaces and punctuation ignored. The answer text is split across segments by
aligning it to the local text, so every combination is scored on the same split.
Outputs (numbers only, no transcript text): work/summary.csv, work/per_file.csv,
work/gemini_tokens.csv, work/metrics.csv.

Cost/quality metrics (11/28): with E = character errors and C = won,
  recovery   = (E_local - E) / (E_local - E_clova_full)   share of the full-CLOVA gain
  cost_ratio = C / C_clova_full
  efficiency = recovery / cost_ratio                     > 1: more gain per won than full CLOVA
  won_per_fixed_error = C / (E_local - E)
C = CLOVA units x 5 won + Gemini tokens (thinking billed as output) x price x USD/KRW.
--clova-full also sends each whole recording once (the real "CLOVA only" baseline);
"random" rows pick segments at random under the same budget (mean of 50 draws).
"""

import argparse
import csv
import json
import random
import shutil
import sys
import tempfile
import zipfile
from collections import defaultdict
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path

from stt_service.adapters.engines.clova import ClovaClient, ClovaStopped, cut_wav
from stt_service.adapters.transcript_v2 import load_v2
from stt_service.domain.models import ServiceError, mock_allowed_units
from stt_service.domain.results import Segment
from stt_service.domain.selection import SelectionConfig, billable_units, select_segments

WON_PER_UNIT = 5
# Vertex Gemini 3.8 Flash, non-global (Seoul) endpoint, intro price through 2026-12-31,
# USD per 1M tokens (cloud.google.com/vertex-ai/generative-ai/pricing, checked 2026-11-28).
GEMINI_IN_USD = 0.825
GEMINI_OUT_USD = 4.125
GEMINI_GLOBAL_USD = (0.75, 3.75)  # same model on the global endpoint (API-key mode)
RANDOM_DRAWS = 50
AUDIO_SUFFIXES = {".wav", ".mp3", ".m4a", ".flac", ".ogg", ".aac", ".mp4"}


# ---------- accuracy ----------


def normalize(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch.isalnum())


def edit_distance(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    previous = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        current = [i]
        for j, y in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (x != y)))
        previous = current
    return previous[-1]


def split_reference(ref: str, pieces: Sequence[str], band: int = 400) -> list[str]:
    """Cut ref into len(pieces) parts where an edit alignment of "".join(pieces) meets it.

    Banded DP around the proportional diagonal (±band chars) keeps a 40-minute
    recording to a few seconds in pure Python.
    """
    hyp = "".join(pieces)
    n, m = len(hyp), len(ref)
    if n == 0 or not pieces:
        return [""] * (len(pieces) - 1) + [ref] if pieces else []
    infinity = 1 << 30
    low, rows, previous = [0] * (n + 1), [], []
    for i in range(n + 1):
        centre = i * m // n
        first, last = max(0, centre - band), min(m, centre + band)
        low[i] = first
        current, back = [infinity] * (last - first + 1), bytearray(last - first + 1)
        for j in range(first, last + 1):
            k = j - first
            if i == 0:
                current[k], back[k] = j, 2
                continue
            best, move = infinity, 0
            offset = low[i - 1]
            if 0 <= j - 1 - offset < len(previous):  # match / substitute
                best = previous[j - 1 - offset] + (hyp[i - 1] != ref[j - 1])
            if 0 <= j - offset < len(previous) and previous[j - offset] + 1 < best:
                best, move = previous[j - offset] + 1, 1  # extra hypothesis char
            if k > 0 and current[k - 1] + 1 < best:
                best, move = current[k - 1] + 1, 2  # missing reference char
            current[k], back[k] = best, move
        rows.append(back)
        previous = current
    position = [0] * (n + 1)
    i, j = n, m
    while i > 0 or j > 0:
        move = rows[i][j - low[i]] if 0 <= j - low[i] < len(rows[i]) else 2
        if i > 0 and move in (0, 1):
            position[i] = j
            j -= move == 0
            i -= 1
        else:
            j -= 1
    position[n] = m
    cuts, total = [0], 0
    for piece in pieces[:-1]:
        total += len(piece)
        cuts.append(position[total])
    cuts.append(m)
    return [ref[cuts[t] : cuts[t + 1]] for t in range(len(pieces))]


def references_by_segment(utterances: Sequence[Mapping], segments: Sequence[Segment]) -> dict:
    """Split the whole answer text across segments by aligning it to the local text.

    Answer utterances run straight across segment borders, so a time split
    gave each border's words to the wrong side (CER ~42% instead of ~10% on
    C221111). Aligning text keeps the per-segment sum equal to the whole-file
    local CER, and CLOVA text is then scored against the same pieces.
    """
    ordered = sorted(utterances, key=lambda item: float(item["start"]))
    ref = normalize("".join(item.get("form") or "" for item in ordered))
    pieces = split_reference(ref, [normalize(s.local_text) for s in segments])
    return {s.segment_id: piece for s, piece in zip(segments, pieces, strict=True)}


# ---------- one file ----------


class Recording:
    def __init__(self, rid, segments, words, references, duration_ms):
        self.id, self.segments, self.words = rid, segments, words
        self.references, self.duration_ms = references, duration_ms
        self.ref_chars = sum(len(r) for r in references.values())
        self.local_edits = {
            s.segment_id: edit_distance(normalize(s.local_text), references[s.segment_id])
            for s in segments
        }

    @property
    def full_reference(self) -> str:
        return "".join(self.references[s.segment_id] for s in self.segments)

    def clova_edits(self, clova: Mapping[str, str]) -> dict:
        return {
            sid: edit_distance(normalize(text), self.references[sid])
            for sid, text in clova.items()
            if text
        }


def full_text_edits(text: str, ref: str, chunk: int = 400) -> int:
    """Edits of one whole-file transcript: align 400-char pieces, then sum piece distances.

    A full 14k x 14k edit distance is too slow in pure Python; the piecewise sum is
    an upper bound that matches it closely because the alignment is global.
    """
    hyp = normalize(text)
    if not hyp:
        return len(ref)
    pieces = [hyp[i : i + chunk] for i in range(0, len(hyp), chunk)]
    parts = split_reference(ref, pieces)
    return sum(edit_distance(a, b) for a, b in zip(pieces, parts, strict=True))


def random_combination(rec: Recording, clova_edits, budget, draws=RANDOM_DRAWS) -> dict:
    """Same budget, segments picked at random (mean over draws, fixed seeds)."""
    units = mock_allowed_units(rec.duration_ms, budget)
    total_edits = total_units = total_chosen = 0
    for seed in range(draws):
        order = list(rec.segments)
        random.Random(seed).shuffle(order)
        left, picked = units, set()
        for s in order:
            need = billable_units(s.end_ms - s.start_ms)
            if need <= left:
                picked.add(s.segment_id)
                left -= need
        total_edits += sum(
            clova_edits.get(sid, e) if sid in picked else e for sid, e in rec.local_edits.items()
        )
        total_units += units - left
        total_chosen += len(picked)
    return {
        "edits": round(total_edits / draws, 2),
        "sent_units": round(total_units / draws, 2),
        "chosen": round(total_chosen / draws, 2),
    }


def gemini_won(
    block: Mapping | None, usd_krw: float, price_in=GEMINI_IN_USD, price_out=GEMINI_OUT_USD
):
    if not block:
        return 0.0
    out = (block.get("output_tokens") or 0) + (block.get("thoughts_tokens") or 0)
    usd = ((block.get("prompt_tokens") or 0) * price_in + out * price_out) / 1_000_000
    return round(usd * usd_krw, 2)


def add_metrics(row: dict, local: float, full_edits: float, full_won: float) -> dict:
    won = row["clova_won"] + row["gemini_won"]
    fixed = local - row["edits"]
    gain = local - full_edits
    recovery = fixed / gain if gain > 0 else None
    cost_ratio = won / full_won if full_won else None
    return row | {
        "cer": row["edits"] / row["ref_chars"] if row["ref_chars"] else 0.0,
        "total_won": round(won, 2),
        "recovery": None if recovery is None else round(recovery, 4),
        "cost_ratio": None if cost_ratio is None else round(cost_ratio, 4),
        "efficiency": (
            round(recovery / cost_ratio, 3) if recovery is not None and cost_ratio else None
        ),
        "won_per_fixed_error": round(won / fixed, 3) if fixed > 0 else None,
    }


def ensure_clova_full(rec: Recording, wav: Path, client: ClovaClient, cache: Path) -> str:
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))["text"]
    print(f"  {rec.id} CLOVA 전체 파일 1회 전송 중...", flush=True)
    result = client.transcribe(wav.read_bytes())
    if result.error is not None:
        raise SystemExit(f"{rec.id} CLOVA 전체 파일 실패: {result.error.code}")
    _write(cache, {"text": result.text or ""})
    return result.text or ""


def pick(rec: Recording, assessments, scorer, weight, budget) -> list:
    segments = rec.segments
    if assessments is not None:
        from stt_service import hybrid_llm

        segments = hybrid_llm.attach(segments, assessments)
    units = mock_allowed_units(rec.duration_ms, budget)
    config = SelectionConfig(scorer=scorer, llm_weight=weight)
    return select_segments(segments, units, config, rec.words)


def merge_runs(rec: Recording, picked: set, gap_ms: int, max_ms: int) -> list[list]:
    """Group picked segments that follow each other (gap <= gap_ms) into one clip each."""
    runs: list[list] = []
    for s in sorted(rec.segments, key=lambda x: x.start_ms):
        if s.segment_id not in picked:
            continue
        last = runs[-1][-1] if runs else None
        if (
            last is not None
            and s.start_ms - last.end_ms <= gap_ms
            and s.end_ms - runs[-1][0].start_ms <= max_ms
        ):
            runs[-1].append(s)
        else:
            runs.append([s])
    return runs


def run_key(run: Sequence) -> str:
    return f"{run[0].start_ms}-{run[-1].end_ms}"


def merged_combination(rec: Recording, runs: Sequence, texts: Mapping[str, str]) -> dict:
    """Each run goes to CLOVA as one clip; its text replaces the run's local text."""
    in_run = {s.segment_id for run in runs for s in run}
    edits = sum(e for sid, e in rec.local_edits.items() if sid not in in_run)
    for run in runs:
        ref = "".join(rec.references[s.segment_id] for s in run)
        text = texts.get(run_key(run))
        if text:
            edits += (
                edit_distance(normalize(text), ref)
                if len(ref) < 1500
                else full_text_edits(text, ref)
            )
        else:  # empty CLOVA answer: keep local text
            edits += sum(rec.local_edits[s.segment_id] for s in run)
    units = sum(billable_units(run[-1].end_ms - run[0].start_ms) for run in runs)
    return {"edits": edits, "sent_units": units, "chosen": len(runs)}


def merge_plan(rec, llm: Mapping, budgets, variants, weight, gap_ms, max_ms) -> dict:
    """(mode, variant, budget) -> runs. NLL alone plus each named Gemini variant."""
    plans = {}
    for budget in budgets:
        chosen = pick(rec, None, "nll_word", 0, budget)
        plans[("merged_nll", "-", budget)] = merge_runs(
            rec, {c.segment_id for c in chosen}, gap_ms, max_ms
        )
        for name in variants:
            if name in llm:
                chosen = pick(rec, llm[name]["assessments"], "nll_word_llm", weight, budget)
                plans[("merged_llm", name, budget)] = merge_runs(
                    rec, {c.segment_id for c in chosen}, gap_ms, max_ms
                )
    return plans


def ensure_runs(rec: Recording, wav: Path, client: ClovaClient, cache: Path, runs) -> dict:
    done = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
    todo = [run for run in runs if run_key(run) not in done]
    for i, run in enumerate(todo, 1):
        result = client.transcribe(cut_wav(wav, run[0].start_ms, run[-1].end_ms))
        if result.error is not None and result.error.code != "PROVIDER_RESPONSE_INVALID":
            raise SystemExit(
                f"{rec.id} 묶음 {run_key(run)} CLOVA 실패: {result.error.code}. "
                "저장된 묶음은 남아 있어요. 다시 실행하면 이어서 해요."
            )
        done[run_key(run)] = result.text or ""
        _write(cache, done)
        if i % 10 == 0 or i == len(todo):
            print(f"  {rec.id} 묶음 CLOVA {i}/{len(todo)}", flush=True)
    return done


def combination(rec: Recording, clova_edits, assessments, scorer, weight, budget) -> dict:
    chosen = pick(rec, assessments, scorer, weight, budget)
    picked = {c.segment_id for c in chosen}
    edits = sum(
        clova_edits.get(sid, rec.local_edits[sid]) if sid in picked else rec.local_edits[sid]
        for sid in rec.local_edits
    )
    sent = sum(c.units for c in chosen)
    return {"edits": edits, "sent_units": sent, "chosen": len(chosen)}


# ---------- cached expensive calls ----------


def _write(path: Path, data) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def ensure_clova(rec: Recording, wav: Path, client: ClovaClient, cache: Path) -> dict:
    done = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
    for s in rec.segments:
        if s.segment_id in done:
            continue
        result = client.transcribe(cut_wav(wav, s.start_ms, s.end_ms))  # ClovaStopped propagates
        if result.error is not None and result.error.code == "PROVIDER_RESPONSE_INVALID":
            # CLOVA answered but did not finish this clip: count it, keep local text, go on.
            print(
                f"  {rec.id} 구간 {s.segment_id}: {result.error.message} → 로컬 글자 유지",
                flush=True,
            )
            failed = cache.with_name("clova_failed.json")
            ids = json.loads(failed.read_text(encoding="utf-8")) if failed.exists() else []
            _write(failed, sorted(set(ids) | {s.segment_id}))
            done[s.segment_id] = ""
            _write(cache, done)
            continue
        if result.error is not None:
            raise SystemExit(
                f"{rec.id} 구간 {s.segment_id} CLOVA 실패: {result.error.code}. "
                "저장된 구간은 남아 있어요. 다시 실행하면 이어서 해요."
            )
        done[s.segment_id] = result.text or ""
        _write(cache, done)
        if len(done) % 10 == 0 or len(done) == len(rec.segments):
            print(f"  {rec.id} CLOVA {len(done)}/{len(rec.segments)}", flush=True)
    return done


@contextmanager
def _system_prompt(text: str | None, thinking_level: str | None = None):
    from stt_service.adapters.engines import vertex

    original, extra = vertex.SYSTEM_PROMPT, vertex.EXTRA_GENERATION_CONFIG
    if text:
        vertex.SYSTEM_PROMPT = text
    if thinking_level:
        vertex.EXTRA_GENERATION_CONFIG = {"thinkingConfig": {"thinkingLevel": thinking_level}}
    try:
        yield
    finally:
        vertex.SYSTEM_PROMPT, vertex.EXTRA_GENERATION_CONFIG = original, extra


def ensure_llm(rec: Recording, variant: Mapping, gemini_path: Path, cache: Path, transport=None):
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    from stt_service import hybrid_llm

    print(f"  {rec.id} Gemini {variant['name']} 판별 중...", flush=True)
    overrides = {k: variant[k] for k in ("batch_size", "max_output_tokens") if k in variant}
    assessor = hybrid_llm.load_gemini(gemini_path, transport=transport, overrides=overrides)
    inputs = hybrid_llm.llm_inputs(rec.segments)
    if not variant.get("context", True):
        inputs = [i | {"context_before": None, "context_after": None} for i in inputs]
    if not variant.get("confidence", True):
        inputs = [i | {"confidence": None} for i in inputs]
    with _system_prompt(variant.get("system_prompt"), variant.get("thinking_level")):
        block = hybrid_llm.assess_inputs(assessor, inputs)
    _write(cache, block)
    return block


# ---------- inputs ----------


def pick_ids(available: Sequence[str], count: int | None, ids: str | None) -> list[str]:
    if ids:
        wanted = [i.strip() for i in ids.split(",") if i.strip()]
        missing = [i for i in wanted if i not in available]
        if missing:
            sys.exit(f"전사 결과에 없는 번호: {missing}")
        return wanted
    by_topic = defaultdict(list)
    for rid in sorted(available):
        by_topic[rid[0]].append(rid)
    order = []
    while len(order) < min(count or 10, len(available)):
        for topic in sorted(by_topic):  # round-robin so topics are mixed
            if by_topic[topic] and len(order) < (count or 10):
                order.append(by_topic[topic].pop(0))
    return order


def find_audio(root: Path, wanted: set[str]) -> dict[str, Path]:
    found = {}
    for path in root.rglob("*"):
        if (
            path.stem in wanted
            and path.suffix.lower() in AUDIO_SUFFIXES
            and path.stem not in found
            and path.is_file()
        ):
            found[path.stem] = path
    return found


def wav_16k(audio: Path, folder: Path, ffmpeg: str) -> Path:
    import wave

    try:
        with wave.open(str(audio), "rb") as w:
            if (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2):
                return audio
    except (wave.Error, EOFError):
        pass
    from stt_service.hybrid import _normalize

    return _normalize(audio, folder, ffmpeg)


def wav_ms(path: Path) -> int:
    import wave

    with wave.open(str(path), "rb") as w:
        return w.getnframes() * 1000 // w.getframerate()


def _floats(text: str) -> list[float]:
    return [float(x) for x in text.split(",") if x.strip()]


# ---------- main ----------


def main(argv: Sequence[str] | None = None, *, gemini_transport=None, clova_factory=None) -> int:
    p = argparse.ArgumentParser(description="λ·예산·프롬프트 적정값 시험")
    p.add_argument("--zip", type=Path, required=True, help="stt/ 와 label/ 이 든 zip")
    p.add_argument("--audio-dir", type=Path, required=True, help="원본 음성 폴더 (하위 폴더 포함)")
    p.add_argument("--count", type=int, default=10)
    p.add_argument("--ids", help="쉼표로 번호 지정 (예: A221611,C221236)")
    p.add_argument("--clova", type=Path, help="없으면 CLOVA 없이 저장된 결과만 사용")
    p.add_argument("--gemini", type=Path, help="Vertex 설정 JSON. 없으면 LLM 없는 결과만")
    p.add_argument("--prompts", type=Path, help="프롬프트 버전 목록 JSON")
    p.add_argument("--lambdas", default="0,1,2,3,4,6")
    p.add_argument("--budgets", default="0.1,0.3,0.5,0.7")
    p.add_argument(
        "--clova-full", action="store_true", help="녹음 전체도 CLOVA에 1회 보내 기준선으로"
    )
    p.add_argument(
        "--merge-budgets",
        help="붙어 있는 선택 구간을 묶어 한 번에 보내는 시험 예산 (예: 0.3,0.5). 추가 CLOVA 호출",
    )
    p.add_argument("--merge-variants", default="", help="묶음 시험할 Gemini 버전 (쉼표)")
    p.add_argument("--merge-lambda", type=float, default=3.0)
    p.add_argument("--merge-gap-ms", type=int, default=1000)
    p.add_argument("--merge-max-ms", type=int, default=300_000)
    p.add_argument("--usd-krw", type=float, help="원/달러 환율. 없으면 ECB 기준 환율을 받아 옴")
    p.add_argument("--gemini-in-usd", type=float, help="기본: 서울 0.825, global 0.75")
    p.add_argument("--gemini-out-usd", type=float, help="기본: 서울 4.125, global 3.75")
    p.add_argument("--ffmpeg", default=shutil.which("ffmpeg") or "ffmpeg")
    p.add_argument("--work", type=Path, required=True, help="캐시·결과 폴더")
    p.add_argument("--yes", action="store_true", help="예상 비용 확인 후 실제 호출")
    args = p.parse_args(argv)
    for option in ("clova", "gemini", "prompts"):
        path = getattr(args, option)
        if path is not None and not path.exists():
            sys.exit(f"--{option} 파일이 없습니다: {path}")
    args.work.mkdir(parents=True, exist_ok=True)
    variants = (
        json.loads(args.prompts.read_text(encoding="utf-8")) if args.prompts else [{"name": "base"}]
    )
    lambdas, budgets = _floats(args.lambdas), _floats(args.budgets)
    merge_variants = [v.strip() for v in args.merge_variants.split(",") if v.strip()]
    regional = (GEMINI_IN_USD, GEMINI_OUT_USD)
    if args.gemini is not None:
        settings = json.loads(args.gemini.read_text(encoding="utf-8"))
        key_mode = "api_key" in settings or settings.get("auth_mode") == "api_key"
        if key_mode or settings.get("location", "global") == "global":
            regional = GEMINI_GLOBAL_USD
    if args.gemini_in_usd is None:
        args.gemini_in_usd = regional[0]
    if args.gemini_out_usd is None:
        args.gemini_out_usd = regional[1]

    with zipfile.ZipFile(args.zip) as archive:
        names = set(archive.namelist())
        stt_ids = sorted(n[4:-5] for n in names if n.startswith("stt/") and n.endswith(".json"))
        audio = find_audio(args.audio_dir, set(stt_ids))
        if not audio:
            sys.exit(f"{args.audio_dir}에서 전사 결과와 같은 번호의 음성을 찾지 못했습니다.")
        # Only recordings whose audio is on this computer can go to CLOVA.
        ids = pick_ids(sorted(audio), args.count, args.ids)
        print(f"음성 있는 전사 {len(audio)}개 중 {len(ids)}개 시험: {', '.join(ids)}")
        loaded = {}
        for rid in ids:
            if f"label/{rid}.json" not in names:
                sys.exit(f"{rid} 정답 라벨이 zip에 없습니다.")
            stt = json.loads(archive.read(f"stt/{rid}.json").decode("utf-8-sig"))
            label = json.loads(archive.read(f"label/{rid}.json").decode("utf-8-sig"))
            loaded[rid] = (stt, label["utterance"])

    if (args.clova or args.gemini) and not args.yes:
        units = 0
        for rid in ids:
            cache = args.work / rid / "clova.json"
            done = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
            segments, _ = load_v2(loaded[rid][0])
            units += sum(
                billable_units(s.end_ms - s.start_ms) for s in segments if s.segment_id not in done
            )
        if args.clova and args.clova_full:
            for rid in ids:
                if not (args.work / rid / "clova_full.json").exists():
                    segments, _ = load_v2(loaded[rid][0])
                    last = max((s.end_ms for s in segments), default=0)
                    units += billable_units(last)
        if args.clova and args.merge_budgets:
            from types import SimpleNamespace

            for rid in ids:
                segments, words = load_v2(loaded[rid][0])
                folder = args.work / rid
                llm = {
                    v["name"]: json.loads((folder / f"llm_{v['name']}.json").read_text("utf-8"))
                    for v in variants
                    if (folder / f"llm_{v['name']}.json").exists()
                }
                rec = SimpleNamespace(
                    segments=segments,
                    words=words,
                    duration_ms=max((s.end_ms for s in segments), default=0),
                )
                cache = folder / "clova_runs.json"
                done = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
                segment_cache = folder / "clova.json"
                sent = (
                    json.loads(segment_cache.read_text(encoding="utf-8"))
                    if segment_cache.exists()
                    else {}
                )
                seen = set()
                for runs in merge_plan(
                    rec,
                    llm,
                    _floats(args.merge_budgets),
                    merge_variants,
                    args.merge_lambda,
                    args.merge_gap_ms,
                    args.merge_max_ms,
                ).values():
                    for run in runs:
                        if len(run) == 1 and run[0].segment_id in sent:
                            continue
                        if run_key(run) not in done and run_key(run) not in seen:
                            seen.add(run_key(run))
                            units += billable_units(run[-1].end_ms - run[0].start_ms)
        print("실제 호출 전 확인 (아직 아무것도 보내지 않았어요)")
        if args.clova:
            print(
                f"  CLOVA 남은 {units}단위 × {WON_PER_UNIT}원 = 약 {units * WON_PER_UNIT}원 (VAT 별도)"
            )
        if args.gemini:
            print(f"  Gemini 프롬프트 {len(variants)}개 × 파일 {len(ids)}개 (토큰은 끝나고 표로)")
        print("진행하려면 같은 명령 끝에 --yes 를 붙여 다시 실행하세요.")
        return 0
    rate = {"value": args.usd_krw}

    def usd_krw() -> float:
        """Fetched only when a Gemini cost is first needed."""
        if rate["value"] is None:
            try:
                from stt_service.application.comparison import fetch_usd_krw_rate

                quote = fetch_usd_krw_rate()
                rate["value"] = float(quote.rate)
                print(f"환율 {rate['value']:.2f}원/달러 ({quote.source}, {quote.as_of})")
            except Exception:  # noqa: BLE001 - offline: ask for the rate explicitly
                sys.exit("환율을 받아 오지 못했습니다. --usd-krw 1400 처럼 직접 넣어 주세요.")
        return rate["value"]

    client = full_client = None
    if args.clova:
        from stt_service.hybrid import _load_clova

        url, key = _load_clova(args.clova)
        client = (clova_factory or ClovaClient)(url, key)
        if args.clova_full:
            factory = clova_factory or ClovaClient
            full_client = factory(url, key, timeout_seconds=1800) if not clova_factory else client

    per_file, token_rows = [], []
    with tempfile.TemporaryDirectory(prefix="hybrid-eval-") as tmp:
        for rid in ids:
            folder = args.work / rid
            folder.mkdir(exist_ok=True)
            segments, words = load_v2(loaded[rid][0])
            wav = None
            if rid in audio:
                wav = wav_16k(audio[rid], Path(tmp), args.ffmpeg)
                duration = wav_ms(wav)
            else:
                duration = max((s.end_ms for s in segments), default=0)
            refs = references_by_segment(loaded[rid][1], segments)
            rec = Recording(rid, segments, words, refs, duration)

            clova_cache = folder / "clova.json"
            if client is not None:
                if wav is None:
                    sys.exit(f"{rid} 음성 파일을 {args.audio_dir}에서 찾지 못했습니다.")
                try:
                    clova = ensure_clova(rec, wav, client, clova_cache)
                except ClovaStopped as stop:
                    sys.exit(
                        f"CLOVA 멈춤 ({stop.error.code}): {stop.error.message} "
                        "· 받은 구간은 저장돼 있어요."
                    )
            elif clova_cache.exists():
                clova = json.loads(clova_cache.read_text(encoding="utf-8"))
            else:
                clova = {}
            c_edits = rec.clova_edits(clova)
            complete = all(s.segment_id in clova for s in segments)
            full_cache = folder / "clova_full.json"
            full_text = None
            if full_client is not None:
                full_text = ensure_clova_full(rec, wav, full_client, full_cache)
            elif full_cache.exists():
                full_text = json.loads(full_cache.read_text(encoding="utf-8"))["text"]

            llm = {}
            for v in variants:
                cache = folder / f"llm_{v['name']}.json"
                if args.gemini or cache.exists():
                    try:
                        block = ensure_llm(rec, v, args.gemini, cache, gemini_transport)
                    except ServiceError as exc:
                        hint = (
                            " → vertex.json의 max_requests_per_job을 늘려 주세요"
                            if exc.info.code == "LLM_REQUEST_LIMIT"
                            else ""
                        )
                        sys.exit(f"{rid} Gemini({v['name']}) 실패: {exc.info.code}{hint}")
                    llm[v["name"]] = block
                    token_rows.append(
                        {
                            "file": rid,
                            "variant": v["name"],
                            "requests": block.get("request_count"),
                            "prompt_tokens": block.get("prompt_tokens"),
                            "output_tokens": block.get("output_tokens"),
                            "total_tokens": block.get("total_tokens"),
                            "thoughts_tokens": block.get("thoughts_tokens"),
                            "gemini_won": gemini_won(
                                block, usd_krw(), args.gemini_in_usd, args.gemini_out_usd
                            ),
                            "flagged_segments": sum(1 for a in block["assessments"] if a["spans"]),
                            "segments": len(block["assessments"]),
                        }
                    )

            base = {"file": rid, "ref_chars": rec.ref_chars, "clova_complete": complete}
            local = sum(rec.local_edits.values())
            cloud = sum(c_edits.get(sid, e) for sid, e in rec.local_edits.items())
            all_units = sum(billable_units(s.end_ms - s.start_ms) for s in segments)
            rows = [
                {"mode": "local_only", "variant": "-", "lambda": "-", "budget": 0}
                | {"edits": local, "sent_units": 0, "chosen": 0, "gemini_won": 0.0},
                {"mode": "clova_segments", "variant": "-", "lambda": "-", "budget": 1}
                | {"edits": cloud, "sent_units": all_units, "chosen": len(segments)}
                | {"gemini_won": 0.0},
            ]
            if full_text is not None:
                full_units = billable_units(rec.duration_ms)
                rows.append(
                    {"mode": "clova_full", "variant": "-", "lambda": "-", "budget": 1}
                    | {"edits": full_text_edits(full_text, rec.full_reference)}
                    | {"sent_units": full_units, "chosen": 1, "gemini_won": 0.0}
                )
            for budget in budgets:
                rows.append(
                    {"mode": "random", "variant": "-", "lambda": "-", "budget": budget}
                    | random_combination(rec, c_edits, budget)
                    | {"gemini_won": 0.0}
                )
                rows.append(
                    {"mode": "nll_only", "variant": "-", "lambda": 0, "budget": budget}
                    | combination(rec, c_edits, None, "nll_word", 0, budget)
                    | {"gemini_won": 0.0}
                )
                for name, block in llm.items():
                    won = gemini_won(block, usd_krw(), args.gemini_in_usd, args.gemini_out_usd)
                    for weight in lambdas:
                        rows.append(
                            {"mode": "nll_llm", "variant": name, "lambda": weight}
                            | {"budget": budget}
                            | combination(
                                rec, c_edits, block["assessments"], "nll_word_llm", weight, budget
                            )
                            | {"gemini_won": won}
                        )
            if args.merge_budgets:
                plans = merge_plan(
                    rec,
                    llm,
                    _floats(args.merge_budgets),
                    merge_variants,
                    args.merge_lambda,
                    args.merge_gap_ms,
                    args.merge_max_ms,
                )
                runs_cache = folder / "clova_runs.json"
                # A run of one segment is the same clip as before: reuse its answer.
                single = {
                    run_key(r): clova[r[0].segment_id]
                    for runs in plans.values()
                    for r in runs
                    if len(r) == 1 and r[0].segment_id in clova
                }
                if client is not None:
                    unique = {
                        run_key(r): r
                        for runs in plans.values()
                        for r in runs
                        if run_key(r) not in single
                    }
                    texts = ensure_runs(rec, wav, client, runs_cache, list(unique.values()))
                elif runs_cache.exists():
                    texts = json.loads(runs_cache.read_text(encoding="utf-8"))
                else:
                    texts = {}
                texts = texts | single
                for (mode, name, budget), runs in plans.items():
                    if not all(run_key(r) in texts for r in runs):
                        continue  # not sent yet: no row rather than a wrong one
                    won = 0.0
                    if name != "-":
                        won = gemini_won(
                            llm[name], usd_krw(), args.gemini_in_usd, args.gemini_out_usd
                        )
                    rows.append(
                        {"mode": mode, "variant": name}
                        | {"lambda": args.merge_lambda if name != "-" else 0, "budget": budget}
                        | merged_combination(rec, runs, texts)
                        | {"gemini_won": won}
                    )
            full = next((r for r in rows if r["mode"] == "clova_full"), rows[1])
            full_won = full["sent_units"] * WON_PER_UNIT
            for row in rows:
                row = base | row | {"clova_won": row["sent_units"] * WON_PER_UNIT}
                per_file.append(add_metrics(row, local, full["edits"], full_won))

    _save(args.work / "per_file.csv", per_file)
    _save(args.work / "gemini_tokens.csv", token_rows)
    summary = summarize(per_file)
    _save(args.work / "summary.csv", summary)
    _save(args.work / "metrics.csv", per_file)
    best = sorted(
        (r for r in summary if not r["mode"].startswith("clova")), key=lambda r: r["cer"]
    )[:5]
    print(f"파일 {len(ids)}개 · 결과 {args.work / 'summary.csv'}")
    for r in best:
        print(
            f"  CER {r['cer']:.4f} · {r['mode']} λ={r['lambda']} 예산={r['budget']} "
            f"프롬프트={r['variant']} · 약 {r['total_won']}원 · 효율 {r['efficiency']}"
        )
    if any(not r["clova_complete"] for r in per_file):
        print("주의: CLOVA 결과가 없는 구간이 있어 그 구간은 로컬 글자로 계산했어요.")
    return 0


def summarize(rows: Sequence[Mapping]) -> list[dict]:
    """All files added up, with the same metrics as metrics.csv on the totals."""
    fields = ("edits", "ref_chars", "sent_units", "clova_won", "gemini_won")
    groups = defaultdict(lambda: dict.fromkeys(fields, 0) | {"files": 0})
    for r in rows:
        g = groups[(r["mode"], r["variant"], r["lambda"], r["budget"])]
        for f in fields:
            g[f] += r[f]
        g["files"] += 1
    local = groups.get(("local_only", "-", "-", 0))
    full = groups.get(("clova_full", "-", "-", 1)) or groups.get(("clova_segments", "-", "-", 1))
    out = []
    for (mode, variant, weight, budget), g in groups.items():
        row = (
            {"mode": mode, "variant": variant, "lambda": weight, "budget": budget}
            | {f: round(g[f], 2) for f in fields}
            | {"files": g["files"]}
        )
        if local and full:
            row = add_metrics(row, local["edits"], full["edits"], full["clova_won"])
        out.append(row)
    return sorted(out, key=lambda r: (str(r["budget"]), r.get("cer", 0)))


def _save(path: Path, rows: Sequence[Mapping]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        if not rows:
            return
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    raise SystemExit(main())
