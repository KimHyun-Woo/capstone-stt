import os
import tempfile
import wave
from pathlib import Path

from stt_service.config import RuntimeConfig
from stt_service.domain.llm import RiskAssessor
from stt_service.domain.models import ServiceError
from stt_service.domain.results import (
    Cost,
    LocalProvenance,
    Metrics,
    PipelineContext,
    PipelineResult,
)
from stt_service.domain.timing import timed_call

from .llm import OllamaRiskAssessor
from .mock import MockPipeline
from .process import exchange
from .v1 import V1Transcriber
from .vertex import VertexRiskAssessor


class LocalPipeline:
    def __init__(self, config: RuntimeConfig):
        self.config = config

    def process(self, context: PipelineContext) -> PipelineResult:
        profile = self.config.local_engine
        if profile is None:
            raise ServiceError("ENGINE_UNAVAILABLE", "로컬 전사 실행체가 설정되지 않았습니다.")
        if context.settings.local_engine_revision != profile.fingerprint:
            raise ServiceError(
                "ENGINE_CONFIGURATION_CHANGED",
                "접수 후 로컬 실행체 설정이 바뀌었습니다. 이전 설정을 복원하거나 새 작업으로 제출해 주세요.",
            )
        maximum = min(profile.max_duration_ms, self.config.max_duration_ms)
        if context.duration_ms > maximum:
            raise ServiceError(
                "DURATION_LIMIT_EXCEEDED", "로컬 전사 실행체의 음성 길이 제한을 넘었습니다."
            )
        parent = context.input_path.parent.resolve()
        with tempfile.TemporaryDirectory(prefix="normalized-", dir=parent) as folder:
            assert Path(folder).resolve().parent == parent
            normalized = Path(folder) / "audio.wav"
            demuxer = {".wav": "wav", ".flac": "flac", ".mp3": "mp3", ".aac": "aac", ".m4a": "mov"}
            # Headerless decoded bytes at 16 kHz, mono, s16le = 32,000 bytes/sec.
            # Bound disk output even if the input header underreports its duration.
            max_bytes = maximum * 32 + 65536
            command = [
                self.config.ffmpeg,
                "-nostdin",
                "-v",
                "error",
                "-protocol_whitelist",
                "file",
                "-f",
                demuxer[context.input_path.suffix.lower()],
                "-i",
                str(context.input_path),
                "-map",
                "0:a:0",
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-c:a",
                "pcm_s16le",
                "-fs",
                str(max_bytes),
                "-y",
                str(normalized),
            ]
            try:
                timed_call(
                    "audio_normalization",
                    exchange,
                    command,
                    cwd=parent,
                    environment=os.environ.copy(),
                    body=b"",
                    timeout=profile.normalization_timeout_seconds,
                    max_stdout=4096,
                )
            except ServiceError as exc:
                code = (
                    "MEDIA_TOOL_UNAVAILABLE"
                    if exc.info.code == "ENGINE_UNAVAILABLE"
                    else "AUDIO_NORMALIZATION_FAILED"
                )
                raise ServiceError(code, "음성을 로컬 전사용 WAV로 변환하지 못했습니다.") from exc
            if normalized.stat().st_size >= max_bytes:
                raise ServiceError(
                    "DURATION_LIMIT_EXCEEDED", "정규화 음성이 실행체의 출력 제한을 넘었습니다."
                )
            try:
                with wave.open(str(normalized), "rb") as audio:
                    if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (
                        1,
                        2,
                        16000,
                    ):
                        raise ValueError("Unexpected normalized WAV format")
                    duration = round(audio.getnframes() * 1000 / 16000)
                if duration <= 0 or duration > maximum:
                    raise ServiceError(
                        "DURATION_LIMIT_EXCEEDED", "변환한 음성의 길이가 허용 범위를 벗어났습니다."
                    )
            except (wave.Error, EOFError, ValueError) as exc:
                raise ServiceError(
                    "AUDIO_NORMALIZATION_FAILED", "변환한 WAV 파일을 확인할 수 없습니다."
                ) from exc
            request_id, producer, segments = V1Transcriber(profile).transcribe(
                normalized, str(context.job_id), duration
            )
            return PipelineResult(
                schema_version="web-result-0.2",
                job_id=context.job_id,
                pipeline_mode="local",
                settings_revision=context.settings_revision,
                duration_ms=duration,
                outcome="success",
                segments=segments,
                windows=[],
                metrics=Metrics(retranscription_ratio=0, successful_retranscription_ratio=0),
                cost=Cost(kind="unavailable", estimated_billable_seconds=0),
                producer="v1-local-pipeline-v1",
                local_engine=LocalProvenance(
                    request_id=request_id,
                    model_version=producer.model_version,
                    config_version=producer.config_version,
                    engine_revision=profile.fingerprint,
                    source_duration_ms=context.duration_ms,
                    normalized_duration_ms=duration,
                ),
            )


