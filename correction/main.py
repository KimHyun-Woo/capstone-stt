"""앱 연동 진입점 (subprocess 통신 v1.0, operation: correct).

    python main.py [--glossary 용어.txt] [--prompt-file 지시문.txt] < request.json > response.json
    python main.py --warmup

지시문(자연어 프롬프트)은 prompts/default.txt. --prompt-file이 있으면 그 파일(앱에서 사용자가 편집한 사본)을 쓴다.

stdin으로 JSON 요청 1개를 받아 stdout으로 JSON 응답 1개만 출력한다. 로그는 전부 stderr.
구간 하나를 끝낼 때마다 stderr에 `@@progress {"stage": "correct", "done": n, "total": m}` 줄을 남긴다 (앱 진행률).
요청 payload는 앱 계약의 targets[{segment, context_before[], context_after[]}] + terms[]다.
이전 형식(payload.segments + 문자열 context_before/after)도 당분간 받는다.
정상 결과와 구조화된 오류는 종료 코드 0. 계약: docs/integration/team-integration-handoff.md, docs/integration/integration-examples/
"""
import argparse
import functools
import hashlib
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


# 같은 요청을 다시 보내 볼 만한 오류인지 (앱 계약: error.retryable Boolean 필수)
RETRYABLE = {"INVALID_REQUEST": False, "MODEL_UNAVAILABLE": True, "GLOSSARY_UNAVAILABLE": False,
             "INFERENCE_FAILED": True, "EMPTY_OUTPUT": True}


def error_body(code: str, message: str) -> dict:
    return {"code": code, "message": message, "retryable": RETRYABLE[code]}


def error_response(request: dict, code: str, message: str) -> dict:
    return {**envelope(request), "status": "error", "error": error_body(code, message)}


def context_text(value) -> str | None:
    """문맥: 앱 형식은 [{segment_id, text}] 배열, 이전 형식은 문자열. 비어 있으면 None."""
    if isinstance(value, list):
        value = " ".join(c.get("text", "") for c in value if isinstance(c, dict) and c.get("text"))
    return value or None


def validate(request: dict) -> tuple[list[dict], list[str]]:
    """검증 후 (구간 목록, 요청 용어)를 돌려준다. 구간은 segment 필드 + 문자열 context_before/after."""
    if not isinstance(request, dict):
        raise RequestError("요청이 JSON 객체가 아닙니다.")
    if request.get("schema_version") != SCHEMA_VERSION:
        raise RequestError(f"지원하지 않는 schema_version: {request.get('schema_version')!r}")
    if request.get("operation") != OPERATION:
        raise RequestError(f"지원하지 않는 operation: {request.get('operation')!r}")
    for key in ("request_id", "transcript_id"):
        if not request.get(key):
            raise RequestError(f"{key}가 비어 있습니다.")
    payload = request.get("payload") or {}
    if "targets" in payload:
        targets = payload.get("targets")
        if not isinstance(targets, list):
            raise RequestError("payload.targets가 배열이 아닙니다.")
        segments = []
        for t in targets:
            if not isinstance(t, dict) or not isinstance(t.get("segment"), dict):
                raise RequestError("target에 segment가 없습니다.")
            segments.append({**t["segment"], "context_before": context_text(t.get("context_before")),
                             "context_after": context_text(t.get("context_after"))})
        terms = payload.get("terms", [])
        if not isinstance(terms, list) or not all(isinstance(x, str) for x in terms):
            raise RequestError("payload.terms가 문자열 배열이 아닙니다.")
    else:  # 이전 형식
        segments = payload.get("segments")
        if not isinstance(segments, list):
            raise RequestError("payload.targets가 배열이 아닙니다.")
        segments = [{**s, "context_before": context_text(s.get("context_before")),
                     "context_after": context_text(s.get("context_after"))} if isinstance(s, dict) else s for s in segments]
        terms = []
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
    return segments, [t.strip() for t in terms if t.strip()]


