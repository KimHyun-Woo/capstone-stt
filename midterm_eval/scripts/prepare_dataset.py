"""AI Hub 음성 데이터 → 평가 클립(16 kHz mono WAV) + 매니페스트(data/samples.csv).

데이터셋 라벨 형식을 아직 확인하지 못해서 세 가지 입력을 받는다. 데이터를 받으면 --inspect로 구조부터 본다.

    # 1) 구조 파악: 오디오 포맷·샘플레이트, 라벨 파일 예시, JSON 키 목록
    python prepare_dataset.py --inspect --root D:/aihub/Validation

    # 2-a) 긴 방송 오디오 + 라벨 JSON(발화별 시작·끝·텍스트) — 라벨 기준으로 잘라냄
    python prepare_dataset.py --root ... --format segments --group-seconds 60 --target-minutes 45

    # 2-b) 발화 단위로 이미 잘린 오디오 + 같은 이름의 라벨(txt/json)
    python prepare_dataset.py --root ... --format pairs --group-seconds 60

    # 2-c) 직접 만든 CSV (audio,start,end,text,program,genre; start/end 초, 비우면 파일 전체)
    python prepare_dataset.py --csv my_list.csv

--group-seconds: 같은 프로그램의 연속 발화를 최대 N초까지 한 클립으로 묶는다 (0이면 발화 하나 = 클립 하나).
STT의 저신뢰 판정이 파일 안 상대 순위(상위 절반)라서, 발화 하나짜리 클립은 항상 100% 검토 대상이 된다.
실제 사용(강의·회의 녹음)과 비슷하게 하려면 30~60초 묶음을 권장한다.
"""
import argparse
import csv
import json
import random
import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from normalize import normalize  # noqa: E402

AUDIO_EXT = {".wav", ".mp3", ".flac", ".m4a", ".mp4", ".pcm"}
TEXT_KEYS = ("text", "transcript", "transcription", "form", "stt", "script", "sentence", "dialog", "value", "발화", "전사")
START_KEYS = ("start", "start_time", "starttime", "begin", "startTime", "시작")
END_KEYS = ("end", "end_time", "endtime", "finish", "endTime", "끝")
PROGRAM_KEYS = ("program", "programName", "program_name", "title", "프로그램", "방송명")
GENRE_KEYS = ("genre", "category", "domain", "장르", "분야")


def ffprobe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=sample_rate,channels,codec_name",
                          "-of", "json", str(path)], capture_output=True, text=True)
    return json.loads(out.stdout or "{}")


