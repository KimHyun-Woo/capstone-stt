"""4단계: AI Hub 「방송콘텐츠 대화체 음성인식 데이터」(dataSetSn=71314) → 평가 클립(16 kHz mono WAV) + data/samples.csv

데이터 이용정책 준수: 이 스크립트는 화면에 전사 원문을 출력하지 않는다 (구조·집계값만).
데이터·클립·매니페스트는 팀 PC 밖으로 내보내지 않는다 (커밋·업로드 금지, 해외 서버 전송 금지).

    # 1) 구조 확인 — 오디오 포맷, 라벨 키 구조(값은 길이만), 발화 수, 비식별·용어·잡음 통계
    python prepare_dataset.py --inspect --root D:/aihub/71314/Validation

    # 2) 클립 생성 + 샘플링 — 같은 구간을 두 가지로 자른다
    python prepare_dataset.py --root D:/aihub/71314/Validation --window-seconds 60 --target-minutes 40 --term-ratio 0.3

두 조건 (같은 구간, id 동일):
  wide      넓게: 방송에서 연속 구간을 통째로 (발화 사이 공백·배경음 포함) → data/samples_wide.csv, clips/wide/
  utterance 발화만: 같은 구간에서 발화(1초 이상)만 잘라 이어 붙임 → data/samples_utterance.csv, clips/utterance/
구간은 비식별 발화나 --max-gap초 넘는 공백에서 끊는다. 통계는 data/prep_stats.json.
"""
import argparse
import csv
import json
import math
import random
import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from normalize import DEIDENT_RE, DUAL_PICK, DUAL_RE, normalize  # noqa: E402

AUDIO_EXT = {".wav", ".mp3", ".flac", ".m4a", ".mp4", ".pcm", ".aac"}
# 키 이름 후보 (실제 키는 --inspect로 확인 후 필요하면 여기만 고친다)
REF_KEYS = ("original_form", "originalForm")
FORM_KEYS = ("form", "text", "transcript")
START_KEYS = ("start", "start_time", "startTime")
END_KEYS = ("end", "end_time", "endTime")
TERM_KEYS = ("term", "terms")
ENV_KEYS = ("environment", "env")
NUMBER_KEYS = ("hangeulToNumber", "hangeul_to_number", "numbers")
ENGLISH_KEYS = ("hangeulToEnglish", "hangeul_to_english")
DOMAIN_KEYS = ("category", "domain", "분야")
PROGRAM_KEYS = ("program", "programName", "title")
SAFE_VALUE_KEYS = {k.lower() for k in (*ENV_KEYS, *DOMAIN_KEYS, "program", "publisher", "gender", "age", "role",
                                       "media", "format", "samplerate", "sample_rate", "channel")}


# ---------- JSON 탐색 ----------
def pick(d, keys):
    lower = {k.lower(): v for k, v in d.items()}
    for k in keys:
        if k.lower() in lower and lower[k.lower()] not in (None, ""):
            return lower[k.lower()]
    return None


def find_meta(obj, keys, depth=0):
    """JSON 안에서 처음 나오는 메타 문자열 값 (발화 목록 안은 보지 않음)."""
    if depth > 4:
        return None
    if isinstance(obj, dict):
        v = pick(obj, keys)
        if isinstance(v, (str, int, float)):
            return str(v)
        for x in obj.values():
            if isinstance(x, dict):
                r = find_meta(x, keys, depth + 1)
                if r:
                    return r
    return None


def utterance_lists(obj, path="$"):
    """start·end를 가진 dict들의 배열을 찾는다 → [(경로, 배열)]"""
    found = []
    if isinstance(obj, list) and obj and all(isinstance(x, dict) for x in obj[:5]):
        if all(pick(x, START_KEYS) is not None and pick(x, END_KEYS) is not None for x in obj[:5]):
            return [(path, obj)]
    if isinstance(obj, dict):
        for k, v in obj.items():
            found += utterance_lists(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:3]):
            found += utterance_lists(v, f"{path}[{i}]")
    return found


def strings_in(obj, prefer=("term", "word", "text", "value", "form")):
    """term 필드처럼 구조를 모르는 값에서 단어 문자열만 뽑는다 (위치 숫자는 버림)."""
    if isinstance(obj, str):
        return [obj] if obj.strip() else []
    if isinstance(obj, dict):
        v = pick(obj, prefer)
        if isinstance(v, str):
            return [v] if v.strip() else []
        return [s for x in obj.values() for s in strings_in(x, prefer)]
    if isinstance(obj, list):
        return [s for x in obj for s in strings_in(x, prefer)]
    return []


