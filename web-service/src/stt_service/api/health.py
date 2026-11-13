from datetime import datetime, timezone

from fastapi import APIRouter, Request

from stt_service.adapters.worker_lock import worker_is_locked

from .schemas import Health

router = APIRouter(tags=["health"])


@router.get("/healthz")
def health(request: Request) -> Health:
    mode = request.app.state.store.settings()[1].pipeline_mode
    runtime = request.app.state.store.worker_runtime()
    if runtime is None:
        return Health(pipeline_mode=mode)
    age = (
        datetime.now(timezone.utc) - datetime.fromisoformat(runtime.last_seen_at)
    ).total_seconds()
    available = (
        runtime.online and 0 <= age <= 5 and worker_is_locked(request.app.state.config.data_dir)
    )
    return Health(
        pipeline_mode=mode, worker_available=available, worker_last_seen_at=runtime.last_seen_at
    )
