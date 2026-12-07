"""Web-worker glue for bounded, sequential CLOVA clips."""

import hashlib
import wave

from stt_service.domain.checkpoints import checkpoint, checkpoint_active, saved_audio
from stt_service.domain.clova import CLOVA_UNIT_MS, ClovaAttempt, ClovaRun
from stt_service.domain.clova_batch import plan_clips
from stt_service.domain.clova_mapping import Recognition
from stt_service.domain.clova_plan import ClovaPlan, choose_targets
from stt_service.domain.clova_receipt import ClovaReceipt
from stt_service.domain.models import ErrorInfo, ServiceError, estimated_budget_units
from stt_service.domain.results import V2_RESULT_VERSION, PipelineResult, clova_metrics
from stt_service.domain.timing import measure_clova, report_progress, timed

from .clova import render_batch_wav


class ClovaStage:
    def __init__(self, connections):
        self.connections = connections

    @timed("clova_retranscription")
    def process(self, context, baseline=None, runtime=None):
        if runtime and runtime.clova_plan:
            plan = runtime.clova_plan
            baseline = runtime.rebind(plan.baseline, context)
            runtime.notice("clova_plan", "selection", "clova_retranscription")
            windows = dict(runtime.clova_windows)
            previous = runtime.plan.clova_previous_attempts or 0
        else:
            units = estimated_budget_units(
                baseline.duration_ms, context.settings.budget_ratio, CLOVA_UNIT_MS
            )
            policy = context.settings.clova_selection_policy
            targets = choose_targets(baseline, units, policy)
            mode = context.settings.clova_transfer_mode
            plan = ClovaPlan(
                selection_policy=policy,
                transfer_mode=mode,
                clips=plan_clips(mode, [s.segment_id for s in baseline.segments], targets, ()),
                baseline=baseline,
                connection_version=context.settings.clova_connection_version,
                allowed_units=units,
                targets=targets,
            )
            windows = {}
            previous = 0
        plan.validate_settings(context.settings)
        requests = list(plan.requests())
        retry = (
            set(runtime.plan.clova_retry_units or ())
            if runtime and runtime.clova_plan
            else {unit for unit, _, _ in requests}
        )
        if (
            runtime
            and retry
            and (
                not runtime.plan.external_confirmed
                or (
                    not runtime.clova_plan and len(retry) > (runtime.plan.clova_after_requests or 0)
                )
            )
        ):
            raise ServiceError("RESUME_NOT_AVAILABLE", "확인한 CLOVA 추가 전송 범위를 초과합니다.")
        audio = runtime.normalized if runtime and runtime.normalized else saved_audio()
        if retry and (not checkpoint_active() or audio is None or self.connections is None):
            raise ServiceError(
                "STORAGE_ERROR", "CLOVA 전송에 필요한 정규화 음성과 단계 저장소가 없습니다."
            )
        prior_units = runtime.plan.clova_previous_units if runtime else None
        prior_units = previous if prior_units is None else prior_units
        retry_units = sum(clip.estimated_units for unit, clip, _ in requests if unit in retry)
        if prior_units + retry_units > plan.allowed_units:
            raise ServiceError("RESUME_NOT_AVAILABLE", "CLOVA 재전사 예산을 초과합니다.")
        if not (runtime and runtime.clova_plan):
            checkpoint("clova_plan", "selection", plan.model_dump(mode="json"))

        client, stop = None, None
        cached = [targets for unit, _, targets in requests if unit not in retry and unit in windows]
        reused = completed = len(cached)
        not_sent = sum(windows[targets[0].window_id].state == "not_sent" for targets in cached)
        failed = sum(
            any(windows[target.window_id].error for target in targets)
            for targets in cached
            if windows[targets[0].window_id].state != "not_sent"
        )

        def progress():
            report_progress(
                "clova",
                completed,
                len(requests),
                segments=len(plan.targets),
                reused=reused,
                failed=failed,
                not_sent=not_sent,
            )

        progress()
        if retry:
            try:
                client = self.connections.clova_client(str(plan.connection_version))
            except ServiceError as exc:
                stop = exc.info
        for unit, clip, targets in requests:
            if unit not in retry and unit in windows:
                stage = (
                    "clova_result" if ("clova_result", unit) in runtime.refs else "clova_attempt"
                )
                runtime.notice(stage, unit, "clova_retranscription")
                continue
            if unit not in retry:
                receipt = ClovaReceipt(
                    state="not_sent",
                    error=ErrorInfo(
                        code="CLOVA_NOT_SENT",
                        message="남은 예산으로 구간을 전송하지 못했습니다.",
                        retryable=False,
                    ),
                )
            elif stop is not None:
                receipt = ClovaReceipt(state="not_sent", error=stop)
            else:
                receipt = self._send(client, audio, targets[0], clip)
                if receipt.error and receipt.error.code in {
                    "PROVIDER_AUTH_FAILED",
                    "PROVIDER_QUOTA_EXCEEDED",
                }:
                    stop = receipt.error
            if unit in retry:
                checkpoint("clova_result", unit, receipt.model_dump(mode="json"))
            projected = list(receipt.project(clip, targets))
            for window in projected:
                windows[window.target.window_id] = window
            completed += 1
            if receipt.state == "not_sent":
                not_sent += 1
            elif any(window.error for window in projected):
                failed += 1
            progress()
        run = ClovaRun(
            connection_version=plan.connection_version,
            allowed_units=plan.allowed_units,
            previous_attempts=previous,
            previous_units=prior_units,
            selection_policy=plan.selection_policy,
            transfer_mode=plan.transfer_mode,
            windows=[windows[target.window_id] for target in plan.targets],
        )
        return self._merge(baseline, run)

    @staticmethod
    def _send(client, audio, target, planned_clip):
        try:
            clip = measure_clova("render_wav", render_batch_wav, audio, planned_clip)
        except (ServiceError, ValueError, OSError, EOFError, wave.Error):
            return ClovaReceipt(
                state="mapping_failed",
                error=ErrorInfo(
                    code="CLOVA_MAPPING_FAILED",
                    message="원본 시각과 음성 구간을 맞출 수 없습니다.",
                    retryable=False,
                ),
            )
        attempt = ClovaAttempt(target=target, audio_sha256=hashlib.sha256(clip).hexdigest())
        checkpoint("clova_attempt", target.window_id, attempt.model_dump(mode="json"))
        word_alignment = sum(p.segment_id is not None for p in planned_clip.pieces) > 1
        response = measure_clova(
            "provider_call", client.transcribe_once, clip, word_alignment=word_alignment
        )
        if response.http_status is None or (
            response.error and response.error.code in {"PROVIDER_TIMEOUT", "PROVIDER_NETWORK"}
        ):
            return ClovaReceipt.unconfirmed(attempt)
        if response.error:
            return ClovaReceipt(
                state="failed",
                attempt=attempt,
                http_status=response.http_status,
                error=response.error,
            )
        return ClovaReceipt(
            state="received",
            attempt=attempt,
            http_status=response.http_status,
            recognition=Recognition((response.text or "").strip(), response.segments),
        )

    @staticmethod
    def _merge(baseline, run):
        data = baseline.model_dump(mode="json")
        windows = {window.target.segment_id: window for window in run.windows}
        for segment in data["segments"]:
            window = windows.get(segment["segment_id"])
            if window is None or window.state == "empty":
                continue
            if window.state == "replaced":
                segment.update(
                    source="retranscribed",
                    text=window.retranscribed_text,
                    retranscribed_text=window.retranscribed_text,
                )
            else:
                segment.update(source="retranscription_failed", error=window.error.model_dump())
        partial = baseline.outcome == "partial_success" or any(
            w.state not in {"replaced", "empty"} for w in run.windows
        )
        data.update(
            schema_version=V2_RESULT_VERSION
            if baseline.transcription_v2 is not None
            else "web-result-0.6",
            outcome="partial_success" if partial else "success",
            clova=run.model_dump(mode="json"),
            metrics=clova_metrics(run, baseline.duration_ms).model_dump(),
            cost=baseline.cost.with_clova(run).model_dump(),
        )
        return PipelineResult.model_validate(data)
