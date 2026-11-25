"""Verified manual resume plans, admission and immutable request receipts."""

import hashlib
import json
import re
import wave

from pydantic import ValidationError

from stt_service.adapters.admission import AdmissionControl
from stt_service.application.connections import ProviderConnections
from stt_service.domain.llm import RiskResponse, build_batches
from stt_service.domain.models import ExecutionSettings, ServiceError
from stt_service.domain.results import Cost, PipelineResult
from stt_service.domain.resume import (
    CheckpointRef,
    ResumePlan,
    ResumeRuntime,
    fingerprint,
    llm_inputs,
    state_revision,
)
from stt_service.domain.transcript_v2 import V2Document


class ResumeService:
    def __init__(self, config, store, files, connections=None):
        self.config, self.store, self.files = config, store, files
        self.admission = AdmissionControl(config, store)
        self.connections = connections or ProviderConnections(config, store)

    def llm_profile(self, settings):
        if settings.vertex_connection_version:
            return self.connections.resolve_vertex(settings.vertex_connection_version)[0]
        return self.config.llm_profiles.get(settings.llm_provider)

    @staticmethod
    def unavailable(message):
        raise ServiceError("RESUME_NOT_AVAILABLE", message)

    def _profiles(self, settings):
        if settings.pipeline_mode == "local":
            profile = self.config.local_engine
            if (
                profile is None
                or profile.provider != settings.local_stt_provider
                or profile.fingerprint != settings.local_engine_revision
            ):
                self.unavailable("접수 당시의 로컬 실행 설정을 사용할 수 없습니다.")
            if settings.llm_provider != "none" and (
                self.llm_profile(settings) is None
                or self.llm_profile(settings).fingerprint != settings.llm_profile_revision
            ):
                self.unavailable("접수 당시의 LLM 실행 설정을 사용할 수 없습니다.")

    def _input(self, state):
        parent = state["chain"][0]
        file = self.store.file(parent.job_id, "input")
        owners = {job.job_id for job in state["chain"]}
        if (file.source_job_id or file.job_id) not in owners or (
            file.sha256 != parent.sha256 or file.size_bytes != parent.size_bytes
        ):
            self.unavailable("입력 파일과 원본 계보가 일치하지 않습니다.")
        self.files.verify_streamed(file)

    def _payload(self, ref, state):
        parent = state["chain"][0]
        owner = next((job for job in state["chain"] if job.job_id == ref.job_id), None)
        manifest = json.loads(ref.manifest_json)
        settings_hash = hashlib.sha256(parent.settings_snapshot_json.encode()).hexdigest()
        if (
            owner is None
            or owner.sha256 != parent.sha256
            or owner.settings_snapshot_json != parent.settings_snapshot_json
            or manifest.get("schema_version") != "web-checkpoint-0.1"
            or manifest.get("input_sha256") != parent.sha256
            or manifest.get("settings_sha256") != settings_hash
        ):
            self.unavailable("단계 결과의 입력·설정·스키마가 원본과 일치하지 않습니다.")
        if ref.stage == "v2_output":
            metadata = manifest["metadata"]
            settings = ExecutionSettings.model_validate_json(parent.settings_snapshot_json)
            if (
                settings.local_stt_provider != "v2"
                or metadata.get("engine_revision") != settings.local_engine_revision
                or metadata.get("contract") != "sttp-output-1.1"
            ):
                self.unavailable("v2 원본 결과의 실행체·계약이 일치하지 않습니다.")
            path = self.files.verify_streamed(ref)
            V2Document.model_validate(json.loads(path.read_bytes())).validate_duration(
                metadata["duration_ms"]
            )
            return path
        if ref.stage != "normalized_audio":
            value = json.loads(self.files.read_verified(ref))
            if ref.stage in {"local_baseline", "final_candidate"}:
                result = PipelineResult.model_validate(value)
                if (
                    str(result.job_id) != ref.job_id
                    or result.settings_revision != parent.settings_revision
                ):
                    self.unavailable("단계 결과의 생성 작업이 일치하지 않습니다.")
                if ref.stage == "local_baseline" and (
                    result.pipeline_mode != "local" or result.llm is not None or result.warnings
                ):
                    self.unavailable("유효한 로컬 기준선이 아닙니다.")
            return value
        path = self.files.verify_streamed(ref)
        with wave.open(str(path), "rb") as audio:
            duration = round(audio.getnframes() * 1000 / 16000)
            if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, 16000):
                self.unavailable("저장한 정규화 음성 형식이 일치하지 않습니다.")
        metadata = manifest["metadata"]
        settings = ExecutionSettings.model_validate_json(parent.settings_snapshot_json)
        if (
            duration <= 0
            or duration != metadata["duration_ms"]
            or metadata["engine_revision"] != settings.local_engine_revision
            or metadata["normalization"] != "pcm-s16le-16khz-mono-v1"
            or duration > min(self.config.max_duration_ms, self.config.local_engine.max_duration_ms)
        ):
            self.unavailable("저장한 정규화 음성의 설정·길이가 일치하지 않습니다.")
        return path

    @staticmethod
    def _history(state, exclude_job_id=None):
        count = 0
        for job in state["lineage"]:
            if job.job_id != exclude_job_id and job.cost_json:
                cost = Cost.model_validate_json(job.cost_json)
                if cost.llm_usage:
                    count += len(cost.llm_usage.requests)
        return count

    def preview(self, job_id, principal="local") -> ResumePlan:
        return self._prepare(job_id, principal)[0]

    def _prepare(self, job_id, principal="local", *, exclude_job_id=None):
        try:
            state = self.store.resume_state(job_id, principal)
            parent = state["chain"][0]
            if parent.status != "completed" or parent.outcome not in {"failure", "partial_success"}:
                self.unavailable("실패로 종료된 작업만 재개할 수 있습니다.")
            active = next(
                (
                    row
                    for row in state["lineage"]
                    if row.job_id != exclude_job_id
                    and row.parent_job_id
                    and row.status in {"queued", "running"}
                ),
                None,
            )
            if active:
                raise ServiceError(
                    "RESUME_IN_PROGRESS",
                    "원본 계보에 이미 대기·실행 중인 재개 작업이 있습니다.",
                    existing_job_id=active.job_id,
                )
            settings = ExecutionSettings.model_validate_json(parent.settings_snapshot_json)
            self._profiles(settings)
            self._input(state)
            rank = {job.job_id: index for index, job in enumerate(state["chain"])}
            candidates = sorted(state["checkpoints"], key=lambda row: rank[row.job_id])
            latest = {}
            for row in candidates:
                latest.setdefault(
                    (row.stage, row.unit_id), CheckpointRef.model_validate(row.model_dump())
                )
            chosen, payloads = [], {}

            def include(ref):
                payloads[(ref.stage, ref.unit_id)] = self._payload(ref, state)
                chosen.append(ref)
                return payloads[(ref.stage, ref.unit_id)]

            final = latest.get(("final_candidate", "result"))
            baseline = latest.get(("local_baseline", "transcript"))
            normalized = latest.get(("normalized_audio", "audio"))
            v2_output = latest.get(("v2_output", "transcript"))
            missing = 0
            history = self._history(state, exclude_job_id)
            inherited_final = False
            if final and parent.resume_plan_json:
                previous_plan = ResumePlan.model_validate_json(parent.resume_plan_json)
                inherited_final = (
                    previous_plan.from_stage == "result_save" and final in previous_plan.checkpoints
                )
            if (
                parent.outcome == "failure"
                and final
                and (final.job_id == parent.job_id or inherited_final)
            ):
                result = PipelineResult.model_validate(include(final))
                stage = "result_save"
                duration = (
                    result.local_engine.source_duration_ms
                    if result.local_engine
                    else result.duration_ms
                )
            elif settings.pipeline_mode == "local" and baseline:
                result = PipelineResult.model_validate(include(baseline))
                stage = "llm_risk" if settings.llm_provider != "none" else "result_save"
                duration = result.local_engine.source_duration_ms
                if settings.llm_provider != "none":
                    provider = settings.llm_provider
                    config = self.llm_profile(settings)
                    batches = build_batches(llm_inputs(result), config)
                    transcript_id = str(result.baseline_transcript_id or result.job_id)
                    for number, batch in enumerate(batches, 1):
                        ref = latest.get(("llm_batch", f"{provider}-{number:06d}"))
                        if ref is None:
                            missing += 1
                            continue
                        value = include(ref)
                        if (
                            value["transcript_id"] != transcript_id
                            or value["provider"] != provider
                            or value["profile_revision"] != config.fingerprint
                            or value["inputs"] != batch
                        ):
                            self.unavailable(
                                "저장한 LLM 배치가 고정한 기준선·분할 정책과 일치하지 않습니다."
                            )
                        RiskResponse.model_validate(value["response"]).validate_inputs(
                            {item["segment_id"]: item["local_text"] for item in batch}
                        )
            elif settings.pipeline_mode == "local" and normalized:
                include(normalized)
                if settings.local_stt_provider == "v2" and v2_output:
                    include(v2_output)
                stage = "local_transcription"
                metadata = json.loads(normalized.manifest_json)["metadata"]
                duration = (
                    metadata.get("source_duration_ms")
                    or parent.duration_ms
                    or metadata["duration_ms"]
                )
                if settings.llm_provider == "vertex_gemini":
                    missing = max(0, self.llm_profile(settings).max_requests_per_job - history)
            else:
                self.unavailable("재사용할 단계 결과가 없거나 아직 지원하지 않는 실패 단계입니다.")
            external = settings.llm_provider == "vertex_gemini" and stage != "result_save"
            if external and history + missing > self.llm_profile(settings).max_requests_per_job:
                self.unavailable(
                    "원본 계보의 LLM 요청 한도가 부족해 추가 요청을 시작할 수 없습니다."
                )
            plan = ResumePlan(
                parent_job_id=parent.job_id,
                root_job_id=state["chain"][-1].job_id,
                from_stage=stage,
                input_duration_ms=duration,
                state_revision=state_revision(state, exclude_job_id=exclude_job_id),
                checkpoints=chosen,
                external_history_count=history,
                external_requests_required=external and missing > 0,
                max_external_requests=missing if external else 0,
            )
            return plan, payloads
        except ServiceError as exc:
            if exc.info.code in {"JOB_NOT_FOUND", "RESUME_NOT_AVAILABLE", "RESUME_IN_PROGRESS"}:
                raise
            self.unavailable("재개에 필요한 저장 파일을 확인할 수 없습니다.")
        except (
            ValidationError,
            ValueError,
            TypeError,
            KeyError,
            OSError,
            EOFError,
            wave.Error,
        ) as exc:
            raise ServiceError(
                "RESUME_NOT_AVAILABLE", "저장한 단계 결과가 없거나 손상됐습니다."
            ) from exc

    def describe(self, job_id, principal="local"):
        """Public projection of a verified plan; never include paths or checkpoint manifests."""
        try:
            plan, payloads = self._prepare(job_id, principal)
        except ServiceError as exc:
            if exc.info.code not in {"RESUME_NOT_AVAILABLE", "RESUME_IN_PROGRESS"}:
                raise
            return dict(
                available=False,
                reason=exc.info.message,
                code=exc.info.code,
                existing_job_id=exc.existing_job_id,
            )
        parent = self.store.get_job(job_id)
        settings = ExecutionSettings.model_validate_json(parent.settings_snapshot_json)
        reuse = [
            dict(stage=ref.stage, unit_id=ref.unit_id, source_job_id=ref.job_id)
            for ref in plan.checkpoints
        ]
        execute, segments, chars = [], set(), 0
        if plan.from_stage == "local_transcription":
            execute.append(dict(stage="local_transcription", unit_id="transcript"))
            if settings.llm_provider != "none":
                execute.append(dict(stage="llm_risk", unit_id="after_transcription"))
        elif plan.from_stage == "llm_risk":
            baseline = PipelineResult.model_validate(payloads[("local_baseline", "transcript")])
            batches = build_batches(llm_inputs(baseline), self.llm_profile(settings))
            cached = {(ref.stage, ref.unit_id) for ref in plan.checkpoints}
            for number, batch in enumerate(batches, 1):
                unit = f"{settings.llm_provider}-{number:06d}"
                if ("llm_batch", unit) not in cached:
                    execute.append(dict(stage="llm_risk", unit_id=unit))
                    for item in batch:
                        segments.add(item["segment_id"])
                        chars += sum(
                            len(item.get(key) or "")
                            for key in ("local_text", "context_before", "context_after")
                        )
        execute.append(dict(stage="result_save", unit_id="result"))
        return dict(
            available=True,
            parent_job_id=job_id,
            root_job_id=plan.root_job_id,
            plan_revision=plan.revision,
            from_stage=plan.from_stage,
            reused_units=reuse,
            execute_units=execute,
            llm_provider=settings.llm_provider,
            external_requests_required=plan.external_requests_required,
            max_external_requests=plan.max_external_requests,
            external_history_count=plan.external_history_count,
            external_segment_ids=sorted(segments) if plan.external_requests_required else [],
            external_text_chars=chars
            if plan.external_requests_required and plan.from_stage == "llm_risk"
            else None,
            external_scope=(
                "실패·미실행 배치의 전사 텍스트와 앞뒤 문맥"
                if plan.from_stage == "llm_risk"
                else "로컬 재전사 후 생성할 전사 텍스트와 앞뒤 문맥"
            )
            if plan.external_requests_required
            else "추가 외부 전송 없음",
            estimated_extra_cost=None,
        )

    def accept(self, job_id, **request):
        return self.enqueue(job_id, return_receipt=True, **request)

    def enqueue(
        self,
        job_id,
        *,
        request_key,
        expected_plan_revision,
        confirm_external_requests=False,
        principal="local",
        return_receipt=False,
    ):
        if not isinstance(request_key, str) or not re.fullmatch(r"[!-~]{16,128}", request_key):
            raise ServiceError(
                "INVALID_REQUEST", "재개 요청 키는 16~128자의 공백 없는 ASCII 문자열이어야 합니다."
            )
        if not isinstance(confirm_external_requests, bool):
            raise ServiceError("INVALID_REQUEST", "외부 요청 확인 값은 Boolean이어야 합니다.")
        request_fingerprint = fingerprint(
            {
                "parent": job_id,
                "plan": expected_plan_revision,
                "confirm_external_requests": confirm_external_requests,
            }
        )

        def replay_value(row):
            return (
                self.store.creation_receipt(
                    principal, f"/v1/jobs/{job_id}/resume", request_key, request_fingerprint
                )
                if return_receipt
                else row
            )

        replay = self.store.resume_replay(job_id, principal, request_key, request_fingerprint)
        if replay is not None:
            return replay_value(replay)
        try:
            plan = self.preview(job_id, principal)
        except ServiceError as exc:
            if exc.info.code == "RESUME_IN_PROGRESS":
                replay = self.store.resume_replay(
                    job_id, principal, request_key, request_fingerprint
                )
                if replay is not None:
                    return replay_value(replay)
            raise
        if plan.revision != expected_plan_revision:
            replay = self.store.resume_replay(job_id, principal, request_key, request_fingerprint)
            if replay is not None:
                return replay_value(replay)
            raise ServiceError(
                "RESUME_PLAN_CHANGED", "재개 계획이 변경됐습니다. 다시 확인해 주세요."
            )
        if plan.external_requests_required and not confirm_external_requests:
            raise ServiceError(
                "EXTERNAL_CONFIRMATION_REQUIRED",
                "추가 외부 요청 범위·과금 가능성을 먼저 확인해 주세요.",
            )
        confirmed_plan = plan.model_copy(update={"external_confirmed": confirm_external_requests})
        return self.store.enqueue_resume(
            confirmed_plan,
            principal,
            request_key,
            request_fingerprint,
            admission=self.admission.commit_resume,
            return_receipt=return_receipt,
        )

    def load(self, job) -> ResumeRuntime | None:
        if job.resume_plan_json is None:
            return None
        try:
            plan = ResumePlan.model_validate_json(job.resume_plan_json)
            if job.parent_job_id != plan.parent_job_id or job.root_job_id != plan.root_job_id:
                self.unavailable("재개 작업과 원본 계보가 일치하지 않습니다.")
            expected, payloads = self._prepare(
                plan.parent_job_id,
                job.creator_principal,
                exclude_job_id=job.job_id,
            )
            if expected.revision != plan.model_copy(update={"external_confirmed": False}).revision:
                self.unavailable("접수 후 원본·사용량·재사용 계획이 변경됐습니다.")
            if plan.external_requests_required and not plan.external_confirmed:
                self.unavailable("추가 외부 요청에 대한 확인 기록이 없습니다.")
            parent = self.store.get_job(plan.parent_job_id)
            if (
                parent.settings_snapshot_json != job.settings_snapshot_json
                or parent.settings_revision != job.settings_revision
                or parent.sha256 != job.sha256
                or parent.size_bytes != job.size_bytes
                or parent.pipeline_mode != job.pipeline_mode
                or job.duration_ms != plan.input_duration_ms
            ):
                self.unavailable("재개 작업의 실행 설정이 원본과 다릅니다.")
            return ResumeRuntime(plan, payloads)
        except ServiceError as exc:
            if exc.info.code == "RESUME_NOT_AVAILABLE":
                raise
            self.unavailable("재개에 필요한 저장 파일을 확인할 수 없습니다.")
        except (
            ValidationError,
            ValueError,
            TypeError,
            KeyError,
            OSError,
            EOFError,
            wave.Error,
        ) as exc:
            raise ServiceError(
                "RESUME_NOT_AVAILABLE", "재개 실행 정보가 없거나 손상됐습니다."
            ) from exc
