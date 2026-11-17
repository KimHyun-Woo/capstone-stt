from typing import Annotated
from uuid import UUID

from asyncer import asyncify
from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse

from stt_service.domain.models import ServiceError

from .errors import ERROR_RESPONSES
from .schemas import JobAccepted, ResumePreview, ResumeRequest

router = APIRouter(prefix="/v1/jobs", tags=["jobs"], responses=ERROR_RESPONSES)


@router.get("/{job_id}/resume-plan", summary="검증된 재개 계획·추가 외부 요청 범위 확인")
def preview(request: Request, job_id: UUID) -> ResumePreview:
    return ResumePreview(**request.app.state.resumer.describe(str(job_id)))


@router.post(
    "/{job_id}/resume",
    response_model=JobAccepted,
    status_code=202,
    summary="확인한 실패 지점부터 새 작업으로 재개",
)
async def enqueue(
    request: Request,
    job_id: UUID,
    payload: ResumeRequest,
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=16, max_length=128, pattern=r"^[!-~]+$")
    ],
):
    if len(request.headers.getlist("idempotency-key")) != 1:
        raise ServiceError("INVALID_REQUEST", "Idempotency-Key 헤더는 하나만 지정해 주세요.")
    receipt = await asyncify(request.app.state.resumer.accept)(
        str(job_id), request_key=idempotency_key, **payload.model_dump()
    )
    return JSONResponse(
        status_code=receipt.status_code,
        content=receipt.body,
        headers={
            "Location": receipt.body["status_url"],
            **({"Idempotency-Replayed": "true"} if receipt.replayed else {}),
        },
    )
