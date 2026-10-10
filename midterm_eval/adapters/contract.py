"""파트 간 인터페이스 어댑터 (중간발표 평가용). 팀원 코드는 고치지 않고 형식만 변환한다.

1. STT(speech2text/main.py) 단독 CLI 출력 → 팀 계약 transcribe 응답 (docs/integration 02 형식)
2. 앱의 correct 요청(targets/terms) 생성. (10/10부터 correction/main.py가 앱 형식을 직접 받으므로
   correct_request_v2_to_v1 변환은 이전 형식 호환 확인용으로만 남김)
3. merge: 계약 규칙(선택된 후보만 반영, 나머지는 원문)대로 병합. STT 파트에 merge 진입점이 아직 없어서 대역으로 둔다.

    python contract.py transcribe-response stt.json --transcript-id tr-1 > transcribe.json
    python contract.py correct-v1 app_correct_request.json > correction_request.json
"""
import argparse
import json
import math
import sys
import uuid

SCHEMA_VERSION = "1.0"
CONFIDENCE_KIND = "whisper_mean_token_nll"  # 높을수록 불확실. 0~1 확률 아님 (speech2text/README.md)


def _envelope(operation, transcript_id, request_id=None):
    return {"schema_version": SCHEMA_VERSION, "request_id": request_id or str(uuid.uuid4()),
            "transcript_id": transcript_id, "operation": operation}


def review_of(segment, nll_threshold=None):
    """검토 판단. 기본은 STT의 low_confidence 플래그를 그대로 쓴다.

    nll_threshold를 주면 절대 임계값(nll >= 임계값)으로 바꿔 판단한다 — 민감도 분석용.
    STT 기본 규칙은 파일 안 상대 순위(NLL 상위 ceil(N/2))라서, 구간이 1개인 짧은 클립은 항상 검토 대상이 된다.
    """
    nll = segment.get("nll")
    if not segment.get("text") or nll is None:
        return {"required": False, "reasons": []}
    if nll_threshold is None:
        flagged = bool(segment.get("low_confidence"))
        return {"required": flagged, "reasons": ["low_confidence_rank"] if flagged else []}
    flagged = nll >= nll_threshold
    return {"required": flagged, "reasons": ["nll_threshold"] if flagged else []}


def to_transcribe_response(stt_doc, transcript_id, request_id=None, nll_threshold=None,
                           model_version=None, config_version=None):
    meta = stt_doc.get("metadata", {})
    segments = []
    for seg in stt_doc["segments"]:
        start_ms, end_ms = round(seg["start"] * 1000), round(seg["end"] * 1000)
        if end_ms <= start_ms:  # 계약: end > start. 반올림으로 같아지는 극단적 경우만 보정
            end_ms = start_ms + 1
        nll = seg.get("nll")
        confidence = None
        if nll is not None and math.isfinite(nll):
            confidence = {"value": nll, "kind": CONFIDENCE_KIND}
        segments.append({
            "segment_id": f"s-{seg['id']}",
            "start_ms": start_ms,
            "end_ms": end_ms,
            "original_text": seg.get("text", ""),
            "confidence": confidence,
            "review": review_of(seg, nll_threshold),
        })
    rule = "rank_top_half" if nll_threshold is None else f"nll>={nll_threshold}"
    return {
        **_envelope("transcribe", transcript_id, request_id),
        "status": "success",
        "producer": {
            "model_version": model_version or meta.get("model", "unknown"),
            "config_version": config_version or f"beam3;max{meta.get('max_segment_seconds')}s;review={rule}",
        },
        "payload": {"segments": segments},
    }


def build_app_correct_request(transcribe_response, terms=(), request_id=None):
    """앱(ProcessAudioUseCase)이 만드는 것과 같은 correct 요청: 검토 구간 + 앞뒤 원본 1개씩 + terms."""
    segs = transcribe_response["payload"]["segments"]
    targets = []
    for i, seg in enumerate(segs):
        if not seg["review"]["required"]:
            continue
        ctx = lambda s: [{"segment_id": s["segment_id"], "text": s["original_text"]}]
        targets.append({
            "segment": seg,
            "context_before": ctx(segs[i - 1]) if i > 0 else [],
            "context_after": ctx(segs[i + 1]) if i + 1 < len(segs) else [],
        })
    return {**_envelope("correct", transcribe_response["transcript_id"], request_id),
            "payload": {"targets": targets, "terms": list(terms)}}


def correct_request_v2_to_v1(app_request):
    """app 브랜치 형식(targets/terms) → correction/main.py 형식(segments + context 문자열).

    terms는 correction/main.py가 --glossary 파일로 받으므로 별도로 돌려준다.
    """
    payload = app_request["payload"]
    join = lambda items: " ".join(c["text"] for c in items if c.get("text")) or None
    segments = []
    for t in payload["targets"]:
        seg = dict(t["segment"])
        seg["context_before"] = join(t.get("context_before", []))
        seg["context_after"] = join(t.get("context_after", []))
        segments.append(seg)
    request = {k: app_request[k] for k in ("schema_version", "request_id", "transcript_id", "operation")}
    request["payload"] = {"segments": segments}
    return request, list(payload.get("terms", []))


def auto_selections(correct_response):
    """앱의 현재 자동 정책: corrected 구간은 첫 후보를 선택."""
    selections, candidates = [], []
    for outcome in correct_response.get("payload", {}).get("outcomes", []):
        candidates += outcome.get("candidates", [])
        if outcome["status"] == "corrected" and outcome["candidates"]:
            selections.append({"segment_id": outcome["segment_id"],
                               "candidate_id": outcome["candidates"][0]["candidate_id"], "origin": "automatic"})
    return candidates, selections


def merge(segments, candidates, selections, transcript_id, request_id=None, sep=" "):
    """계약 05→06 규칙: 선택이 있는 구간만 후보 text, 나머지는 original_text. 순서·개수 유지."""
    by_id = {c["candidate_id"]: c for c in candidates}
    chosen = {}
    for sel in selections:
        cand = by_id[sel["candidate_id"]]
        if cand["segment_id"] != sel["segment_id"]:
            raise ValueError(f"후보 {sel['candidate_id']}가 다른 구간의 것입니다.")
        chosen[sel["segment_id"]] = cand["text"]
    merged = [{"segment_id": s["segment_id"], "text": chosen.get(s["segment_id"], s["original_text"])}
              for s in segments]
    return {**_envelope("merge", transcript_id, request_id), "status": "success",
            "producer": {"model_version": "midterm-eval-merge-adapter", "config_version": "join-space"},
            "payload": {"segments": merged, "text": sep.join(m["text"] for m in merged if m["text"])}}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("transcribe-response")
    a.add_argument("stt_json")
    a.add_argument("--transcript-id", default="tr-eval")
    a.add_argument("--nll-threshold", type=float)
    b = sub.add_parser("correct-v1")
    b.add_argument("app_request_json")
    args = p.parse_args()
    if args.cmd == "transcribe-response":
        doc = json.load(open(args.stt_json, encoding="utf-8"))
        out = to_transcribe_response(doc, args.transcript_id, nll_threshold=args.nll_threshold)
    else:
        out, terms = correct_request_v2_to_v1(json.load(open(args.app_request_json, encoding="utf-8")))
        if terms:
            print("terms는 --glossary 파일로 따로 넘겨야 합니다: " + ", ".join(terms), file=sys.stderr)
    json.dump(out, sys.stdout, ensure_ascii=False, indent=2)
    print()


if __name__ == "__main__":
    main()
