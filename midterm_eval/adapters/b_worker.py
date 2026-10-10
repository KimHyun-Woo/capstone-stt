"""앱 연동용 STT 실행체 (subprocess 통신 v1.0, operation: transcribe / merge).

앱(app/)의 SubprocessTranscriptionService·SubprocessTranscriptMergeService가 이 파일을 실행한다.
speech2text/main.py(팀 STT 코드)를 그대로 불러 쓰고, 출력만 앱 계약 형식으로 바꾼다 (adapters/contract.py).

    python b_worker.py < request.json > response.json

- stdin: UTF-8 JSON 요청 1개 / stdout: JSON 응답 1개 / 로그는 전부 stderr
- 전사 중 stderr에 `@@progress {"stage": "transcribe", "done": n, "total": m}` 줄을 남긴다 (앱 진행률·남은 시간)
- 정상·구조화된 오류 모두 종료 코드 0. 오류에는 Boolean retryable
- 환경 변수(선택): CAPSTONE_STT_MODEL (Whisper 모델 이름·경로), CAPSTONE_NLL_THRESHOLD (저신뢰 절대 임계값),
  STT_DTYPE (auto|float32|float16, 기본 auto), STT_THREADS (CPU 스레드, 기본 4)
"""
from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "speech2text"))
import contract  # noqa: E402

SCHEMA_VERSION = "1.0"
OPERATIONS = ("transcribe", "merge")


class RequestError(Exception):
    pass


def envelope(request):
    return {"schema_version": request.get("schema_version", SCHEMA_VERSION), "request_id": request.get("request_id"),
            "transcript_id": request.get("transcript_id"), "operation": request.get("operation")}


def error(request, code, message, retryable):
    return {**envelope(request), "status": "error", "error": {"code": code, "message": message, "retryable": retryable}}


def validate(request):
    if not isinstance(request, dict):
        raise RequestError("요청이 JSON 객체가 아닙니다.")
    if request.get("schema_version") != SCHEMA_VERSION:
        raise RequestError(f"지원하지 않는 schema_version: {request.get('schema_version')!r}")
    if request.get("operation") not in OPERATIONS:
        raise RequestError(f"지원하지 않는 operation: {request.get('operation')!r}")
    for key in ("request_id", "transcript_id"):
        if not request.get(key):
            raise RequestError(f"{key}가 비어 있습니다.")
    if not isinstance(request.get("payload"), dict):
        raise RequestError("payload가 객체가 아닙니다.")


def report_progress(done, total):
    """앱 진행률 표시용 한 줄 (stderr). 앱은 '@@progress '로 시작하는 줄만 진행률로 읽는다."""
    print("@@progress " + json.dumps({"stage": "transcribe", "done": done, "total": total}), file=sys.stderr, flush=True)


def real_transcribe(audio_path, language):
    """팀 STT를 stt_runner로 실행 (GPU VRAM이 작으면 float16 자동 선택 — STT_DTYPE으로 고정 가능)."""
    from stt_runner import Stt
    with redirect_stdout(sys.stderr):  # 모델 로딩 메시지가 stdout에 섞이지 않게
        return Stt(language=language).transcribe(audio_path, progress=report_progress)


def handle(request, transcribe_fn=real_transcribe):
    try:
        validate(request)
    except RequestError as e:
        return error(request if isinstance(request, dict) else {}, "INVALID_REQUEST", str(e), False)
    payload, tid, rid = request["payload"], request["transcript_id"], request["request_id"]

    if request["operation"] == "merge":
        try:
            segments, candidates, selections = payload["segments"], payload.get("candidates", []), payload.get("selections", [])
            return contract.merge(segments, candidates, selections, tid, rid, sep="\n")
        except (KeyError, TypeError, ValueError) as e:
            return error(request, "INVALID_REQUEST", f"병합 요청이 올바르지 않습니다: {e}", False)

    audio_path = payload.get("audio_path")
    if not isinstance(audio_path, str) or not audio_path:
        return error(request, "INVALID_REQUEST", "payload.audio_path가 없습니다.", False)
    try:
        doc = transcribe_fn(audio_path, payload.get("language", "ko"))
    except ValueError as e:  # WAV 읽기 실패, 지원하지 않는 언어 등 (speech2text가 ValueError로 알림)
        return error(request, "AUDIO_UNREADABLE", f"음성 파일을 처리할 수 없습니다: {e}", False)
    except OSError as e:  # 모델 파일·다운로드 실패
        return error(request, "MODEL_UNAVAILABLE", f"STT 모델을 불러올 수 없습니다: {e}", True)
    except Exception as e:  # noqa: BLE001 — 앱에는 구조화된 오류로 돌려준다
        return error(request, "TRANSCRIBE_FAILED", f"전사 중 오류가 발생했습니다: {e}", True)
    threshold = os.environ.get("CAPSTONE_NLL_THRESHOLD")
    return contract.to_transcribe_response(doc, tid, rid, nll_threshold=float(threshold) if threshold else None)


def main():
    sys.stdin.reconfigure(encoding="utf-8-sig")
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    try:
        request = json.load(sys.stdin)
    except json.JSONDecodeError as e:
        response = error({}, "INVALID_REQUEST", f"JSON을 읽을 수 없습니다: {e}", False)
    else:
        response = handle(request)
    json.dump(response, sys.stdout, ensure_ascii=False, allow_nan=False)
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