def report_progress(done: int, total: int) -> None:
    """앱 진행률 표시용 한 줄 (stderr). 앱은 '@@progress '로 시작하는 줄만 진행률로 읽는다."""
    print("@@progress " + json.dumps({"stage": "correct", "done": done, "total": total}), file=sys.stderr, flush=True)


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
                "error": error_body("INFERENCE_FAILED", f"해당 구간의 교정 추론에 실패했습니다: {e}")}

    fixed = (fixed or "").strip()
    if not fixed:
        return {"segment_id": sid, "status": "failed", "candidates": [],
                "error": error_body("EMPTY_OUTPUT", "모델이 빈 결과를 반환했습니다.")}
    if fixed == original.strip():
        return {"segment_id": sid, "status": "unchanged", "candidates": []}
    return {"segment_id": sid, "status": "corrected", "candidates": [{
        "candidate_id": f"{transcript_id}/{sid}/c-1",
        "segment_id": sid,
        "text": fixed,
        "source": "local_llm",
        "model_version": correction.MODEL_VERSION,
    }]}


def load_prompt(path: str | None) -> str | None:
    """--prompt-file: 앱에서 편집한 지시문. 파일이 없거나 비어 있으면 None → 기본 지시문(prompts/default.txt)."""
    if not path:
        return None
    try:
        with open(path, encoding="utf-8-sig") as f:
            text = f.read().strip()
    except FileNotFoundError:
        return None
    return text or None


def prompt_version(system_prompt: str | None) -> str:
    """응답 config_version. 편집한 지시문은 내용 해시로 구분해 어떤 지시문의 결과인지 추적한다."""
    if not system_prompt or system_prompt.strip() == correction.default_prompt():
        return correction.PROMPT_VERSION
    return "prompt-custom-" + hashlib.sha256(system_prompt.encode("utf-8")).hexdigest()[:8]


def handle(request: dict, terms: list[str], correct_fn=None, system_prompt: str | None = None) -> dict:
    """terms: --glossary 파일의 용어. 요청의 payload.terms와 합친다 (파일 용어 먼저, 중복 제거)."""
    if correct_fn is None:
        correct_fn = functools.partial(correction.correct, system_prompt=system_prompt)
    try:
        segments, request_terms = validate(request)
    except RequestError as e:
        return error_response(request if isinstance(request, dict) else {}, "INVALID_REQUEST", str(e))
    terms = list(dict.fromkeys([*terms, *request_terms]))

    log.info("요청 %s: 구간 %d개, 용어 %d개", request["request_id"], len(segments), len(terms))
    try:
        outcomes = []
        report_progress(0, len(segments))
        for s in segments:
            outcomes.append(correct_segment(request["transcript_id"], s, terms, correct_fn))
            report_progress(len(outcomes), len(segments))
    except openai.APIConnectionError:
        log.exception("올라마 연결 실패")
        return error_response(request, "MODEL_UNAVAILABLE",
                              "교정 모델(올라마)에 연결할 수 없습니다. 올라마가 실행 중인지 확인하세요.")

    return {
        **envelope(request),
        "status": "success",
        "producer": {"model_version": correction.MODEL_VERSION, "config_version": prompt_version(system_prompt)},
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
    parser.add_argument("--prompt-file", help="지시문 파일 (UTF-8). 없거나 비어 있으면 기본 지시문")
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
            try:
                system_prompt = load_prompt(args.prompt_file)
            except (OSError, UnicodeDecodeError) as e:
                response = error_response(request if isinstance(request, dict) else {},
                                          "PROMPT_UNAVAILABLE", f"지시문 파일을 읽을 수 없습니다: {e}")
            else:
                if system_prompt:
                    log.info("편집한 지시문 사용 (%s)", prompt_version(system_prompt))
                response = handle(request, terms, system_prompt=system_prompt)

    json.dump(response, sys.stdout, ensure_ascii=False)
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
