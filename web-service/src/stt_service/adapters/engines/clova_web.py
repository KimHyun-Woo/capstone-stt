"""Web-worker glue for bounded, sequential CLOVA clips."""

import hashlib
import wave

from stt_service.domain.checkpoints import checkpoint, checkpoint_active, saved_audio
from stt_service.domain.clova import CLOVA_UNIT_MS, ClovaAttempt, ClovaRun, ClovaWindow
from stt_service.domain.clova_plan import ClovaPlan, choose_targets, unconfirmed_window
from stt_service.domain.models import ErrorInfo, ServiceError, estimated_budget_units
from stt_service.domain.results import V2_RESULT_VERSION, PipelineResult, clova_metrics
from stt_service.domain.timing import timed

from .clova import cut_wav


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
            retry = set(runtime.plan.clova_retry_units or ())
            previous = runtime.plan.clova_previous_attempts or 0
        else:
            units = estimated_budget_units(
                baseline.duration_ms, context.settings.budget_ratio, CLOVA_UNIT_MS
            )
            plan = ClovaPlan(
                baseline=baseline,
                connection_version=context.settings.clova_connection_version,
                allowed_units=units,
                targets=choose_targets(baseline, units),
            )
            windows = {}
            retry = {target.window_id for target in plan.targets}
            previous = 0
        plan.validate_settings(context.settings)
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
        if previous + len(retry) > plan.allowed_units:
            raise ServiceError("RESUME_NOT_AVAILABLE", "CLOVA 재전사 예산을 초과합니다.")
        if not (runtime and runtime.clova_plan):
            checkpoint("clova_plan", "selection", plan.model_dump(mode="json"))

        client, stop = None, None
        if retry:
            try:
                client = self.connections.clova_client(str(plan.connection_version))
            except ServiceError as exc:
                stop = exc.info
        for target in plan.targets:
            unit = target.window_id
            if unit not in retry:
                if unit in windows:
                    stage = (
                        "clova_result"
                        if ("clova_result", unit) in runtime.refs
                        else "clova_attempt"
                    )
                    runtime.notice(stage, unit, "clova_retranscription")
                else:
                    windows[unit] = ClovaWindow(
                        target=target,
                        state="not_sent",
                        error=ErrorInfo(
                            code="CLOVA_NOT_SENT",
                            message="남은 예산으로 구간을 전송하지 못했습니다.",
                            retryable=False,
                        ),
                    )
                continue
            if stop is not None:
                result = ClovaWindow(target=target, state="not_sent", error=stop)
            else:
                result = self._send(client, audio, target)
                if result.error and result.error.code in {
                    "PROVIDER_AUTH_FAILED",
                    "PROVIDER_QUOTA_EXCEEDED",
                }:
                    stop = result.error
            checkpoint("clova_result", unit, result.model_dump(mode="json"))
            windows[unit] = result
        run = ClovaRun(
            connection_version=plan.connection_version,
            allowed_units=plan.allowed_units,
            previous_attempts=previous,
            windows=[windows[target.window_id] for target in plan.targets],
        )
        return self._merge(baseline, run)

    @staticmethod
    def _send(client, audio, target):
        try:
            clip = cut_wav(audio, target.start_ms, target.end_ms, strict_bounds=True)
        except (ServiceError, ValueError, OSError, EOFError, wave.Error):
            return ClovaWindow(
                target=target,
                state="mapping_failed",
                error=ErrorInfo(
                    code="CLOVA_MAPPING_FAILED",
                    message="원본 시각과 음성 구간을 맞출 수 없습니다.",
                    retryable=False,
                ),
            )
        attempt = ClovaAttempt(target=target, audio_sha256=hashlib.sha256(clip).hexdigest())
        checkpoint("clova_attempt", target.window_id, attempt.model_dump(mode="json"))
        response = client.transcribe_once(clip)
        if response.http_status is None or (
            response.error and response.error.code in {"PROVIDER_TIMEOUT", "PROVIDER_NETWORK"}
        ):
            return unconfirmed_window(attempt)
        if response.error:
            return ClovaWindow(
                target=target,
                state="failed",
                attempt=attempt,
                http_status=response.http_status,
                error=response.error,
            )
        text = (response.text or "").strip()
        return ClovaWindow(
            target=target,
            state="replaced" if text else "empty",
            attempt=attempt,
            http_status=response.http_status,
            retranscribed_text=text or None,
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
