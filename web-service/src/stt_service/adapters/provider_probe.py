"""One bounded, explicit synthetic request; no retry or provider response text persistence."""

import hashlib
import io
import json
import wave

import httpx

from stt_service.domain.models import ServiceError


def synthetic_wav():
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(bytes(32000))
    return output.getvalue()


def normalize_clova(value):
    if value.get("result") != "COMPLETED" or not isinstance(value.get("segments", []), list):
        raise ServiceError(
            "PROVIDER_RESPONSE_INVALID", "CLOVA 인식 완료 응답을 확인하지 못했습니다."
        )
    segments = []
    for item in value.get("segments", []):
        start, end, text = item.get("start"), item.get("end"), item.get("text")
        if (
            type(start) is not int
            or type(end) is not int
            or start < 0
            or end <= start
            or not isinstance(text, str)
        ):
            raise ServiceError(
                "PROVIDER_RESPONSE_INVALID", "CLOVA 구간 응답의 시각·텍스트 형식이 다릅니다."
            )
        segments.append(dict(start_ms=start, end_ms=end, text=text))
    return segments


def probe(provider, profile, secret, headers_factory=None, transport=None):
    if provider == "vertex_gemini":
        endpoint = profile.endpoint
        headers = headers_factory(endpoint, profile.project_id)
        generation_config = {"temperature": 0, "maxOutputTokens": 32}
        if profile.thinking_budget is not None:
            generation_config["thinkingConfig"] = {"thinkingBudget": profile.thinking_budget}
        arguments = {
            "json": {
                "contents": [
                    {
                        "role": "user",
                        "parts": [{"text": "연결 확인용 합성 문장입니다. OK만 반환하세요."}],
                    }
                ],
                "generationConfig": generation_config,
            }
        }
    else:
        endpoint = secret["invoke_url"] + "/recognizer/upload"
        headers = {"X-CLOVASPEECH-API-KEY": secret["key"]}
        arguments = {
            "files": {"media": ("synthetic-silence.wav", synthetic_wav(), "audio/wav")},
            "data": {
                "params": json.dumps(
                    {
                        "language": profile.language,
                        "completion": "sync",
                        "fullText": True,
                        "wordAlignment": False,
                        "diarization": {"enable": False},
                    }
                )
            },
        }
    with httpx.Client(
        trust_env=False, follow_redirects=False, transport=transport, timeout=15
    ) as client:
        with client.stream("POST", endpoint, headers=headers, **arguments) as response:
            status = response.status_code
            if not 200 <= status < 300:
                code = (
                    "PROVIDER_AUTH_FAILED"
                    if status in {401, 403}
                    else "PROVIDER_RATE_LIMIT"
                    if status == 429
                    else "PROVIDER_MODEL_UNAVAILABLE"
                    if status == 404
                    else "PROVIDER_REQUEST_FAILED"
                )
                return {"state": "failed", "code": code, "http_status": status}
            data = bytearray()
            for chunk in response.iter_bytes(chunk_size=16384):
                data.extend(chunk)
                if len(data) > 32768:
                    raise ServiceError(
                        "PROVIDER_RESPONSE_INVALID", "연결 시험 응답이 상한을 넘었습니다."
                    )
            try:
                body = json.loads(data)
                if not isinstance(body, dict):
                    raise ValueError()
                identifier = (
                    body.get("responseId") if provider == "vertex_gemini" else body.get("token")
                )
                request_id = (
                    hashlib.sha256(identifier.encode()).hexdigest()
                    if isinstance(identifier, str)
                    else None
                )
                if provider == "vertex_gemini":
                    if not body.get("candidates"):
                        raise ValueError()
                    usage = body.get("usageMetadata", {})
                    counts = {
                        key: usage[key]
                        for key in ("promptTokenCount", "candidatesTokenCount", "totalTokenCount")
                        if type(usage.get(key)) is int and usage[key] >= 0
                    }
                    return {
                        "state": "response_received",
                        "http_status": status,
                        "usage": counts,
                        "request_id_hash": request_id,
                    }
                segments = normalize_clova(body)
                return {
                    "state": "response_received",
                    "http_status": status,
                    "segment_count": len(segments),
                    "sent_audio_ms": 1000,
                    "request_id_hash": request_id,
                }
            except (ValueError, TypeError, AttributeError, ServiceError):
                return {
                    "state": "failed",
                    "code": "PROVIDER_RESPONSE_INVALID",
                    "http_status": status,
                }
