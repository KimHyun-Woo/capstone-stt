"""Verified manual resume plans, admission and immutable request receipts."""

import hashlib
import json
import re
import wave

from pydantic import ValidationError

from stt_service.adapters.admission import AdmissionControl
from stt_service.adapters.engines.long90_vertex import AudioPlan
from stt_service.application.connections import ProviderConnections
from stt_service.domain.clova import CLOVA_UNIT_MS, ClovaAttempt, ClovaWindow
from stt_service.domain.clova_plan import ClovaPlan
from stt_service.domain.clova_receipt import ClovaReceipt, read_clova_result
from stt_service.domain.llm import build_batches
from stt_service.domain.models import ExecutionSettings, ServiceError, estimated_budget_units
from stt_service.domain.results import Cost, PipelineResult
from stt_service.domain.resume import (
    CheckpointRef,
    ResumePlan,
    ResumeRuntime,
    fingerprint,
    llm_inputs,
    read_risk_batch,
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
                    result.pipeline_mode != "local"
                    or result.llm is not None
                    or result.audio_review is not None
                    or result.warnings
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

    def _clova_prepare(self, state, settings, candidates, include, selection, normalized, remap):
        if not normalized:
            self.unavailable("재전사에 재사용할 정규화 음성이 없습니다.")
        plan = ClovaPlan.model_validate(include(selection))
        if str(plan.baseline.job_id) != selection.job_id:
            self.unavailable("저장한 CLOVA 구간과 전사 작업이 일치하지 않습니다.")
        plan.validate_settings(settings)
        include(normalized)
        groups = {unit: (clip, members) for unit, clip, members in plan.requests()}

        def units(unit):
            return groups[unit][0].estimated_units

        attempts, latest = {}, {}
        for row in candidates:
            if row.stage not in {"clova_attempt", "clova_result"}:
                continue
            ref = CheckpointRef.model_validate(row.model_dump())
            value = self._payload(ref, state)
            if row.stage == "clova_attempt":
                entry = ClovaAttempt.model_validate(value)
                attempts[(ref.job_id, ref.unit_id)] = entry
            else:
                entry = read_clova_result(value)
                if (
                    isinstance(entry, ClovaWindow) and entry.reused
                ) or entry.attempt != attempts.get((ref.job_id, ref.unit_id)):
                    self.unavailable("CLOVA 응답과 전송 기록이 일치하지 않습니다.")
            group = groups.get(ref.unit_id)
            target = (
                (entry.attempt.target if entry.attempt else None)
                if isinstance(entry, ClovaReceipt)
                else entry.target
            )
            if (
                group is None
                or (target is not None and target != group[1][0])
                or (isinstance(entry, ClovaWindow) and len(group[1]) != 1)
            ):
                self.unavailable("CLOVA 전송 창과 원본 구간이 일치하지 않습니다.")
            # Candidates start at the parent and go toward the root. For a single
            # job, its confirmed result supersedes its prepared attempt.
            existing = latest.get(ref.unit_id)
            if existing is None or existing[0].job_id == ref.job_id:
                latest[ref.unit_id] = (ref, entry, value)
        prior_units = sum(units(unit) for _, unit in attempts)
        remaining = plan.allowed_units - prior_units
        if remaining < 0:
            self.unavailable("CLOVA 계보의 과금 예약이 예산을 넘었습니다.")
        retry = []
        for unit in groups:
            saved = latest.get(unit)
            eligible = saved is None
            if saved:
                ref, entry, value = saved
                eligible = isinstance(entry, (ClovaWindow, ClovaReceipt)) and (
                    entry.state == "not_sent" or (entry.state == "failed" and entry.error.retryable)
                )
                if not eligible or remaining < units(unit):
                    include(ref, value)
            if eligible and remaining >= units(unit):
                retry.append(unit)
                remaining -= units(unit)
        if any(unit not in latest and unit not in retry for unit in groups):
            # A crashed job can have unstarted windows after consuming the budget.
            # Reconstruct them as not sent when assembling the new result.
            if state["chain"][0].outcome != "failure":
                self.unavailable("저장된 CLOVA 처리 결과가 누락됐습니다.")
        if not retry and not remap and state["chain"][0].outcome != "failure":
            self.unavailable("남은 예산에서 다시 전송할 수 있는 CLOVA 구간이 없습니다.")
        if retry:
            self.connections.clova_client(settings.clova_connection_version)
        return plan.baseline.local_engine.source_duration_ms, retry, len(attempts), prior_units

    def _audio_prepare(
        self,
        settings,
        stage,
        history,
        state,
        exclude_job_id,
        baseline,
        normalized,
        latest,
        include,
        payloads,
    ):
        profile = settings.audio_review_profile
        if (
            not settings.gemini_audio_confirmed
            or not profile
            or history > profile.max_external_requests
        ):
            self.unavailable("원본의 Vertex 음성 전송 동의 또는 요청 한도를 확인할 수 없습니다.")
        evidence = {}
        for ancestor in state["lineage"]:
            if ancestor.job_id == exclude_job_id or not ancestor.cost_json:
                continue
            usage = Cost.model_validate_json(ancestor.cost_json).llm_usage
            if usage:
                if usage.model != profile.model or any(
                    r.attempt != n or not r.unit_id or not r.request_sha256
                    for n, r in enumerate(usage.requests, 1)
                ):
                    self.unavailable("이전 Vertex 음성 전송 기록이 작업 설정과 일치하지 않습니다.")
                evidence.update({(ancestor.job_id, a.attempt): a for a in usage.requests})
        previous_hedges = sum(a.hedge for a in evidence.values())
        if previous_hedges > profile.max_hedge_calls:
            self.unavailable("원본 계보의 중복 요청 한도가 초과되었습니다.")
        unknown_attempts = sum(a.http_status is None for a in evidence.values())
        if stage == "result_save":
            return 0, None, unknown_attempts, previous_hedges
        remaining = profile.max_external_requests - history
        if baseline is not None:
            layout = AudioPlan(
                payloads["normalized_audio", "audio"],
                baseline.transcription_v2,
                profile,
                settings.enable_gap_slots,
                normalized.sha256,
            )
            plan_ref = latest.get(("audio_plan", "chunks"))
            if plan_ref and include(plan_ref) != layout.manifest:
                self.unavailable("음성 검수 계획의 요청·문맥이 원본과 일치하지 않습니다.")
            for (kind, unit), ref in latest.items():
                if kind not in {"audio_split", "audio_piece"}:
                    continue
                if not plan_ref:
                    self.unavailable("저장 결과에 대응하는 음성 검수 계획이 없습니다.")
                value = include(ref)
                layout.verify(kind, unit, value)
                entry = evidence.get((ref.job_id, value["attempt"]))
                if (
                    not entry
                    or entry.unit_id != unit
                    or entry.request_sha256 != value["request_sha256"]
                    or entry.state == "prepared"
                    or (
                        kind == "audio_piece"
                        and (
                            entry.state != "response_received"
                            or not 200 <= (entry.http_status or 0) < 300
                        )
                    )
                ):
                    self.unavailable("저장된 음성 응답과 전송 기록이 일치하지 않습니다.")
            frontier = layout.frontier(payloads)
            active_units = {p.unit for p in frontier}
            if any(k == "audio_piece" and u not in active_units for k, u in payloads):
                self.unavailable("음성 응답의 분할 단위가 계획과 다릅니다.")
            pending = [p for p in frontier if ("audio_piece", p.unit) not in payloads]
            missing = min(
                remaining,
                layout.max_attempts(pending)
                + min(
                    sum(p.half is None for p in pending), profile.max_hedge_calls - previous_hedges
                ),
            )
            pending_audio = [
                dict(unit_id=p.unit, start_ms=p.start_ms, end_ms=p.end_ms) for p in pending
            ]
        else:
            missing = remaining
            pending_audio = [
                dict(
                    unit_id="after_transcription",
                    start_ms=0,
                    end_ms=json.loads(normalized.manifest_json)["metadata"]["duration_ms"],
                )
            ]
        if not missing and state["chain"][0].outcome != "failure":
            self.unavailable("남은 호출 한도에서 다시 검수할 음성 구간이 없습니다.")
        if missing:
            self.connections.resolve_vertex(settings.vertex_connection_version)
        return missing, pending_audio, unknown_attempts, previous_hedges

    def _prepare(self, job_id, principal="local", *, exclude_job_id=None):
        try:
            state = self.store.resume_state(job_id, principal)
            parent = state["chain"][0]
            if parent.status != "completed" or parent.outcome not in {"failure", "partial_success"}:
                self.unavailable("실패로 종료된 작업만 재개할 수 있습니다.")
            remap = False
            if (
                parent.outcome == "partial_success"
                and parent.pipeline_mode == "local"
                and not json.loads(parent.warnings_json or "[]")
            ):
                saved = self.store.file(parent.job_id, "result_json")
                result = PipelineResult.model_validate_json(self.files.read_verified(saved))
                if result.clova:
                    remap = any(
                        w.state == "mapping_failed" and w.attempt is not None
                        for w in result.clova.windows
                    )
                if result.clova is None and result.llm and result.llm.position_filter:
                    label = "Gemini" if result.llm.provider == "vertex_gemini" else "LLM"
                    self.unavailable(
                        f"잘못된 {label} 위치만 제외한 작업에는 재개할 단계가 없습니다."
                    )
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
            live = settings.audio_review_provider == "vertex_gemini_live"
            if settings.cloud_stt_provider == "clova" or live:
                chain_ids = {row.job_id for row in state["chain"]}
                if any(
                    row.job_id not in chain_ids and row.job_id != exclude_job_id
                    for row in state["lineage"]
                ):
                    self.unavailable(
                        "외부 음성 전송 재개는 계보의 가장 최근 작업에서 진행해 주세요."
                    )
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

            def include(ref, verified=None):
                payloads[(ref.stage, ref.unit_id)] = (
                    self._payload(ref, state) if verified is None else verified
                )
                chosen.append(ref)
                return payloads[(ref.stage, ref.unit_id)]

            final = latest.get(("final_candidate", "result"))
            baseline = latest.get(("local_baseline", "transcript"))
            normalized = latest.get(("normalized_audio", "audio"))
            v2_output = latest.get(("v2_output", "transcript"))
            missing = 0
            history = self._history(state, exclude_job_id)
            retry, clova_history, clova_after = None, None, None
            prior_units = None
            pending_audio = unknown_attempts = None
            previous_hedges = 0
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
            elif settings.cloud_stt_provider == "clova" and (
                selection := latest.get(("clova_plan", "selection"))
            ):
                duration, retry, clova_history, prior_units = self._clova_prepare(
                    state, settings, candidates, include, selection, normalized, remap
                )
                missing = len(retry)
                history = clova_history
                stage = "clova_retranscription"
            elif settings.pipeline_mode == "local" and baseline:
                result = PipelineResult.model_validate(include(baseline))
                stage = (
                    "llm_risk"
                    if settings.llm_provider != "none"
                    else "clova_selection"
                    if settings.cloud_stt_provider == "clova"
                    else "result_save"
                )
                duration = result.local_engine.source_duration_ms
                if settings.audio_review_provider != "none":
                    if normalized is None:
                        self.unavailable("음성 검수 재개에 필요한 정규화 음성이 없습니다.")
                    include(normalized)
                    stage = "audio_review"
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
                        read_risk_batch(
                            include(ref), provider, transcript_id, batch, config.fingerprint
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
            if settings.cloud_stt_provider == "clova" and stage in {
                "local_transcription",
                "llm_risk",
                "clova_selection",
            }:
                if normalized is None:
                    self.unavailable("CLOVA 재개에 필요한 정규화 음성이 없습니다.")
                if ("normalized_audio", "audio") not in payloads:
                    include(normalized)
                normalized_ms = json.loads(normalized.manifest_json)["metadata"]["duration_ms"]
                clova_after = estimated_budget_units(
                    normalized_ms, settings.budget_ratio, CLOVA_UNIT_MS
                )
                if clova_after:
                    if not settings.clova_audio_confirmed:
                        self.unavailable("원본 작업에 CLOVA 음성 전송 동의가 없습니다.")
                    self.connections.clova_client(settings.clova_connection_version)
            vertex = settings.llm_provider == "vertex_gemini" and stage in {
                "llm_risk",
                "local_transcription",
            }
            if (
                settings.audio_review_provider == "vertex_gemini"
                and stage != "result_save"
                and (
                    self.config.audio_reviewer is None
                    or self.config.audio_reviewer.profile != settings.audio_review_profile
                )
            ):
                self.unavailable("접수 당시 음성 검수 설정을 사용할 수 없습니다.")
            if live:
                missing, pending_audio, unknown_attempts, previous_hedges = self._audio_prepare(
                    settings,
                    stage,
                    history,
                    state,
                    exclude_job_id,
                    result if stage == "audio_review" else None,
                    normalized,
                    latest,
                    include,
                    payloads,
                )
            external = vertex or stage == "clova_retranscription" or live
            if vertex and history + missing > self.llm_profile(settings).max_requests_per_job:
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
                external_requests_required=(external and missing > 0) or bool(clova_after),
                max_external_requests=missing if external else 0,
                pending_audio=pending_audio,
                unknown_audio_attempts=unknown_attempts,
                previous_audio_hedges=previous_hedges,
                clova_retry_units=retry,
                clova_previous_attempts=clova_history,
                clova_previous_units=prior_units if prior_units != clova_history else None,
                clova_after_requests=clova_after,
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
        audio_ms = None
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
        elif plan.from_stage == "clova_retranscription":
            selection = ClovaPlan.model_validate(payloads[("clova_plan", "selection")])
            retry = set(plan.clova_retry_units)
            audio_ms = 0
            for unit, clip, targets in selection.requests():
                if unit in retry:
                    execute.append(dict(stage="clova_retranscription", unit_id=unit))
                    segments.update(t.segment_id for t in targets)
                    audio_ms += clip.duration_ms
                else:
                    receipt = payloads.get(("clova_result", unit), {})
                    if (
                        receipt.get("version") == "clova-receipt-v1"
                        and receipt.get("state") == "received"
                    ):
                        execute.append(dict(stage="clova_mapping", unit_id=unit))
        if plan.clova_after_requests:
            execute.append(dict(stage="clova_retranscription", unit_id="after_selection"))
            audio_ms = plan.clova_after_requests * CLOVA_UNIT_MS
        if settings.audio_review_provider != "none" and plan.from_stage in {
            "local_transcription",
            "audio_review",
        }:
            if plan.pending_audio is None:
                execute.append(dict(stage="audio_review", unit_id="transcript"))
            else:
                execute.extend(
                    dict(stage="audio_review", unit_id=p.unit_id) for p in plan.pending_audio
                )
                audio_ms = (
                    round(sum(p.end_ms - p.start_ms for p in plan.pending_audio))
                    if plan.external_requests_required
                    else 0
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
            external_audio_ms=audio_ms,
            enable_gap_slots=settings.enable_gap_slots if settings.audio_review_profile else None,
            pending_audio=plan.pending_audio,
            unknown_audio_attempts=plan.unknown_audio_attempts,
            clova_after_requests=plan.clova_after_requests,
            external_scope=(
                "남은 구간의 음성·Whisper 초안·앞뒤 문맥을 Vertex Gemini로 전송"
                if plan.pending_audio is not None
                else "이후 선택된 구간의 원본 음성을 CLOVA Speech로 전송"
                if plan.clova_after_requests
                else "선택 구간의 원본 음성을 CLOVA Speech로 재전송"
                if plan.from_stage == "clova_retranscription"
                else "실패·미실행 배치의 전사 텍스트와 앞뒤 문맥"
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