HANGUL_ONLY = re.compile(r"^[가-힣\s.,·]+$")
DIGIT_RE, LATIN_RE = re.compile(r"\d"), re.compile(r"[A-Za-z]")


def mapping_pairs(obj, marker):
    """hangeulToNumber·hangeulToEnglish 같은 표기 대응 → [(숫자/영문 표기, 한글 읽기)].

    키 이름에 기대지 않고 내용으로 판단한다: marker(숫자 또는 영문)가 든 문자열 = 표기, 한글만 있는 문자열 = 읽기.
    """
    pairs = []
    items = obj if isinstance(obj, list) else [obj] if isinstance(obj, dict) else []
    for it in items:
        values = [v for v in (it.values() if isinstance(it, dict) else it if isinstance(it, list) else []) if isinstance(v, str)]
        form = next((v for v in values if marker.search(v)), None)
        han = next((v for v in values if v != form and HANGUL_ONLY.match(v.strip() or "x")), None)
        if form and han:
            pairs.append((form.strip(), han.strip()))
    return pairs


def number_pairs(obj):
    return mapping_pairs(obj, DIGIT_RE)


def english_pairs(obj):
    return mapping_pairs(obj, LATIN_RE)


def to_seconds(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    if ":" in s:
        parts = [float(p) for p in s.replace(",", ".").split(":")]
        return sum(p * 60 ** i for i, p in enumerate(reversed(parts)))
    return float(s)


def read_json(path):
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp949"):
        try:
            return json.loads(raw.decode(enc))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
    raise ValueError(f"JSON을 읽을 수 없음: {path.name}")


def ffprobe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration,format_name:stream=sample_rate,channels,codec_name",
                          "-of", "json", str(path)], capture_output=True, text=True)
    return json.loads(out.stdout or "{}")


def audio_files(root):
    return sorted(p for p in root.rglob("*") if p.suffix.lower() in AUDIO_EXT)


# ---------- 구조 확인 (원문 비출력) ----------
def schema(obj, indent=0, key="", max_lines=60, out=None):
    out = [] if out is None else out
    pad = "  " * indent
    if len(out) >= max_lines:
        return out
    if isinstance(obj, dict):
        out.append(f"{pad}{key}{{}} {len(obj)}개 키")
        for k, v in obj.items():
            schema(v, indent + 1, f"{k}: ", max_lines, out)
    elif isinstance(obj, list):
        out.append(f"{pad}{key}[] 길이 {len(obj)}")
        if obj:
            schema(obj[0], indent + 1, "[0]: ", max_lines, out)
    elif isinstance(obj, str):
        name = key.rstrip(": ").lower()
        shown = repr(obj[:30]) if name in SAFE_VALUE_KEYS else f"<문자열 {len(obj)}자>"
        out.append(f"{pad}{key}{shown}")
    else:
        out.append(f"{pad}{key}{type(obj).__name__} {obj!r}"[:120])
    return out


