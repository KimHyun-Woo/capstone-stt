"""Test-only v1 process. No model imports; synthetic transcript of normalized WAV."""

import json
import os
import subprocess
import sys
import time
import wave
from pathlib import Path


def main():
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    mode = sys.argv[1]
    request = json.load(sys.stdin)
    assert request["schema_version"] == "1.0" and request["operation"] == "transcribe"
    assert set(request["payload"]) == {"audio_path", "audio_id", "language"}
    assert os.environ["HF_HUB_OFFLINE"] == "1" and os.environ["TRANSFORMERS_OFFLINE"] == "1"
    with wave.open(request["payload"]["audio_path"], "rb") as wav:
        assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, 16000)
        duration = round(wav.getnframes() * 1000 / 16000)
    if mode in ("child_sleep", "parent_exit"):
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            stdin=subprocess.DEVNULL,
            stdout=sys.stdout,
            stderr=sys.stderr,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        Path(sys.argv[2]).write_text(str(child.pid), encoding="utf-8")
        if mode == "parent_exit":
            return
        time.sleep(60)
    if mode == "timeout":
        time.sleep(60)
    if mode == "output_limit":
        sys.stdout.write("x" * (2 * 1024**2))
        sys.stdout.flush()
        time.sleep(60)
    if mode == "stderr_flood":
        sys.stderr.write("FAKE_PRIVATE_STDERR" * 200000)
        sys.stderr.flush()
    count = 6 if mode == "many" else 1
    segments = [
        {
            "segment_id": f"s-{i}",
            "start_ms": duration * i // count,
            "end_ms": duration * (i + 1) // count,
            "original_text": f"로컬 대역 🤖 {i}번 원문",
            "confidence": {"kind": "whisper_mean_token_nll", "value": 1.8},
            "review": {"required": True, "reasons": ["low_confidence_rank"]},
        }
        for i in range(count)
    ]
    response = {
        k: request[k] for k in ("schema_version", "request_id", "transcript_id", "operation")
    }
    response.update(
        status="success",
        producer={"model_version": "synthetic-v1", "config_version": "fixture-only"},
        payload={"segments": segments},
    )
    if mode == "silence":
        response["payload"]["segments"] = []
    if mode == "wrong_id":
        response["request_id"] = "wrong"
    if mode == "duplicate":
        response["payload"]["segments"] *= 2
    if mode == "bool_ms":
        segments[0]["start_ms"] = False
    if mode == "outside_time":
        segments[0]["end_ms"] += 1
    if mode == "nan":
        segments[0]["confidence"]["value"] = float("nan")
    if mode == "missing_producer":
        del response["producer"]
    if mode == "blank_producer":
        response["producer"]["model_version"] = " "
    if mode in ("structured_error", "invalid_retryable"):
        response.pop("payload")
        response.pop("producer")
        response["status"] = "error"
        response["error"] = {
            "code": "MODEL_UNAVAILABLE",
            "message": "FAKE_PRIVATE_MODEL_PATH",
            "retryable": "yes" if mode == "invalid_retryable" else True,
        }
    if mode == "log_stdout":
        print("not a JSON log")
    print(json.dumps(response, ensure_ascii=False))
    if mode == "second_json":
        print("{}")
    if mode == "nonzero":
        sys.exit(9)


if __name__ == "__main__":
    main()
