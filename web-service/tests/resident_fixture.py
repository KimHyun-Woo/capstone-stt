"""Synthetic pipe engine. No model, credentials, network or real speech."""

import copy
import json
import os
import sys
import time
from pathlib import Path

mode, audit = sys.argv[1], Path(sys.argv[2])


def result():
    value = {
        "segments": [
            {
                "segment_id": 2,
                "tokens": [{"token_id": 1, "nll": 0.2}, {"token_id": 2, "nll": 0.6}],
                "words": [
                    {
                        "start_sec": 0.10001,
                        "end_sec": 0.3,
                        "text": "합성 문장",
                        "token_indices": [0],
                        "nll": 0.2,
                    },
                    {
                        "start_sec": 0.3,
                        "end_sec": 0.9,
                        "text": "확인",
                        "token_indices": [0, 1],
                        "nll": 0.4,
                    },
                ],
            }
        ]
    }
    if mode == "clova_many":
        segment = value["segments"][0]
        for index in range(1, 4):
            other = copy.deepcopy(segment)
            other["segment_id"] += index
            for word in other["words"]:
                word["start_sec"] += 2 * index
                word["end_sec"] += 2 * index
            value["segments"].append(other)
    return value


def send(value):
    raw = (json.dumps(value, ensure_ascii=False) + "\n").encode("utf-8")
    if mode == "split":
        for byte in raw:
            sys.stdout.buffer.write(bytes([byte]))
            sys.stdout.buffer.flush()
            time.sleep(0.0005)
    else:
        sys.stdout.buffer.write(raw)
        sys.stdout.buffer.flush()


if mode == "startup_noise":
    print("worker ready", flush=True)

for line in sys.stdin.buffer:
    request = json.loads(line)
    assert set(request) == {"audio_path", "output_path"}
    assert line.endswith(b"\n") and not line.startswith(b"\xef\xbb\xbf")
    assert all(Path(path).is_absolute() for path in request.values())
    previous = audit.read_text(encoding="utf-8").splitlines() if audit.exists() else []
    with audit.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"pid": os.getpid(), "request": request}) + "\n")
    output = Path(request["output_path"])
    if mode == "stderr_flood":
        sys.stderr.buffer.write(b"FAKE_PRIVATE_PATH " * 200000)
        sys.stderr.buffer.flush()
    if mode == "timeout":
        time.sleep(60)
    if mode == "failure_once" and not previous:
        send({"ok": False, "code": "STT_OOM", "message": "FAKE_PRIVATE_PATH"})
        continue
    if mode == "fatal_once" and not previous:
        send({"ok": False, "code": "WORKER_FATAL", "message": "FAKE_PRIVATE_PATH"})
        sys.exit(1)
    if mode == "failure_with_file":
        output.write_text(json.dumps(result()), encoding="utf-8")
        send({"ok": False, "code": "PRIVATE_CUSTOM_ERROR", "message": "FAKE_PRIVATE_PATH"})
        continue
    value = {"segments": []} if mode == "empty" else result()
    if mode == "invalid_result":
        value["segments"][0]["words"][0]["nll"] = 8
    with output.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False)
    if mode == "lost_ack":
        sys.exit(1)
    if mode == "duplicate_ack":
        sys.stdout.buffer.write(b'{"ok":true}\n{"ok":true}\n')
        sys.stdout.buffer.flush()
        continue
    if mode == "bad_ack":
        sys.stdout.buffer.write(b'{"ok":true,"ok":true}\n')
        sys.stdout.buffer.flush()
        continue
    if mode == "response_limit":
        sys.stdout.buffer.write(b"x" * 70000)
        sys.stdout.buffer.flush()
        continue
    if mode == "split":
        send({"ok": False, "code": "STT_FAILED", "message": "합성 한글 진단"})
        continue
    send({"ok": True})
    if mode == "exit_after_success":
        sys.exit(1)

# EOF is the normal shutdown signal; provide evidence it was observed.
with audit.with_suffix(".closed").open("w", encoding="utf-8") as stream:
    stream.write(str(os.getpid()))