def inspect(root, n_files):
    audios = audio_files(root)
    labels = sorted(root.rglob("*.json"))
    print(f"오디오 {len(audios)}개, 라벨 JSON {len(labels)}개")
    print("오디오 확장자:", dict(Counter(p.suffix.lower() for p in audios)))
    for a in audios[:2]:
        info = ffprobe(a)
        st = (info.get("streams") or [{}])[0]
        print(f"[오디오] {a.name}: {info.get('format', {}).get('format_name')}, {st.get('codec_name')}, "
              f"{st.get('sample_rate')} Hz, {st.get('channels')}ch, {float(info.get('format', {}).get('duration', 0)) / 60:.1f}분")
    for l in labels[:1]:
        print(f"\n[라벨 구조] {l.name} (문자열 값은 메타데이터 키만 표시, 나머지는 길이만)")
        print("\n".join(schema(read_json(l))))
    stats = Counter()
    durs, envs, domains = [], Counter(), Counter()
    samples = {}  # 비어 있지 않은 term / hangeulToNumber / hangeulToEnglish 항목 하나씩 (구조만 출력)
    for l in labels[:n_files]:
        data = read_json(l)
        lists = utterance_lists(data)
        stats["files"] += 1
        if not lists:
            stats["files_without_utterances"] += 1
            continue
        domains[find_meta(data, DOMAIN_KEYS) or "?"] += 1
        file_env = find_meta(data, ENV_KEYS)
        for u in lists[0][1]:
            stats["utterances"] += 1
            s, e = to_seconds(pick(u, START_KEYS)), to_seconds(pick(u, END_KEYS))
            durs.append(e - s)
            text = " ".join(str(pick(u, k) or "") for k in (REF_KEYS, FORM_KEYS))
            stats["deidentified"] += bool(DEIDENT_RE.search(text))
            stats["with_term"] += bool(strings_in(pick(u, TERM_KEYS)))
            stats["with_number_map"] += bool(pick(u, NUMBER_KEYS))
            terms = strings_in(pick(u, TERM_KEYS))
            stats["term_strings"] += len(terms)
            stats["term_chars"] += sum(len(t) for t in terms)
            stats["number_pairs"] += len(number_pairs(pick(u, NUMBER_KEYS)))
            stats["with_english_map"] += bool(pick(u, ENGLISH_KEYS))
            stats["english_pairs"] += len(english_pairs(pick(u, ENGLISH_KEYS)))
            ref = pick(u, REF_KEYS)
            if isinstance(ref, str):
                stats["ref_has_digit"] += bool(DIGIT_RE.search(ref))
                stats["ref_has_latin"] += bool(LATIN_RE.search(ref))
            form = pick(u, FORM_KEYS)
            if isinstance(form, str):
                stats["form_has_dual"] += bool(DUAL_RE.search(form))
            for name, keys in (("term", TERM_KEYS), ("hangeulToNumber", NUMBER_KEYS), ("hangeulToEnglish", ENGLISH_KEYS)):
                v = pick(u, keys)
                if v and name not in samples:
                    samples[name] = v
            stats["has_original_form"] += pick(u, REF_KEYS) is not None
            envs[str(pick(u, ENV_KEYS) or file_env or "?")] += 1
    if durs:
        durs.sort()
        print(f"\n[발화 통계: 라벨 {stats['files']}개 기준]")
        print(f"발화 {stats['utterances']}개, 길이 중앙값 {durs[len(durs) // 2]:.2f}초, 1초 미만 {sum(d < 1 for d in durs)}개, "
              f"총 {sum(durs) / 3600:.2f}시간")
        print(f"original_form 있음 {stats['has_original_form']}, 비식별 토큰 {stats['deidentified']}, "
              f"전문용어 표시 {stats['with_term']}, 숫자 사전 {stats['with_number_map']}")
        print(f"전문용어 문자열 추출 {stats['term_strings']}개 (평균 {stats['term_chars'] / max(stats['term_strings'], 1):.1f}자), "
              f"숫자 대응 추출 {stats['number_pairs']}쌍, 영문 사전 있는 발화 {stats['with_english_map']} / 추출 {stats['english_pairs']}쌍")
        print(f"정답(original_form)에 숫자 있음 {stats['ref_has_digit']}, 영문 있음 {stats['ref_has_latin']}, "
              f"form에 이중전사 (..)/(..) 있음 {stats['form_has_dual']}")
        for name, v in samples.items():
            print(f"[{name} 항목 구조 예시 — 값은 길이만]")
            print("\n".join(schema(v, 1)))
        print("도메인(파일 수):", dict(domains.most_common(10)))
        print("environment:", dict(envs.most_common(10)))
    else:
        print("\n발화 배열(start/end)을 찾지 못함 → 위 구조를 보고 START_KEYS/END_KEYS를 고친다")


# ---------- 수집 ----------
def collect(root):
    """방송 파일마다 발화 목록(시간순)과 메타데이터. 비식별·짧은 발화도 표시만 하고 남겨 둔다 (넓게 자르기에서 필요)."""
    by_stem = {p.stem: p for p in audio_files(root)}
    files, skipped = [], Counter()
    for label in sorted(root.rglob("*.json")):
        audio = by_stem.get(label.stem) or next((a for s, a in by_stem.items() if s in label.stem or label.stem in s), None)
        if audio is None:
            skipped["label_without_audio"] += 1
            continue
        data = read_json(label)
        lists = utterance_lists(data)
        if not lists:
            skipped["label_without_utterances"] += 1
            continue
        utts, utt_envs = [], Counter()
        for u in lists[0][1]:
            if pick(u, ENV_KEYS):
                utt_envs[str(pick(u, ENV_KEYS))] += 1
            start, end = to_seconds(pick(u, START_KEYS)), to_seconds(pick(u, END_KEYS))
            if start is None or end is None or end <= start:
                skipped["bad_timestamp"] += 1
                continue
            original, form = pick(u, REF_KEYS), pick(u, FORM_KEYS)
            ref = original if isinstance(original, str) else (DUAL_RE.sub(lambda m: m.group(DUAL_PICK), form) if isinstance(form, str) else "")
            utts.append({"start": start, "end": end, "ref": ref,
                         "deid": bool(DEIDENT_RE.search(f"{original or ''} {form or ''}")),
                         "empty": not normalize(ref),
                         "terms": sorted(set(t.strip() for t in strings_in(pick(u, TERM_KEYS)) if t.strip())),
                         "number_map": number_pairs(pick(u, NUMBER_KEYS)) + english_pairs(pick(u, ENGLISH_KEYS))})
        utts.sort(key=lambda x: x["start"])
        files.append({"audio": audio, "domain": find_meta(data, DOMAIN_KEYS) or label.parent.name,
                      "program": find_meta(data, PROGRAM_KEYS) or audio.stem,
                      # 잡음 조건: 파일 단위 값, 없으면 발화 단위 값 중 가장 많은 것
                      "environment": str(find_meta(data, ENV_KEYS) or (utt_envs.most_common(1)[0][0] if utt_envs else "")),
                      "utts": utts})
    return files, skipped


