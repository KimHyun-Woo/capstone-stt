"""Synthetic STTP process. No models, dataset, credentials, or network."""

import copy
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def document():
    return {
        "vad_regions": [{"start_sec": 0.05, "end_sec": 0.95}],
        "segments": [
            {
                "segment_id": 4,
                "tokens": [
                    {"token_id": 1, "nll": 0.2},
                    {"token_id": 2, "nll": 0.6},
                    {"token_id": 3, "nll": 0.4},
                    {"token_id": 4, "nll": 99.0},
                ],
                "words": [
                    {
                        "start_sec": 0.1,
                        "end_sec": 0.4,
                        "text": "오늘",
                        "token_indices": [0, 1],
                        "nll": 0.4,
                    },
                    {
                        "start_sec": 0.4,
                        "end_sec": 0.9,
                        "text": "회의를",
                        "token_indices": [1, 2],
                        "nll": 0.5,
                    },
                ],
            }
        ],
    }


def internal_gap_document():
    doc = document()
    first = doc["segments"][0]
    first["segment_id"] = 2
    first["words"][0].update(start_sec=0.10049, end_sec=4.0, text="회의를")
    first["words"][1].update(start_sec=4.0, end_sec=8.0, text="시작합니다.")
    second = copy.deepcopy(first)
    second["segment_id"] = 5
    for word, start, end, text in zip(
        second["words"], [25, 26], [26, 27], ["예산을", "확인합니다."]
    ):
        word.update(start_sec=start, end_sec=end, text=text)
    for original, start, end, text in zip(
        first["words"][:], [16, 18], [18, 23], ["첫째", "안건입니다."]
    ):
        first["words"].append(dict(original, start_sec=start, end_sec=end, text=text))
    doc["segments"].append(second)
    doc["vad_regions"] = [{"start_sec": a, "end_sec": b} for a, b in [(0.1, 8), (16, 23), (25, 27)]]
    return doc


def main():
    mode, marker = sys.argv[1], Path(sys.argv[2])
    count = 0
    for line in sys.stdin.buffer:
        count += 1
        request = json.loads(line)
        assert set(request) == {"audio_path", "output_path"}
        with marker.open("a", encoding="utf-8") as log:
            log.write(f"{os.getpid()} {count}\n")
        output = Path(request["output_path"])
        if mode == "progress":
            key = hashlib.sha256(request["output_path"].encode()).hexdigest()
            for phase, done, total in [("whisper", 16, 25), ("recheck", 2, 3)]:
                print(f"STTP_PROGRESS {key} {phase} {done} {total}", file=sys.stderr, flush=True)
                deadline = time.monotonic() + 10
                while not marker.with_suffix("." + phase).exists():
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Test did not observe job progress")
                    time.sleep(0.01)
        if mode == "stderr_flood":
            sys.stderr.write("FAKE_PRIVATE_STDERR" * 100000)
            sys.stderr.flush()
        if mode in {"error_first", "fatal_first"} and count == 1:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "code": "WORKER_FATAL" if mode == "fatal_first" else "AUDIO_DECODE_FAILED",
                        "message": "FAKE_PRIVATE_PATH",
                    }
                ),
                flush=True,
            )
            if mode == "fatal_first":
                return 1
            continue
        if mode == "child_sleep":
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            marker.with_suffix(".child").write_text(str(child.pid))
            time.sleep(60)
        if mode == "timeout":
            time.sleep(60)
        payload = document()
        if mode == "internal_gap":
            payload = internal_gap_document()
        if mode == "sub_ms_word":
            seg = payload["segments"][0]
            seg["words"] = [
                dict(seg["words"][0], start_sec=0.1001, end_sec=0.1004, text="짧은단어")
            ]
        if mode == "audio_review":
            first = payload["segments"][0]
            first["segment_id"] = 2
            second = copy.deepcopy(first)
            second["segment_id"] = 5
            for word in second["words"]:
                word["start_sec"] += 9
                word["end_sec"] += 9
            payload["segments"].append(second)
            payload["vad_regions"].append({"start_sec": 9.05, "end_sec": 9.95})
        if mode == "clova_many":
            first = payload["segments"][0]
            first["segment_id"] = 2
            first["words"][0]["text"] = "합성 문장"
            first["words"][1]["text"] = "확인"
            for index in range(1, 4):
                segment = copy.deepcopy(first)
                segment["segment_id"] += index
                shift = 2 * index
                for word in segment["words"]:
                    word["start_sec"] += shift
                    word["end_sec"] += shift
                payload["segments"].append(segment)
                payload["vad_regions"].append({"start_sec": shift + 0.05, "end_sec": shift + 0.95})
        if mode in {"two_six", "four_ten"}:
            count_segments, seconds = (2, 6) if mode == "two_six" else (4, 10)
            first = payload["segments"][0]
            payload = {"segments": [], "vad_regions": []}
            for index in range(count_segments):
                segment = copy.deepcopy(first)
                start = index * (seconds + 0.5)
                segment["segment_id"] = index + 1
                for word, a, b in zip(
                    segment["words"], [start, start + 1], [start + 1, start + seconds]
                ):
                    word.update(start_sec=a, end_sec=b)
                payload["segments"].append(segment)
                payload["vad_regions"].append({"start_sec": start, "end_sec": start + seconds})
        if mode in {"long_adjacent", "sample_ties"}:
            # Deliberately sub-ms shared boundary: outward web projection overlaps by 1 ms.
            limits = (
                [0.5015, 15.5015, 30.5015]
                if mode == "sample_ties"
                else [0.0004375, 15.3904375, 31.6364375]
            )
            first = payload["segments"][0]
            payload = {"segments": [], "vad_regions": []}
            for index, (start, end) in enumerate(zip(limits, limits[1:]), 1):
                segment = copy.deepcopy(first)
                segment["segment_id"] = index
                segment["words"][0].update(start_sec=start, end_sec=start + 1)
                segment["words"][1].update(start_sec=start + 1, end_sec=end)
                payload["segments"].append(segment)
                payload["vad_regions"].append({"start_sec": start, "end_sec": end})
        if mode in {"silence", "vad_only"}:
            payload["segments"] = []
            if mode == "silence":
                payload["vad_regions"] = []
        if mode == "bad_reference":
            payload["segments"][0]["words"][0]["token_indices"] = [900]
        if mode == "outside_time":
            payload["vad_regions"][0]["end_sec"] = 2.0
        if mode == "missing_vad":
            del payload["vad_regions"]
        output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        if mode == "lost_ack":
            return 1
        if mode == "output_limit":
            output.write_bytes(b"x" * 2048)
        if mode == "missing_output":
            output.unlink()
        if mode == "bad_ack":
            print('{"ok": 1}', flush=True)
        elif mode == "log_stdout":
            print("progress: started", flush=True)
        elif mode == "fragmented":
            for chunk in (b'{"o', b'k":', b"true}", b"\n"):
                sys.stdout.buffer.write(chunk)
                sys.stdout.buffer.flush()
                time.sleep(0.01)
        else:
            print('{"ok":true}', flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
