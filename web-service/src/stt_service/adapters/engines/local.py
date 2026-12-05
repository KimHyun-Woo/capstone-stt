import json
import os
import shutil
import tempfile
import wave
from pathlib import Path
from uuid import uuid4

from stt_service.adapters.transcript_v2 import project_v2
from stt_service.config import RuntimeConfig
from stt_service.domain.audio_review import SlotReview
from stt_service.domain.checkpoints import (
    CheckpointStorageError,
    checkpoint,
    reserve_output,
    saved_audio,
    saved_audio_sha256,
)
from stt_service.domain.llm import ExternalLlmUsage, RiskAssessor
from stt_service.domain.local_engine import ResidentEngineConfig, V2EngineConfig
from stt_service.domain.models import ServiceError
from stt_service.domain.results import (
    AUDIO_REVIEW_RESULT_VERSION,
    SLOT_REVIEW_RESULT_VERSION,
    V2_RESULT_VERSION,
    AudioReviewRun,
    Confidence,
    Cost,
    LocalProvenance,
    Metrics,
    PipelineContext,
    PipelineResult,
    ResidentProvenance,
    Review,
    Segment,
    StageWarning,
)
from stt_service.domain.resume import current_resume, llm_inputs
from stt_service.domain.timing import timed_call, timing_stage
from stt_service.domain.transcript_v2 import V2Document

from .clova_web import ClovaStage
from .llm import OllamaRiskAssessor
from .long90_vertex import AudioPlan, review_live
from .mock import MockPipeline
from .process import exchange
from .resident import ResidentTranscriber
from .v1 import V1Transcriber
from .v2 import V2Transcriber
from .vertex import VertexRiskAssessor