def windows(files, window_seconds, max_gap, min_seconds):
    """방송마다 연속 발화를 window_seconds 길이까지 묶은 '구간'을 만든다.

    - 비식별 발화가 나오면 거기서 끊는다 (음성엔 실제 이름이 있어 정답과 어긋나므로 넓게 자르기에 포함 불가)
    - 발화 사이 공백이 max_gap초보다 길면 끊는다 (전사 안 된 긴 구간 — 음악·광고 등 — 이 섞이지 않게)
    - 넓게: 첫 발화 시작 ~ 마지막 발화 끝을 통째로. 정답 = 구간 안 모든 발화
    - 발화만: 구간 안에서 min_seconds 이상인 발화만 잘라 이어 붙임. 정답 = 그 발화들
    """
    out, stats = [], Counter()
    for f in files:
        cur = []

        def flush():
            if cur:
                speech = [u for u in cur if not u["empty"] and u["end"] - u["start"] >= min_seconds]
                span = cur[-1]["end"] - cur[0]["start"]
                if speech and span >= window_seconds * 0.5:
                    out.append({**{k: f[k] for k in ("audio", "domain", "program", "environment")},
                                "all": list(cur), "speech": speech})
                else:
                    stats["windows_too_short"] += 1
            cur.clear()

        for u in f["utts"]:
            if u["deid"]:
                stats["deidentified_utterances"] += 1
                flush()
                continue
            if cur and (u["start"] - max(x["end"] for x in cur) > max_gap):
                stats["breaks_by_gap"] += 1
                flush()
            if cur and u["end"] - cur[0]["start"] > window_seconds:
                flush()
            cur.append(u)
        flush()
    return out, stats


def sample(groups, seed, target_minutes, max_clips, term_ratio):
    """도메인×잡음 조건 층을 돌아가며 뽑고, 전문용어 포함 구간 비율을 term_ratio 이상으로 유지. 분량은 넓게 기준."""
    rng = random.Random(seed)
    strata = defaultdict(lambda: {"term": [], "plain": []})
    has_term = lambda g: any(u["terms"] for u in g["all"])
    for g in groups:
        strata[(g["domain"], g["environment"])]["term" if has_term(g) else "plain"].append(g)
    for pools in strata.values():
        rng.shuffle(pools["term"])
        rng.shuffle(pools["plain"])
    keys = sorted(strata)
    rng.shuffle(keys)
    chosen, total, n_term = [], 0.0, 0
    while keys and total < target_minutes * 60 and len(chosen) < max_clips:
        for k in list(keys):
            pools = strata[k]
            want = "term" if n_term < term_ratio * (len(chosen) + 1) else "plain"
            pool = pools[want] or pools["plain" if want == "term" else "term"]
            if not pool:
                keys.remove(k)
                continue
            g = pool.pop()
            chosen.append(g)
            n_term += has_term(g)
            total += g["all"][-1]["end"] - g["all"][0]["start"]
            if total >= target_minutes * 60 or len(chosen) >= max_clips:
                break
    return chosen


def merged_intervals(utts):
    """겹치는 발화(동시 발화)는 합쳐서 같은 소리가 두 번 들어가지 않게 한다."""
    spans = []
    for u in sorted(utts, key=lambda x: x["start"]):
        if spans and u["start"] <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], u["end"])
        else:
            spans.append([u["start"], u["end"]])
    return spans