def to_seconds(v):
    """'00:01:02.5', '62.5', 62500(ms 추정) → 초."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return v / 1000 if v > 36000 else float(v)  # 10시간 넘는 값은 ms로 본다
    s = str(v).strip()
    if ":" in s:
        parts = [float(p) for p in s.replace(",", ".").split(":")]
        return sum(p * 60 ** i for i, p in enumerate(reversed(parts)))
    return float(s)


def pick(d, keys):
    lower = {k.lower(): v for k, v in d.items()}
    for k in keys:
        if k.lower() in lower and lower[k.lower()] not in (None, ""):
            return lower[k.lower()]
    return None


def find_meta(obj, keys):
    """JSON 어디든 처음 나오는 메타데이터 값 (프로그램·장르)."""
    if isinstance(obj, dict):
        v = pick(obj, keys)
        if isinstance(v, (str, int, float)):
            return str(v)
        for x in obj.values():
            r = find_meta(x, keys)
            if r:
                return r
    elif isinstance(obj, list):
        for x in obj:
            r = find_meta(x, keys)
            if r:
                return r
    return None


def find_utterances(obj):
    """JSON 안에서 (시작, 끝, 텍스트)를 가진 dict 목록을 찾는다."""
    found = []
    if isinstance(obj, dict):
        text, start, end = pick(obj, TEXT_KEYS), pick(obj, START_KEYS), pick(obj, END_KEYS)
        if isinstance(text, str) and start is not None and end is not None:
            found.append((to_seconds(start), to_seconds(end), text))
        else:
            for v in obj.values():
                found += find_utterances(v)
    elif isinstance(obj, list):
        for v in obj:
            found += find_utterances(v)
    return found


def find_text(obj):
    if isinstance(obj, str):
        return obj
    if isinstance(obj, dict):
        v = pick(obj, TEXT_KEYS)
        if isinstance(v, str):
            return v
        for x in obj.values():
            r = find_text(x)
            if r:
                return r
    if isinstance(obj, list):
        texts = [find_text(x) for x in obj]
        return " ".join(t for t in texts if t) or None
    return None


def read_label(path):
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp949"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    return json.loads(text) if path.suffix.lower() == ".json" else text.strip()


def audio_files(root):
    return sorted(p for p in root.rglob("*") if p.suffix.lower() in AUDIO_EXT)


def inspect(root):
    audios = audio_files(root)
    labels = sorted(p for p in root.rglob("*") if p.suffix.lower() in {".json", ".txt", ".srt", ".csv"})
    print(f"오디오 {len(audios)}개, 라벨 후보 {len(labels)}개")
    print("확장자:", Counter(p.suffix.lower() for p in audios + labels).most_common())
    for a in audios[:3]:
        print("\n[오디오]", a, json.dumps(ffprobe(a), ensure_ascii=False))
    for l in labels[:3]:
        print("\n[라벨]", l)
        try:
            data = read_label(l)
        except Exception as e:
            print("  읽기 실패:", e)
            continue
        if isinstance(data, str):
            print(" ", data[:300])
        else:
            print("  최상위 키:", list(data)[:20] if isinstance(data, dict) else f"list[{len(data)}]")
            utts = find_utterances(data)
            print(f"  발화(시작·끝·텍스트) {len(utts)}개 탐지. 예:", utts[:2])
            print("  프로그램:", find_meta(data, PROGRAM_KEYS), "/ 장르:", find_meta(data, GENRE_KEYS))
            print(" ", json.dumps(data, ensure_ascii=False)[:600])


def collect_segments(root):
    """긴 오디오 + 라벨 JSON. 라벨과 같은 stem의 오디오를 찾는다."""
    by_stem = {p.stem: p for p in audio_files(root)}
    rows = []
    for label in sorted(root.rglob("*.json")):
        audio = by_stem.get(label.stem)
        if audio is None:
            continue
        data = read_label(label)
        program = find_meta(data, PROGRAM_KEYS) or audio.parent.name
        genre = find_meta(data, GENRE_KEYS) or ""
        for start, end, text in find_utterances(data):
            if end and start is not None and end > start and text.strip():
                rows.append({"audio": audio, "start": start, "end": end, "text": text, "program": program, "genre": genre})
    return rows


def collect_pairs(root):
    """발화 단위 오디오 + 같은 stem 라벨(txt/json)."""
    labels = {p.stem: p for p in root.rglob("*") if p.suffix.lower() in {".txt", ".json"}}
    rows = []
    for audio in audio_files(root):
        label = labels.get(audio.stem)
        if label is None:
            continue
        data = read_label(label)
        text = data if isinstance(data, str) else find_text(data)
        meta = data if isinstance(data, dict) else {}
        if text and text.strip():
            rows.append({"audio": audio, "start": None, "end": None, "text": text,
                         "program": find_meta(meta, PROGRAM_KEYS) or audio.parent.name,
                         "genre": find_meta(meta, GENRE_KEYS) or ""})
    return rows


def collect_csv(path):
    rows = []
    with open(path, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            rows.append({"audio": Path(r["audio"]), "start": to_seconds(r.get("start") or None),
                         "end": to_seconds(r.get("end") or None), "text": r["text"],
                         "program": r.get("program") or Path(r["audio"]).parent.name, "genre": r.get("genre", "")})
    return rows


def with_durations(rows):
    cache = {}
    for r in rows:
        if r["start"] is None:
            if r["audio"] not in cache:
                cache[r["audio"]] = float(ffprobe(r["audio"]).get("format", {}).get("duration", 0))
            r["start"], r["end"] = 0.0, cache[r["audio"]]
    return [r for r in rows if r["end"] > r["start"]]


def group(rows, max_seconds):
    """같은 오디오(긴 방송)나 같은 프로그램 폴더의 연속 발화를 max_seconds까지 묶는다."""
    if max_seconds <= 0:
        return [[r] for r in rows]
    groups, cur = [], []
    key = lambda r: (r["program"], str(r["audio"].parent) if r["start"] == 0 else str(r["audio"]))
    for r in rows:
        dur = r["end"] - r["start"]
        if cur and (key(r) != key(cur[0]) or sum(x["end"] - x["start"] for x in cur) + dur > max_seconds):
            groups.append(cur)
            cur = []
        cur.append(r)
    if cur:
        groups.append(cur)
    return groups


def sample(groups, seed, target_minutes, max_clips):
    """프로그램(장르)별로 돌아가며 뽑아 다양성을 확보. 목표 분량 또는 개수에 도달하면 멈춘다."""
    rng = random.Random(seed)
    by_program = defaultdict(list)
    for g in groups:
        by_program[(g[0]["genre"], g[0]["program"])].append(g)
    for v in by_program.values():
        rng.shuffle(v)
    keys = sorted(by_program)
    rng.shuffle(keys)
    chosen, total = [], 0.0
    while keys and total < target_minutes * 60 and len(chosen) < max_clips:
        for k in list(keys):
            if not by_program[k]:
                keys.remove(k)
                continue
            g = by_program[k].pop()
            chosen.append(g)
            total += sum(r["end"] - r["start"] for r in g)
            if total >= target_minutes * 60 or len(chosen) >= max_clips:
                break
    return chosen


def cut(group_rows, out_path):
    """구간들을 잘라 이어붙여 16 kHz mono 16-bit WAV로 저장."""
    inputs, filters = [], []
    for i, r in enumerate(group_rows):
        inputs += ["-ss", f"{r['start']:.3f}", "-to", f"{r['end']:.3f}", "-i", str(r["audio"])]
        filters.append(f"[{i}:a]aresample=16000,aformat=channel_layouts=mono[a{i}]")
    concat = "".join(f"[a{i}]" for i in range(len(group_rows))) + f"concat=n={len(group_rows)}:v=0:a=1[out]"
    cmd = ["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex", ";".join(filters + [concat]),
           "-map", "[out]", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(out_path)]
    subprocess.run(cmd, check=True)


def main():
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--root", type=Path)
    p.add_argument("--csv", type=Path)
    p.add_argument("--format", choices=("segments", "pairs"), default="segments")
    p.add_argument("--inspect", action="store_true")
    p.add_argument("--out", type=Path, default=HERE.parent / "data")
    p.add_argument("--group-seconds", type=float, default=60)
    p.add_argument("--target-minutes", type=float, default=45)
    p.add_argument("--max-clips", type=int, default=300)
    p.add_argument("--seed", type=int, default=20261016)
    args = p.parse_args()

    if args.inspect:
        return inspect(args.root)
    rows = collect_csv(args.csv) if args.csv else (collect_segments if args.format == "segments" else collect_pairs)(args.root)
    rows = with_durations(rows)
    if not rows:
        sys.exit("발화를 찾지 못했습니다. --inspect로 라벨 구조를 확인하세요.")
    chosen = sample(group(rows, args.group_seconds), args.seed, args.target_minutes, args.max_clips)

    clips = args.out / "clips"
    clips.mkdir(parents=True, exist_ok=True)
    manifest = args.out / "samples.csv"
    with open(manifest, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "path", "duration_sec", "genre", "program", "n_utterances", "ref_raw", "ref_norm"])
        for i, g in enumerate(chosen):
            cid = f"c{i:04d}"
            path = clips / f"{cid}.wav"
            cut(g, path)
            ref = " ".join(r["text"].strip() for r in g)
            dur = sum(r["end"] - r["start"] for r in g)
            w.writerow([cid, path.relative_to(args.out).as_posix(), f"{dur:.3f}", g[0]["genre"], g[0]["program"],
                        len(g), ref, normalize(ref)])
    total = sum(sum(r["end"] - r["start"] for r in g) for g in chosen)
    progs = Counter(g[0]["program"] for g in chosen)
    genres = Counter(g[0]["genre"] for g in chosen)
    print(f"클립 {len(chosen)}개, 총 {total / 60:.1f}분, 프로그램 {len(progs)}개, seed={args.seed}")
    print("장르 분포:", dict(genres))
    print("매니페스트:", manifest)


if __name__ == "__main__":
    main()
