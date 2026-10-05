"""앱 연동 진입점 (subprocess 통신 v1.0, operation: correct).

    python main.py [--glossary 용어.txt] < request.json > response.json
    python main.py --warmup

stdin으로 JSON 요청 1개를 받아 stdout으로 JSON 응답 1개만 출력한다. 로그는 전부 stderr.
정상 결과와 구조화된 오류는 종료 코드 0. 계약: docs/integration/team-integration-handoff.md, docs/integration/integration-examples/
"""
import argparse
import json
import logging
import sys

import openai

import correction

SCHEMA_VERSION = "1.0"
OPERATION = "correct"

log = logging.getLogger("correct")


class RequestError(Exception):
    """요청 형식이 계약과 다를 때."""


def load_terms(path: str | None) -> list[str]:
    """한 줄에 용어 하나. 빈 줄과 #으로 시작하는 줄은 무시."""
    if not path:
        return []
    with open(path, encoding="utf-8-sig") as f:
        return [line.strip() for line in f if line.strip() and not line.lstrip().startswith("#")]


def envelope(request: dict) -> dict:
    """요청의 식별자를 그대로 돌려주는 응답 틀."""
    return {
        "schema_version": request.get("schema_version", SCHEMA_VERSION),
        "request_id": request.get("request_id"),
        "transcript_id": request.get("transcript_id"),
        "operation": request.get("operation", OPERATION),
    }


def error_response(request: dict, code: str, message: str) -> dict:
    return {**envelope(request), "status": "error", "error": {"code": code, "message": message}}


def validate(request: dict) -> list[dict]:
    if not isinstance(request, dict):
        raise RequestError("요청이 JSON 객체가 아닙니다.")
    if request.get("schema_version") != SCHEMA_VERSION:
        raise RequestError(f"지원하지 않는 schema_version: {request.get('schema_version')!r}")
    if request.get("operation") != OPERATION:
        raise RequestError(f"지원하지 않는 operation: {request.get('operation')!r}")
    for key in ("request_id", "transcript_id"):
        if not request.get(key):
            raise RequestError(f"{key}가 비어 있습니다.")
    segments = (request.get("payload") or {}).get("segments")
    if not isinstance(segments, list):
        raise RequestError("payload.segments가 배열이 아닙니다.")
    seen = set()
    for seg in segments:
        sid = seg.get("segment_id") if isinstance(seg, dict) else None
        if not sid:
            raise RequestError("segment_id가 없는 구간이 있습니다.")
        if sid in seen:
            raise RequestError(f"segment_id 중복: {sid}")
        if not isinstance(seg.get("original_text"), str):
            raise RequestError(f"{sid}: original_text가 문자열이 아닙니다.")
        seen.add(sid)
    return segments


def correct_segment(transcript_id: str, seg: dict, terms: list[str], correct_fn) -> dict:
    sid = seg["segment_id"]
    original = seg["original_text"]
    try:
        fixed = correct_fn(original, seg.get("context_before"), seg.get("context_after"), terms)
    except openai.APIConnectionError:
        raise  # 올라마 자체가 안 됨 → 구간 실패가 아니라 전체 오류
    except Exception as e:
        log.exception("%s 교정 실패", sid)
        return {"segment_id": sid, "status": "failed", "candidates": [],
                "error": {"code": "INFERENCE_FAILED", "message": f"해당 구간의 교정 추론에 실패했습니다: {e}"}}

    fixed = (fixed or "").strip()
    if not fixed:
        return {"segment_id": sid, "status": "failed", "candidates": [],
                "error": {"code": "EMPTY_OUTPUT", "message": "모델이 빈 결과를 반환했습니다."}}
    if fixed == original.strip():
        return {"segment_id": sid, "status": "unchanged", "candidates": []}
    return {"segment_id": sid, "status": "corrected", "candidates": [{
        "candidate_id": f"{transcript_id}/{sid}/c-1",
        "segment_id": sid,
        "text": fixed,
        "source": "local_llm",
        "model_version": correction.MODEL_VERSION,
    }]}


def handle(request: dict, terms: list[str], correct_fn=None) -> dict:
    correct_fn = correct_fn or correction.correct
    try:
        segments = validate(request)
    except RequestError as e:
        return error_response(request if isinstance(request, dict) else {}, "INVALID_REQUEST", str(e))

    log.info("요청 %s: 구간 %d개, 용어 %d개", request["request_id"], len(segments), len(terms))
    try:
        outcomes = [correct_segment(request["transcript_id"], s, terms, correct_fn) for s in segments]
    except openai.APIConnectionError:
        log.exception("올라마 연결 실패")
        return error_response(request, "MODEL_UNAVAILABLE",
                              "교정 모델(올라마)에 연결할 수 없습니다. 올라마가 실행 중인지 확인하세요.")

    return {
        **envelope(request),
        "status": "success",
        "producer": {"model_version": correction.MODEL_VERSION, "config_version": correction.PROMPT_VERSION},
        "payload": {"outcomes": outcomes},
    }


def main() -> int:
    sys.stdin.reconfigure(encoding="utf-8-sig")  # 호출하는 쪽(예: .NET)이 앞에 BOM을 붙여 보낼 수 있다
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    parser = argparse.ArgumentParser(description="STT 검토 구간 교정 (subprocess v1.0)")
    parser.add_argument("--glossary", help="용어 목록 파일 (UTF-8, 한 줄에 하나)")
    parser.add_argument("--warmup", action="store_true", help="모델만 메모리에 올리고 종료 (stdout 출력 없음)")
    args = parser.parse_args()

    if args.warmup:
        try:
            correction.warmup()
        except Exception:
            log.exception("워밍업 실패")
            return 1
        log.info("워밍업 완료")
        return 0

    try:
        request = json.load(sys.stdin)
    except json.JSONDecodeError as e:
        response = error_response({}, "INVALID_REQUEST", f"JSON을 읽을 수 없습니다: {e}")
    else:
        try:
            terms = load_terms(args.glossary)
        except OSError as e:
            response = error_response(request if isinstance(request, dict) else {},
                                      "GLOSSARY_UNAVAILABLE", f"용어 목록 파일을 읽을 수 없습니다: {e}")
        else:
            response = handle(request, terms)

    json.dump(response, sys.stdout, ensure_ascii=False)
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
