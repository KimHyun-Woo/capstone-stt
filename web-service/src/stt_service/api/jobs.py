from typing import Annotated, Literal
from uuid import UUID

from asyncer import asyncify
from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse, Response

from stt_service.domain.models import ErrorInfo

from .errors import ERROR_RESPONSES
from .schemas import Job, JobAccepted, JobCollection, SegmentCollection, Transcript
from .uploads import uploaded_file

router = APIRouter(prefix="/v1/jobs", tags=["jobs"], responses=ERROR_RESPONSES)


@router.post(
    "",
    response_model=JobAccepted,
    summary="음성 파일 접수",
    status_code=202,
    responses={201: {"model": JobAccepted, "description": "음성 검사 실패 작업을 저장함"}},
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": ["file"],
                        "properties": {"file": {"type": "string", "format": "binary"}},
                    }
                }
            },
        }
    },
)
async def submit_job(request: Request):
    """음성 파일 하나를 저장·검사한 뒤 ID를 반환합니다. 전사 완료를 기다리지 않습니다.

    202는 대기 작업, 201은 음성 검사에 실패한 완료 작업입니다.
    별도 stt-worker가 실행 중이어야 대기 작업이 처리됩니다. 실행 모드는 접수 설정에 따릅니다.
    """
    async with uploaded_file(request, request.app.state.config) as file:
        row = await asyncify(request.app.state.jobs.submit)(file.file, file.filename)
    accepted = JobAccepted(
        job_id=row.job_id,
        status=row.status,
        outcome=row.outcome,
        pipeline_mode=row.pipeline_mode,
        status_url=f"/v1/jobs/{row.job_id}",
        error=ErrorInfo.model_validate_json(row.error_json) if row.error_json else None,
    )
    return JSONResponse(
        status_code=201 if row.outcome == "failure" else 202,
        headers={"Location": accepted.status_url},
        content=accepted.model_dump(mode="json"),
    )


@router.get("", summary="최근 작업 목록")
def list_jobs(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> JobCollection:
    rows = request.app.state.store.list_jobs(limit, offset)
    return JobCollection(items=[Job.from_row(row) for row in rows], limit=limit, offset=offset)


@router.get("/{job_id}", summary="작업 상태·완료 결과 조회")
def get_job(request: Request, job_id: UUID) -> Job:
    return Job.from_row(request.app.state.store.get_job(str(job_id)))


@router.get(
    "/{job_id}/transcript",
    response_model=Transcript,
    summary="최종 전사문 조회·TXT 저장",
    description="성공·부분 성공 결과를 조회합니다. 대기/처리 중과 전체 실패는 409입니다. format=txt는 UTF-8, BOM 없는 파일을 반환합니다.",
    responses={200: {"content": {"text/plain": {"schema": {"type": "string"}}}}},
)
def get_transcript(
    request: Request, job_id: UUID, format: Annotated[Literal["json", "txt"], Query()] = "json"
) -> Transcript | Response:
    result = request.app.state.results.load(str(job_id))
    if format == "txt":
        return Response(
            content=result.text.encode("utf-8"),
            media_type="text/plain; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{job_id}.{result.pipeline_mode}.txt"'
            },
        )
    return Transcript(
        job_id=job_id, pipeline_mode=result.pipeline_mode, outcome=result.outcome, text=result.text
    )


@router.get("/{job_id}/segments", summary="구간별 원문·최종문·처리 출처 조회")
def get_segments(request: Request, job_id: UUID) -> SegmentCollection:
    result = request.app.state.results.load(str(job_id))
    return SegmentCollection(
        job_id=job_id, pipeline_mode=result.pipeline_mode, segments=result.segments, llm=result.llm
    )