def cut(audio, spans, out_path):
    """spans [(시작, 끝)]만 잘라 이어 붙여 16 kHz mono 16-bit WAV로 저장."""
    inputs, filters = [], []
    for i, (a, b) in enumerate(spans):
        inputs += ["-ss", f"{a:.3f}", "-to", f"{b:.3f}", "-i", str(audio)]
        filters.append(f"[{i}:a]aresample=16000,aformat=channel_layouts=mono[a{i}]")
    concat = "".join(f"[a{i}]" for i in range(len(spans))) + f"concat=n={len(spans)}:v=0:a=1[out]"
    subprocess.run(["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex", ";".join(filters + [concat]),
                    "-map", "[out]", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(out_path)], check=True)


def main():
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--inspect", action="store_true")
    p.add_argument("--inspect-files", type=int, default=50, help="--inspect 통계에 쓸 라벨 파일 수")
    p.add_argument("--out", type=Path, default=HERE.parent / "data")
    p.add_argument("--window-seconds", type=float, default=60, help="구간 길이 (넓게 기준, 초)")
    p.add_argument("--max-gap", type=float, default=10, help="발화 사이 공백이 이보다 길면 구간을 끊음 (초)")
    p.add_argument("--min-seconds", type=float, default=1.0, help="발화만 버전에서 뺄 짧은 발화 기준 (초)")
    p.add_argument("--target-minutes", type=float, default=40, help="넓게 버전 총 분량 (분)")
    p.add_argument("--max-clips", type=int, default=300)
    p.add_argument("--term-ratio", type=float, default=0.3)
    p.add_argument("--seed", type=int, default=20261016)
    args = p.parse_args()
    if args.inspect:
        return inspect(args.root, args.inspect_files)

    files, skipped = collect(args.root)
    groups, wstats = windows(files, args.window_seconds, args.max_gap, args.min_seconds)
    if not groups:
        sys.exit("사용할 구간이 없습니다. --inspect로 라벨 구조를 확인하세요.")
    chosen = sample(groups, args.seed, args.target_minutes, args.max_clips, args.term_ratio)

    header = ["id", "condition", "path", "duration_sec", "domain", "program", "environment", "terms",
              "n_utterances", "ref_raw", "ref_norm", "number_map"]
    totals = Counter()
    writers = {}
    for cond in ("wide", "utterance"):
        (args.out / "clips" / cond).mkdir(parents=True, exist_ok=True)
        fh = open(args.out / f"samples_{cond}.csv", "w", encoding="utf-8", newline="")
        writers[cond] = (fh, csv.writer(fh))
        writers[cond][1].writerow(header)
    for i, g in enumerate(chosen):
        cid = f"c{i:04d}"
        for cond, utts, spans in (("wide", [u for u in g["all"] if not u["empty"]], [(g["all"][0]["start"], g["all"][-1]["end"])]),
                                  ("utterance", g["speech"], merged_intervals(g["speech"]))):
            path = args.out / "clips" / cond / f"{cid}.wav"
            cut(g["audio"], spans, path)
            dur = sum(b - a for a, b in spans)
            totals[cond] += dur
            ref = " ".join(u["ref"].strip() for u in utts)
            nmap = [pair for u in utts for pair in u["number_map"]]
            terms = sorted({t for u in utts for t in u["terms"]})
            writers[cond][1].writerow([cid, cond, path.relative_to(args.out).as_posix(), f"{dur:.3f}", g["domain"],
                                       g["program"], g["environment"], "|".join(terms), len(utts),
                                       ref, normalize(ref, number_map=nmap), json.dumps(nmap, ensure_ascii=False)])
    for fh, _ in writers.values():
        fh.close()

    stats = {
        "dataset": "AI Hub 방송콘텐츠 대화체 음성인식 데이터 (dataSetSn=71314)",
        "seed": args.seed, "window_seconds": args.window_seconds, "max_gap": args.max_gap, "min_seconds": args.min_seconds,
        "files": len(files), "skipped": dict(skipped), "window_stats": dict(wstats), "windows_available": len(groups),
        "clips_per_condition": len(chosen),
        "minutes": {"wide": round(totals["wide"] / 60, 2), "utterance": round(totals["utterance"] / 60, 2)},
        "clips_with_terms": sum(any(u["terms"] for u in g["all"]) for g in chosen),
        "domain": dict(Counter(g["domain"] for g in chosen)),
        "environment": dict(Counter(g["environment"] for g in chosen)),
        "programs": len({g["program"] for g in chosen}),
    }
    (args.out / "prep_stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(stats, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
