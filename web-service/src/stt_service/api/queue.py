from fastapi import APIRouter, Request

from .errors import ERROR_RESPONSES
from .schemas import QueueStatus

router = APIRouter(prefix="/v1/queue", tags=["queue"], responses=ERROR_RESPONSES)


@router.get("", summary="접수·대기·실행 현황과 서버 자원 제한")
def queue_status(request: Request) -> QueueStatus:
    return QueueStatus(**request.app.state.admission.status())