class LocalPipeline:
    def __init__(self, config: RuntimeConfig):
        self.config = config
        self.resident = (
            ResidentTranscriber(config.local_engine)
            if isinstance(config.local_engine, ResidentEngineConfig)
            else None
        )
        self.v2 = (
            V2Transcriber(config.local_engine)
            if isinstance(config.local_engine, V2EngineConfig)
            else None
        )

    def close(self):
        if self.resident:
            self.resident.close()
        if self.v2:
            self.v2.close()

    def process(self, context: PipelineContext) -> PipelineResult:
        profile = self.config.local_engine
        if profile is None:
            raise ServiceError("ENGINE_UNAVAILABLE", "로컬 전사 실행체가 설정되지 않았습니다.")
        if (
            context.settings.local_stt_provider != profile.provider
            or context.settings.local_engine_revision != profile.fingerprint
        ):
            raise ServiceError(
                "ENGINE_CONFIGURATION_CHANGED",
                "접수 후 로컬 실행체 설정이 바뀌었습니다. 이전 설정을 복원하거나 새 작업으로 제출해 주세요.",
            )
        maximum = min(profile.max_duration_ms, self.config.max_duration_ms)
        if context.duration_ms > maximum:
            raise ServiceError(
                "DURATION_LIMIT_EXCEEDED", "로컬 전사 실행체의 음성 길이 제한을 넘었습니다."
            )
        parent = (self.config.data_dir / "jobs" / str(context.job_id)).resolve()
        parent.mkdir(parents=True, exist_ok=True)
        runtime = current_resume()
        if runtime is not None and runtime.normalized is not None:
            reserve_output(runtime.normalized.stat().st_size)
            with tempfile.TemporaryDirectory(prefix="normalized-", dir=parent) as folder:
                normalized = Path(folder) / "audio.wav"
                shutil.copyfile(runtime.normalized, normalized)
                runtime.notice("normalized_audio", "audio", "audio_normalization")
                return self._transcribe(context, normalized, maximum, record=False)
        with tempfile.TemporaryDirectory(prefix="normalized-", dir=parent) as folder:
            assert Path(folder).resolve().parent == parent
            normalized = Path(folder) / "audio.wav"
            demuxer = {".wav": "wav", ".flac": "flac", ".mp3": "mp3", ".aac": "aac", ".m4a": "mov"}
            # Headerless decoded bytes at 16 kHz, mono, s16le = 32,000 bytes/sec.
            # Bound disk output even if the input header underreports its duration.
            max_bytes = maximum * 32 + 65536
            reserve_output(max_bytes)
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
            return self._transcribe(context, normalized, maximum)

    def _transcribe(self, context, normalized, maximum, *, record=True):
        profile = self.config.local_engine
        if normalized.stat().st_size >= maximum * 32 + 65536:
            raise ServiceError("DURATION_LIMIT_EXCEEDED", "정규화 음성의 출력 제한을 넘었습니다.")
        try:
            with wave.open(str(normalized), "rb") as audio:
                if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (
                    1,
                    2,
                    16000,
                ):
                    raise ValueError("Unexpected normalized WAV format")
                sample_count = audio.getnframes()
                duration = round(sample_count * 1000 / 16000)
            if duration <= 0 or duration > maximum:
                raise ServiceError(
                    "DURATION_LIMIT_EXCEEDED", "정규화 음성 길이의 허용 범위를 넘었습니다."
                )
        except (wave.Error, EOFError, ValueError) as exc:
            raise ServiceError(
                "AUDIO_NORMALIZATION_FAILED", "변환한 WAV 파일을 확인할 수 없습니다."
            ) from exc
        if record:
            checkpoint(
                "normalized_audio",
                "audio",
                normalized,
                duration_ms=duration,
                engine_revision=profile.fingerprint,
                normalization="pcm-s16le-16khz-mono-v1",
                source_duration_ms=context.duration_ms,
            )
        document = None
        if self.v2:
            request_id = uuid4()
            runtime = current_resume()
            if runtime and runtime.v2_output is not None:
                document = V2Document.model_validate(json.loads(runtime.v2_output.read_bytes()))
                document.validate_duration(duration)
                runtime.notice("v2_output", "transcript", "local_transcription")
            else:
                # Keep unacknowledged output outside TemporaryDirectory. Never
                # delete/overwrite it or automatically retry a lost response.
                output = normalized.parent.parent / f"v2-output-{request_id}.json"
                reserve_output(profile.max_result_bytes)
                document = timed_call(
                    "local_transcription", self.v2.transcribe, normalized, output, duration
                )
                checkpoint(
                    "v2_output",
                    "transcript",
                    output,
                    duration_ms=duration,
                    engine_revision=profile.fingerprint,
                    contract="sttp-output-1.1",
                )
                # Exact engine bytes are now preserved in the immutable checkpoint.
                output.unlink()
            segments, _ = project_v2(document, duration)
            provenance = LocalProvenance(
                request_id=request_id,
                model_version=profile.model_version,
                config_version="sttp-output-1.1/web-projection-1",
                engine_revision=profile.fingerprint,
                source_duration_ms=context.duration_ms,
                normalized_duration_ms=duration,
                package_version=profile.package_version,
                code_revision=profile.code_revision,
                assets_revision=profile.assets_revision,
            )
        elif self.resident:
            request_id = str(uuid4())
            # Never put engine output inside the normalized TemporaryDirectory.
            # Lost acknowledgements/collisions leave the original output untouched.
            attempt = normalized.parent.parent / "engine-attempts" / request_id
            attempt.mkdir(parents=True, exist_ok=False)
            reserve_output(profile.max_stdout_bytes)
            transcript = timed_call(
                "local_transcription",
                self.resident.transcribe,
                normalized,
                attempt / "transcript.json",
            )
            try:
                transcript.validate_duration(sample_count / 16000)
                segments = []
                for raw in transcript.segments:
                    start, end = (
                        round(raw.words[0].start_sec * 1000),
                        round(raw.words[-1].end_sec * 1000),
                    )
                    if start >= end:
                        raise ValueError("Time interval cannot be represented in milliseconds")
                    segments.append(
                        Segment(
                            segment_id=str(raw.segment_id),
                            start_ms=start,
                            end_ms=end,
                            original_text=raw.text,
                            local_text=raw.text,
                            text=raw.text,
                            retranscribed_text=None,
                            source="local",
                            error=None,
                            review=Review(required=False, reasons=[]),
                            confidence=Confidence(
                                kind="whisper_mean_token_nll",
                                value=raw.mean_token_nll,
                                higher_is_better=False,
                            ),
                        )
                    )
            except ValueError as exc:
                raise ServiceError(
                    "ENGINE_CONTRACT_INVALID", "로컬 전사 시각을 확인해 주세요."
                ) from exc
            provenance = ResidentProvenance(
                request_id=request_id,
                engine_revision=profile.fingerprint,
                source_duration_ms=context.duration_ms,
                normalized_duration_ms=duration,
                normalized_sample_count=sample_count,
                transcript=transcript,
            )
        else:
            request_id, producer, segments = V1Transcriber(profile).transcribe(
                normalized, str(context.job_id), duration
            )
            provenance = LocalProvenance(
                request_id=request_id,
                model_version=producer.model_version,
                config_version=producer.config_version,
                engine_revision=profile.fingerprint,
                source_duration_ms=context.duration_ms,
                normalized_duration_ms=duration,
            )
        return PipelineResult(
            schema_version=V2_RESULT_VERSION if self.v2 else "web-result-0.2",
            job_id=context.job_id,
            pipeline_mode="local",
            settings_revision=context.settings_revision,
            duration_ms=duration,
            outcome="success",
            segments=segments,
            windows=[],
            metrics=Metrics(retranscription_ratio=0, successful_retranscription_ratio=0),
            cost=Cost(kind="unavailable", estimated_billable_seconds=0),
            producer=(
                "v2-local-pipeline-v1"
                if self.v2
                else "resident-local-pipeline-v1"
                if self.resident
                else "v1-local-pipeline-v1"
            ),
            local_engine=provenance,
            quality=document.quality_report(duration) if document is not None else None,
            transcription_v2=document,
        )