class ConfiguredPipeline:
    def __init__(
        self,
        config: RuntimeConfig,
        *,
        risk_providers: dict[str, RiskAssessor] | None = None,
        external_usage_sink=None,
    ):
        self.mock, self.local = MockPipeline(), LocalPipeline(config)
        self.llm_profiles = config.llm_revisions
        self.external_usage_sink = external_usage_sink
        self.risk_providers = risk_providers
        if self.risk_providers is None:
            self.risk_providers = (
                {"ollama": OllamaRiskAssessor(config.local_llm)} if config.local_llm else {}
            )
            if "vertex_gemini" in self.llm_profiles:
                self.risk_providers["vertex_gemini"] = VertexRiskAssessor(config.vertex_llm)

    def process(self, context: PipelineContext) -> PipelineResult:
        provider = context.settings.llm_provider
        if provider != "none" and (
            provider not in self.risk_providers
            or self.llm_profiles.get(provider) != context.settings.llm_profile_revision
        ):
            raise ServiceError(
                "LLM_CONFIGURATION_CHANGED",
                "접수 당시 LLM 실행 설정을 유지하거나 새 작업으로 제출해 주세요.",
            )
        result = (self.local if context.settings.pipeline_mode == "local" else self.mock).process(
            context
        )
        if provider == "none":
            return result
        inputs = []
        for index, segment in enumerate(result.segments):
            inputs.append(
                {
                    "segment_id": segment.segment_id,
                    "local_text": segment.local_text,
                    "confidence": segment.confidence.model_dump() if segment.confidence else None,
                    "context_before": result.segments[index - 1].local_text if index else None,
                    "context_after": result.segments[index + 1].local_text
                    if index + 1 < len(result.segments)
                    else None,
                }
            )
        if provider == "vertex_gemini":
            if self.external_usage_sink is None:
                raise ServiceError("STORAGE_ERROR", "외부 LLM 사용 기록 저장소가 필요합니다.")
            evaluation = self.risk_providers[provider].assess(
                context.job_id,
                inputs,
                on_usage=lambda usage: self.external_usage_sink(str(context.job_id), usage),
            )
        else:
            evaluation = self.risk_providers[provider].assess(context.job_id, inputs)
        if evaluation.transcript_id != context.job_id:
            raise ServiceError("SELECTION_FAILED", "LLM 판별 결과의 작업 ID가 일치하지 않습니다.")
        evaluation.response.validate_inputs({s.segment_id: s.local_text for s in result.segments})
        by_id = {a.segment_id: a for a in evaluation.response.assessments}
        updated = result.model_dump(mode="json")
        updated.update(schema_version="web-result-0.3", llm=evaluation.run.model_dump(mode="json"))
        if evaluation.run.external_usage is not None:
            updated["cost"] = Cost.for_external_usage(evaluation.run.external_usage).model_dump(
                mode="json"
            )
        for segment in updated["segments"]:
            segment["llm_assessment"] = by_id[segment["segment_id"]].model_dump(mode="json")
        return PipelineResult.model_validate(updated)
