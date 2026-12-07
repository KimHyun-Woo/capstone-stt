from datetime import datetime, timezone

from fastapi import APIRouter, Request

from stt_service.adapters.worker_lock import worker_is_locked

from .schemas import Health

router = APIRouter(tags=["health"])


@router.get("/healthz")
def health(request: Request) -> Health:
    _, settings = request.app.state.store.settings()
    report = Health(
        pipeline_mode=settings.pipeline_mode,
        llm_provider=settings.llm_provider,
        audio_review_provider=settings.audio_review_provider,
        cloud_stt_provider=settings.cloud_stt_provider,
        budget_ratio=settings.budget_ratio,
    )
    runtime = request.app.state.store.worker_runtime()
    if runtime is None:
        return report
    age = (
        datetime.now(timezone.utc) - datetime.fromisoformat(runtime.last_seen_at)
    ).total_seconds()
    available = (
        runtime.online and 0 <= age <= 5 and worker_is_locked(request.app.state.config.data_dir)
    )
    report.worker_available = available
    report.worker_last_seen_at = runtime.last_seen_at
    return report