class ConfiguredPipeline:
    def __init__(
        self,
        config: RuntimeConfig,
        *,
        risk_providers: dict[str, RiskAssessor] | None = None,
        external_usage_sink=None,
        connections=None,
    ):
        self.mock, self.local = MockPipeline(), LocalPipeline(config)
        self.audio_reviewer = config.audio_reviewer
        self.llm_profiles = config.llm_revisions
        self.external_usage_sink = external_usage_sink
        self.connections = connections
        self.clova = ClovaStage(connections)
        self.risk_providers = risk_providers
        if self.risk_providers is None:
            self.risk_providers = (
                {"ollama": OllamaRiskAssessor(config.local_llm)} if config.local_llm else {}
            )
            if "vertex_gemini" in self.llm_profiles:
                self.risk_providers["vertex_gemini"] = VertexRiskAssessor(config.vertex_llm)

    def close(self):
        self.local.close()

    def process(self, context: PipelineContext) -> PipelineResult:
        runtime = current_resume()
        if runtime and runtime.clova_plan:
            return self.clova.process(context, runtime=runtime)
        baseline = self._baseline(context)
        if context.settings.audio_review_provider != "none":
            return self._review_audio(context.settings, baseline, runtime)
        if context.settings.cloud_stt_provider == "clova" and not baseline.warnings:
            return self.clova.process(context, baseline, runtime)
        return baseline

    def _review_audio(self, settings, baseline, runtime):
        if settings.audio_review_profile is None:
            raise ServiceError("ENGINE_UNAVAILABLE", "접수 당시 음성 검수 설정이 없습니다.")
        live = settings.audio_review_profile.mode == "vertex_audio"
        if live and not settings.gemini_audio_confirmed:
            raise ServiceError(
                "EXTERNAL_CONFIRMATION_REQUIRED", "접수 당시 음성 검수 확인이 필요합니다."
            )
        wav = saved_audio() or (runtime.normalized if runtime else None)
        if wav is None or not wav.is_file() or baseline.transcription_v2 is None:
            raise ServiceError("STORAGE_ERROR", "음성 검수에 필요한 WAV 또는 v2 원본이 없습니다.")
        run = AudioReviewRun(
            profile=settings.audio_review_profile, enable_gap_slots=settings.enable_gap_slots
        )
        segments = baseline.segments
        usage = ExternalLlmUsage(model=run.profile.model) if live else None

        def record(value):
            try:
                self.external_usage_sink(str(baseline.job_id), value)
            except Exception as exc:
                raise CheckpointStorageError("Vertex 전송 사용량을 저장할 수 없습니다.") from exc

        try:
            with timing_stage("audio_review"):
                if live:
                    wav_sha = saved_audio_sha256() or (
                        runtime.refs[("normalized_audio", "audio")].sha256 if runtime else None
                    )
                    if not wav_sha or self.connections is None or self.external_usage_sink is None:
                        raise ServiceError(
                            "STORAGE_ERROR", "음성 검수의 전송 기록 경로가 없습니다."
                        )
                    try:
                        layout = AudioPlan(
                            wav,
                            baseline.transcription_v2,
                            run.profile,
                            run.enable_gap_slots,
                            wav_sha,
                        )
                    except ValueError as exc:
                        raise ServiceError(
                            "ENGINE_CONTRACT_INVALID",
                            "v2 단어를 90초 검수 구간에 매핑할 수 없습니다.",
                        ) from exc
                    response = review_live(wav, layout, self.connections, record, runtime, usage)
                elif self.audio_reviewer is None or self.audio_reviewer.profile != run.profile:
                    raise ServiceError(
                        "ENGINE_CONFIGURATION_CHANGED", "접수 당시의 음성 검수 실행체가 필요합니다."
                    )
                else:
                    response = self.audio_reviewer.review(
                        wav, baseline.transcription_v2, enable_gap_slots=run.enable_gap_slots
                    )
                verified_ids = {s.segment_id for s in segments}
                if isinstance(response, SlotReview):
                    try:
                        response.validate_mapping(
                            baseline.transcription_v2, baseline.duration_ms, run.enable_gap_slots
                        )
                    except ValueError as exc:
                        raise ServiceError(
                            "ENGINE_CONTRACT_INVALID", "검수 슬롯과 원본 단어가 일치하지 않습니다."
                        ) from exc
                    texts = response.row_texts()
                    verified_ids = {
                        s.segment_id
                        for s in response.slots
                        if s.segment_id and not s.fallback_reason
                    }
                else:
                    texts = response
                if (
                    not isinstance(texts, dict)
                    or texts.keys() != {s.segment_id for s in segments}
                    or any(
                        not isinstance(value, str) or not value.strip() for value in texts.values()
                    )
                ):
                    raise ServiceError(
                        "ENGINE_CONTRACT_INVALID",
                        "검수 결과의 구간 또는 텍스트가 올바르지 않습니다.",
                    )
                if isinstance(response, SlotReview):
                    run.alignment = response
                segments = [
                    s.model_copy(
                        update={
                            "source": "gemini_reviewed"
                            if s.segment_id in verified_ids
                            else "local",
                            "text": texts[s.segment_id],
                        }
                    )
                    for s in segments
                ]
        except ServiceError as exc:
            if exc.info.code == "STORAGE_ERROR":
                raise
            run.error = exc.info
        return baseline.model_copy(
            update={
                "schema_version": SLOT_REVIEW_RESULT_VERSION
                if run.alignment is not None
                else AUDIO_REVIEW_RESULT_VERSION,
                "audio_review": run,
                "cost": Cost.for_external_usage(usage) if live else baseline.cost,
                "segments": segments,
                "outcome": "partial_success" if run.partial else "success",
            }
        )

    def _baseline(self, context: PipelineContext) -> PipelineResult:
        provider = context.settings.llm_provider
        risk_providers, profiles = self.risk_providers, self.llm_profiles
        if provider == "vertex_gemini" and context.settings.vertex_connection_version:
            if self.connections is None:
                raise ServiceError(
                    "CREDENTIAL_UNAVAILABLE", "작업에 고정된 Vertex 연결 저장소가 필요합니다."
                )
            assessor = self.connections.assessor(context.settings.vertex_connection_version)
            risk_providers = dict(risk_providers, vertex_gemini=assessor)
            profiles = dict(profiles, vertex_gemini=assessor.config.fingerprint)
        if provider != "none" and (
            provider not in risk_providers
            or profiles.get(provider) != context.settings.llm_profile_revision
        ):
            raise ServiceError(
                "LLM_CONFIGURATION_CHANGED",
                "접수 당시 LLM 실행 설정을 유지하거나 새 작업으로 제출해 주세요.",
            )
        runtime = current_resume()
        if runtime and runtime.baseline is not None:
            result = runtime.rebind(runtime.baseline, context)
            runtime.notice("local_baseline", "transcript", "local_transcription")
        else:
            result = (
                self.local if context.settings.pipeline_mode == "local" else self.mock
            ).process(context)
        if context.settings.pipeline_mode == "local":
            result = PipelineResult.model_validate(result.model_dump(mode="json"))
            baseline_settings = context.settings.model_copy(
                update={
                    "llm_provider": "none",
                    "llm_profile_revision": None,
                    "billing_policy_version": "no-external-v1",
                    "cloud_stt_provider": "none",
                    "clova_connection_version": None,
                    "clova_audio_confirmed": False,
                    "audio_review_provider": "none",
                    "audio_review_profile": None,
                    "gemini_audio_confirmed": False,
                    "enable_gap_slots": False,
                }
            )
            result.validate_context(context.model_copy(update={"settings": baseline_settings}))
            if not (runtime and runtime.baseline is not None):
                checkpoint("local_baseline", "transcript", result.model_dump(mode="json"))
        if provider == "none":
            return result
        inputs = llm_inputs(result)
        transcript_id = (runtime.transcript_id if runtime else None) or context.job_id
        usage = None

        def record_usage(value):
            nonlocal usage
            if self.external_usage_sink is None:
                raise ServiceError("STORAGE_ERROR", "외부 LLM 사용 기록 저장소가 필요합니다.")
            self.external_usage_sink(str(context.job_id), value)
            usage = value.model_copy(deep=True)

        try:
            if provider == "vertex_gemini":
                evaluation = risk_providers[provider].assess(
                    transcript_id,
                    inputs,
                    on_usage=record_usage,
                )
            else:
                evaluation = risk_providers[provider].assess(transcript_id, inputs)
            if evaluation.transcript_id != transcript_id:
                raise ServiceError(
                    "SELECTION_FAILED", "LLM 판별 결과의 작업 ID가 일치하지 않습니다."
                )
            if (
                evaluation.run.provider != provider
                or evaluation.run.profile_revision != context.settings.llm_profile_revision
            ):
                raise ServiceError("SELECTION_FAILED", "LLM 판별 실행 설정이 일치하지 않습니다.")
            try:
                evaluation.response.validate_inputs(
                    {s.segment_id: s.local_text for s in result.segments}
                )
            except ValueError as exc:
                raise ServiceError(
                    "SELECTION_FAILED", "LLM 판별 위치가 원문과 일치하지 않습니다."
                ) from exc
        except ServiceError as exc:
            if exc.info.code not in {
                "SELECTION_FAILED",
                "LLM_AUTH_FAILED",
                "LLM_REQUEST_LIMIT",
                "LLM_EXPORT_DISABLED",
            }:
                raise
            updated = result.model_dump(mode="json")
            updated.update(
                schema_version=V2_RESULT_VERSION
                if result.transcription_v2 is not None
                else "web-result-0.4",
                outcome="partial_success",
                warnings=[
                    StageWarning(
                        provider=provider,
                        profile_revision=context.settings.llm_profile_revision,
                        error=exc.info,
                    ).model_dump(mode="json")
                ],
            )
            if usage is not None:
                updated["cost"] = Cost.for_external_usage(usage).model_dump(mode="json")
            return PipelineResult.model_validate(updated)
        by_id = {a.segment_id: a for a in evaluation.response.assessments}
        updated = result.model_dump(mode="json")
        filtered = evaluation.run.position_filter is not None
        updated.update(
            schema_version=V2_RESULT_VERSION
            if result.transcription_v2 is not None
            else "web-result-0.5"
            if filtered
            else "web-result-0.3",
            outcome="partial_success" if filtered else "success",
            llm=evaluation.run.model_dump(mode="json"),
        )
        if evaluation.run.external_usage is not None:
            updated["cost"] = Cost.for_external_usage(evaluation.run.external_usage).model_dump(
                mode="json"
            )
        for segment in updated["segments"]:
            segment["llm_assessment"] = by_id[segment["segment_id"]].model_dump(mode="json")
        return PipelineResult.model_validate(updated)
