"""5단계 측정: 매니페스트의 클립마다 STT → 저신뢰 구간 → 로컬 LLM 교정 → 병합 → CER/WER·시간·리소스.

STT는 팀 코드(speech2text/main.py)의 함수를 그대로 import해서 모델을 한 번만 올린다
(CLI는 호출마다 모델을 다시 읽어서, 로딩 시간이 샘플 시간에 섞이기 때문). 교정은 correction.correct()를 호출한다.

    # 파일럿 10개
    python run_eval.py --condition wide --limit 10 --out ../results/raw_pilot_wide.jsonl
    # 전체 (중단 후 같은 명령으로 이어서 실행)
    python run_eval.py --condition wide        # → results/raw_wide.jsonl
    python run_eval.py --condition utterance   # → results/raw_utterance.jsonl

필요: 올라마 실행 + gemma4-e4b-q4, Whisper 모델. 환경 정보는 results/env.json에 저장.
"""
import argparse
import csv
import json
import os
import platform
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import jiwer
import psutil

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
for sub in ("midterm_eval/scripts", "midterm_eval/adapters", "speech2text", "correction"):
    sys.path.insert(0, str(ROOT / sub))
from normalize import normalize  # noqa: E402
import contract  # noqa: E402


def load_stt_module():
    """speech2text/main.py와 correction/main.py가 둘 다 'main'이라 이름을 바꿔 불러온다."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("stt_main", ROOT / "speech2text" / "main.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------- 리소스 측정 ----------
class Monitor(threading.Thread):
    """0.2초마다 RAM(이 프로세스 = STT, 올라마 프로세스들 = LLM)과 GPU 사용량을 기록. 단계별 피크를 남긴다."""

    def __init__(self, interval=0.2):
        super().__init__(daemon=True)
        self.interval, self.stage, self.peaks = interval, None, {}
        self.me = psutil.Process()
        self.has_smi = subprocess.run(["nvidia-smi", "-L"], capture_output=True).returncode == 0 if _which("nvidia-smi") else False
        self._stop = threading.Event()

    def ollama_rss(self):
        total = 0
        for p in psutil.process_iter(["name", "memory_info"]):
            if "ollama" in (p.info["name"] or "").lower() and p.info["memory_info"]:
                total += p.info["memory_info"].rss
        return total

    def gpu_used_mb(self):
        if not self.has_smi:
            return None
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True).stdout
        return sum(float(x) for x in out.split()) if out.strip() else None

    def sample(self, stage):
        peak = self.peaks.setdefault(stage, {"stt_rss_mb": 0, "llm_rss_mb": 0, "gpu_used_mb": None})
        peak["stt_rss_mb"] = max(peak["stt_rss_mb"], self.me.memory_info().rss / 2**20)
        peak["llm_rss_mb"] = max(peak["llm_rss_mb"], self.ollama_rss() / 2**20)
        g = self.gpu_used_mb()
        if g is not None:
            peak["gpu_used_mb"] = max(peak["gpu_used_mb"] or 0, g)

    def run(self):
        while not self._stop.is_set():
            stage = self.stage
            if stage:
                self.sample(stage)
            time.sleep(self.interval)

    def take(self, stage):
        self.sample(stage)  # 짧은 단계도 최소 1회는 기록
        return self.peaks.pop(stage, {})

    def stop(self):
        self._stop.set()


def _which(cmd):
    from shutil import which
    return which(cmd) is not None


# ---------- STT (팀 코드 재사용) ----------
class Stt:
    def __init__(self, model_name, language="ko"):
        import torch
        stt_main = load_stt_module()
        from transformers import WhisperForConditionalGeneration, WhisperProcessor
        self.m, self.torch, self.language = stt_main, torch, language
        torch.set_num_threads(int(os.environ.get("STT_THREADS", "4")))  # 팀 코드 transcribe()와 같은 기본값 4
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        t = time.perf_counter()
        self.processor = WhisperProcessor.from_pretrained(model_name)
        self.model = WhisperForConditionalGeneration.from_pretrained(
            model_name, dtype=torch.float32, attn_implementation="eager").to(self.device).eval()
        self.pieces = self.m.token_bytes(self.processor.tokenizer)
        self.load_seconds = time.perf_counter() - t
        self.model_name = model_name

    def transcribe(self, wav):
        """speech2text/main.py transcribe()와 같은 처리 (completer 없이 word_top_n=1)."""
        import numpy as np
        audio = self.m.read_wav(Path(wav))
        segments = []
        language = self.language
        for index, (start, end) in enumerate(self.m.vad_ranges(audio)):
            chunk = audio[start:end]
            text, words, mean = "", [], None
            if np.any(chunk):
                text, words, mean, language = self.m.decode_segment(
                    chunk, self.processor, self.model, language, self.device, self.pieces)
            segments.append({"id": index, "start": start / self.m.RATE, "end": end / self.m.RATE,
                             "text": text, "nll": mean, "words": words})
        return self.m.document({"model": self.model_name, "language": language, "sample_rate": self.m.RATE,
                                "duration_seconds": len(audio) / self.m.RATE,
                                "max_segment_seconds": self.m.MAX_SECONDS, "word_top_n": 1}, segments)


# ---------- 지표 ----------
def char_counts(ref, hyp):
    if not ref:
        return {"edits": len(hyp), "ref_len": 0}
    o = jiwer.process_characters(ref, hyp)
    return {"edits": o.substitutions + o.deletions + o.insertions, "ref_len": o.substitutions + o.deletions + o.hits,
            "sub": o.substitutions, "del": o.deletions, "ins": o.insertions}


def word_counts(ref, hyp):
    if not ref:
        return {"edits": len(hyp.split()), "ref_len": 0}
    o = jiwer.process_words(ref, hyp)
    return {"edits": o.substitutions + o.deletions + o.insertions, "ref_len": o.substitutions + o.deletions + o.hits}


def term_hits(terms, hyp_norm, number_map=None):
    """전문용어 정확도: 라벨 term의 용어가 출력에 그대로 있는지 (정규화·공백 무시 후 부분 문자열 비교)."""
    hyp = hyp_norm.replace(" ", "")
    return sum(1 for t in terms if (nt := normalize(t, keep_spaces=False, number_map=number_map)) and nt in hyp)


def metrics(ref_norm, hyp_raw, number_map=None):
    hyp = normalize(hyp_raw, number_map=number_map)
    c, w = char_counts(ref_norm, hyp), word_counts(ref_norm, hyp)
    ns = char_counts(ref_norm.replace(" ", ""), hyp.replace(" ", ""))
    rate = lambda d: d["edits"] / d["ref_len"] if d["ref_len"] else None
    return {"hyp_norm": hyp, "cer": rate(c), "wer": rate(w), "cer_nospace": rate(ns),
            "char_edits": c["edits"], "char_ref": c["ref_len"], "word_edits": w["edits"], "word_ref": w["ref_len"],
            "nospace_edits": ns["edits"], "nospace_ref": ns["ref_len"]}


# ---------- 환경 기록 ----------
def ollama_info(model):
    info = {}
    try:
        with urllib.request.urlopen("http://localhost:11434/api/version", timeout=5) as r:
            info["ollama_version"] = json.load(r).get("version")
        req = urllib.request.Request("http://localhost:11434/api/show", data=json.dumps({"model": model}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            d = json.load(r).get("details", {})
            info.update({k: d.get(k) for k in ("family", "parameter_size", "quantization_level", "format")})
    except Exception as e:
        info["error"] = str(e)
    return info


def environment(args, stt, correction):
    gpu = None
    if _which("nvidia-smi"):
        gpu = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
                             capture_output=True, text=True).stdout.strip() or None
    try:
        commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    except OSError:
        commit = None
    import torch
    import transformers
    return {
        "measured_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "os": platform.platform(), "cpu": platform.processor() or platform.machine(),
        "cpu_cores_logical": psutil.cpu_count(), "cpu_cores_physical": psutil.cpu_count(logical=False),
        "ram_gb": round(psutil.virtual_memory().total / 2**30, 1), "gpu": gpu,
        "python": platform.python_version(), "torch": torch.__version__, "transformers": transformers.__version__,
        "stt_model": stt.model_name, "stt_device": stt.device, "stt_dtype": "float32", "stt_beam": 3,
        "stt_threads": torch.get_num_threads(),
        "stt_model_load_seconds": stt.load_seconds,
        "llm_model": correction.MODEL_NAME, "llm_model_version": correction.MODEL_VERSION,
        "llm_prompt_version": correction.PROMPT_VERSION, "llm_runtime": ollama_info(correction.MODEL_NAME),
        "review_rule": "STT low_confidence: 파일(클립) 안 NLL 상위 ceil(N/2) 구간" if args.nll_threshold is None
                       else f"절대 임계값 NLL >= {args.nll_threshold}",
        "glossary": args.glossary, "commit": commit, "manifest": str(args.manifest),
    }


def main():
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--condition", choices=("wide", "utterance"), default="wide",
                   help="wide: 넓게 자른 구간 / utterance: 발화만 (prepare_dataset.py가 둘 다 만든다)")
    p.add_argument("--manifest", type=Path, help="기본: data/samples_<condition>.csv")
    p.add_argument("--out", type=Path, help="기본: results/raw_<condition>.jsonl")
    p.add_argument("--limit", type=int, help="앞에서 N개만 (파일럿)")
    p.add_argument("--stt-model", default="openai/whisper-large-v3-turbo")
    p.add_argument("--glossary")
    p.add_argument("--nll-threshold", type=float)
    args = p.parse_args()
    args.manifest = args.manifest or HERE.parent / "data" / f"samples_{args.condition}.csv"
    args.out = args.out or HERE.parent / "results" / f"raw_{args.condition}.jsonl"

    import correction
    terms = []
    if args.glossary:  # correction/main.py load_terms()와 같은 규칙
        terms = [l.strip() for l in open(args.glossary, encoding="utf-8-sig") if l.strip() and not l.lstrip().startswith("#")]

    with open(args.manifest, encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    if args.limit:
        rows = rows[:args.limit]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    done = set()
    if args.out.exists():
        done = {json.loads(l)["id"] for l in args.out.read_text(encoding="utf-8").splitlines() if l.strip()}
    todo = [r for r in rows if r["id"] not in done]
    print(f"전체 {len(rows)}개, 완료 {len(done)}개, 남은 {len(todo)}개", file=sys.stderr)
    if not todo:
        return

    mon = Monitor()
    mon.start()
    mon.stage = "stt_load"
    stt = Stt(args.stt_model)
    load_peak = mon.take("stt_load")
    mon.stage = "llm_load"
    t = time.perf_counter()
    correction.warmup()
    llm_load = time.perf_counter() - t
    llm_load_peak = mon.take("llm_load")
    mon.stage = None

    env = environment(args, stt, correction)
    env.update({"llm_warmup_seconds": llm_load, "stt_load_peak": load_peak, "llm_load_peak": llm_load_peak})
    (args.out.parent / "env.json").write_text(json.dumps(env, ensure_ascii=False, indent=2), encoding="utf-8")

    data_dir = args.manifest.parent
    # 워밍업 1회 (기록하지 않음)
    stt.transcribe(data_dir / todo[0]["path"])

    for n, row in enumerate(todo, 1):
        wav = data_dir / row["path"]
        torch = stt.torch
        if torch.cuda.is_available():
            torch.cuda.reset_peak_memory_stats()
        mon.stage = "stt"
        t0 = time.perf_counter()
        doc = stt.transcribe(wav)
        t_stt = time.perf_counter() - t0
        stt_peak = mon.take("stt")
        stt_vram = torch.cuda.max_memory_allocated() / 2**20 if torch.cuda.is_available() else None

        tr = contract.to_transcribe_response(doc, f"tr-{row['id']}", nll_threshold=args.nll_threshold)
        segs = tr["payload"]["segments"]
        texts = [s["original_text"] for s in segs]
        review_idx = [i for i, s in enumerate(segs) if s["review"]["required"]]

        mon.stage = "llm"
        t1 = time.perf_counter()
        changes, failures = [], []
        corrected = list(texts)
        for i in review_idx:
            before = texts[i - 1] if i > 0 else None
            after = texts[i + 1] if i + 1 < len(texts) else None
            try:
                fixed = (correction.correct(texts[i], before, after, terms) or "").strip()
            except Exception as e:  # 앱과 같게: 실패 구간은 원문 유지
                failures.append({"segment_id": segs[i]["segment_id"], "error": str(e)[:300]})
                continue
            if fixed and fixed != texts[i].strip():
                corrected[i] = fixed
                changes.append({"segment_id": segs[i]["segment_id"], "before": texts[i], "after": fixed})
        t_llm = time.perf_counter() - t1
        llm_peak = mon.take("llm")
        mon.stage = None

        stt_text = " ".join(t for t in texts if t)
        corr_text = " ".join(t for t in corrected if t)
        audio_sec = float(doc["metadata"]["duration_seconds"])
        review_durs = [(segs[i]["end_ms"] - segs[i]["start_ms"]) / 1000 for i in review_idx]
        nonempty = [s for s in segs if s["original_text"]]
        nmap = json.loads(row.get("number_map") or "[]")
        terms = [t for t in (row.get("terms") or "").split("|") if t]
        before_m, after_m = metrics(row["ref_norm"], stt_text, nmap), metrics(row["ref_norm"], corr_text, nmap)
        before_m["term_hits"], after_m["term_hits"] = term_hits(terms, before_m["hyp_norm"], nmap), term_hits(terms, after_m["hyp_norm"], nmap)
        verdict = ("improved" if after_m["char_edits"] < before_m["char_edits"] else
                   "worse" if after_m["char_edits"] > before_m["char_edits"] else "same")
        record = {
            "id": row["id"], "condition": row.get("condition") or args.condition, "path": row["path"], "domain": row.get("domain") or row.get("genre"), "program": row.get("program"),
            "environment": row.get("environment"), "terms": terms, "term_total": len(terms),
            "audio_sec": audio_sec, "stt_sec": t_stt, "llm_sec": t_llm, "total_sec": t_stt + t_llm,
            "rtf_stt": t_stt / audio_sec, "rtf_llm": t_llm / audio_sec, "rtf_total": (t_stt + t_llm) / audio_sec,
            "segments": len(segs), "segments_nonempty": len(nonempty), "review_segments": len(review_idx),
            "review_sec": sum(review_durs), "review_durations": review_durs,
            "review_ratio_time": sum(review_durs) / audio_sec,
            "review_ratio_segments": len(review_idx) / len(nonempty) if nonempty else 0.0,
            "review_rule": env["review_rule"],
            "llm_changed": len(changes), "llm_failed": len(failures), "changes": changes, "failures": failures,
            "before": before_m, "after": after_m, "verdict": verdict,
            "ref_raw": row["ref_raw"], "ref_norm": row["ref_norm"], "stt_text": stt_text, "corrected_text": corr_text,
            "peak": {"stt_rss_mb": stt_peak.get("stt_rss_mb"), "stt_vram_mb": stt_vram,
                     "llm_rss_mb": llm_peak.get("llm_rss_mb"), "llm_gpu_used_mb": llm_peak.get("gpu_used_mb"),
                     "stt_gpu_used_mb": stt_peak.get("gpu_used_mb")},
        }
        with open(args.out, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        print(f"[{n}/{len(todo)}] {row['id']} {audio_sec:.1f}s RTF {record['rtf_total']:.2f} "
              f"CER {before_m['cer']:.3f}→{after_m['cer']:.3f} ({verdict})", file=sys.stderr)
    mon.stop()


if __name__ == "__main__":
    main()
