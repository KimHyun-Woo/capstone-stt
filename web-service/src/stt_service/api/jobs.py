import re
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID

from asyncer import asyncify
from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import JSONResponse, Response

from stt_service.application.comparison import JobComparison, compare, job_cost_estimates
from stt_service.domain.models import JobListStatus, ServiceError

from .errors import ERROR_RESPONSES
from .schemas import (
    ClovaRunView,
    Job,
    JobAccepted,
    JobCollection,
    SegmentCollection,
    Transcript,
    V2Summary,
    V2Transcript,
)
from .uploads import upload_bound, uploaded_file

router = APIRouter(prefix="/v1/jobs", tags=["jobs"], responses=ERROR_RESPONSES)

_WINDOWS_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
_AUDIO_SUFFIX_RE = re.compile(
    r"\.(wav|flac|mp3|aac|m4a|ogg|opus|webm|mp4|wma|amr)$", re.IGNORECASE
)
_ALPHA_SUFFIX_RE = re.compile(r"\.[a-z][a-z0-9]{1,7}$", re.IGNORECASE)
_FORBIDDEN_FILENAME_RE = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]+')
_WHITESPACE_RE = re.compile(r"\s+")


def _transcript_download_name(original_filename: str | None, fallback_id: str) -> str:
    raw = (original_filename or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1].strip()
    stem = _AUDIO_SUFFIX_RE.sub("", raw)
    if stem == raw:
        stem = _ALPHA_SUFFIX_RE.sub("", raw)
    stem = _FORBIDDEN_FILENAME_RE.sub("_", stem)
    stem = _WHITESPACE_RE.sub(" ", stem).strip(" .")
    if len(stem) > 120:
        stem = stem[:120].rstrip(" .")
    if stem and stem.split(".", 1)[0].upper() in _WINDOWS_RESERVED:
        stem = f"{stem}_transcript"
    return f"{stem or fallback_id}.txt"


def _transcript_content_disposition(original_filename: str | None, fallback_id: str) -> str:
    filename = _transcript_download_name(original_filename, fallback_id)
    if filename.isascii() and not any(ch in filename for ch in '"\\;\r\n'):
        return f'attachment; filename="{filename}"'
    encoded = quote(filename, safe="")
    return f'attachment; filename="{fallback_id}.txt"; filename*=UTF-8\'\'{encoded}'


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
                        "properties": {
                            "file": {"type": "string", "format": "binary"},
                            "confirm_clova_audio": {"type": "boolean", "default": False},
                            "confirm_vertex_version": {"type": "string", "format": "uuid"},
                            "confirm_gemini_audio": {"type": "boolean", "default": False},
                            "enable_gap_slots": {"type": "boolean", "default": False},
                            "duplicate_policy": {
                                "type": "string",
                                "enum": ["reject", "create"],
                                "default": "reject",
                            },
                        },
                    }
                }
            },
        }
    },
)
async def submit_job(
    request: Request,
    idempotency_key: Annotated[
        str | None,
        Header(alias="Idempotency-Key", min_length=16, max_length=128, pattern=r"^[!-~]+$"),
    ] = None,
):
    """음성 파일 하나를 저장·검사한 뒤 ID를 반환합니다. 전사 완료를 기다리지 않습니다.

    202는 대기 작업, 201은 음성 검사에 실패한 완료 작업입니다.
    별도 stt-worker가 실행 중이어야 대기 작업이 처리됩니다. 실행 모드는 접수 설정에 따릅니다.
    """
    bound = upload_bound(request, request.app.state.config)
    if len(request.headers.getlist("idempotency-key")) > 1:
        raise ServiceError("INVALID_REQUEST", "Idempotency-Key 헤더는 하나만 지정해 주세요.")
    async with request.app.state.admission.reserve_async(
        bound, request_key=idempotency_key
    ) as lease:
        async with uploaded_file(
            request, request.app.state.config, lease, include_options=True
        ) as submission:
            receipt = await asyncify(request.app.state.jobs.accept)(
                submission.file.file,
                submission.file.filename,
                lease,
                duplicate_policy=submission.duplicate_policy,
                confirm_clova_audio=submission.confirm_clova_audio,
                confirm_vertex_version=submission.confirm_vertex_version,
                confirm_gemini_audio=submission.confirm_gemini_audio,
                enable_gap_slots=submission.enable_gap_slots,
            )
    return JSONResponse(
        status_code=receipt.status_code,
        headers={
            "Location": receipt.body["status_url"],
            **({"Idempotency-Replayed": "true"} if receipt.replayed else {}),
        },
        content=receipt.body,
    )


@router.get("", summary="최근 작업 목록")
def list_jobs(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    q: Annotated[str, Query(max_length=255, description="파일명 부분 검색")] = "",
    status: Annotated[JobListStatus | None, Query(description="작업 상태 또는 완료 결과")] = None,
    locate: Annotated[UUID | None, Query(description="필터 내 지정 작업이 있는 페이지 조회")] = None,
) -> JobCollection:
    rows, total, overall_total, offset = request.app.state.store.job_page(
        limit, offset, query=q.strip(), status=status, locate=str(locate) if locate else None
    )
    positions = request.app.state.store.queue_positions()
    costs = job_cost_estimates(request.app.state.results, rows)
    return JobCollection(
        items=[
            Job.from_row(row, positions.get(row.job_id), estimated_cost=costs.get(row.job_id))
            for row in rows
        ],
        limit=limit,
        offset=offset,
        total=total,
        overall_total=overall_total,
    )


@router.get("/{job_id}", summary="작업 상태·완료 결과 조회")
def get_job(request: Request, job_id: UUID) -> Job:
    row = request.app.state.store.get_job(str(job_id))
    costs = job_cost_estimates(request.app.state.results, [row])
    return Job.from_row(
        row,
        request.app.state.store.queue_positions().get(str(job_id)),
        estimated_cost=costs.get(row.job_id),
    )


@router.post("/{job_id}/cancel", summary="대기 작업 취소")
def cancel_job(request: Request, job_id: UUID) -> Job:
    return Job.from_row(request.app.state.store.cancel(str(job_id)))


@router.get(
    "/{job_id}/transcript",
    response_model=Transcript,
    summary="최종 전사문 조회·TXT 저장",
    description="성공·부분 성공 결과를 조회합니다. 대기/처리 중·취소·전체 실패는 409입니다. format=txt는 UTF-8, BOM 없는 파일을 반환합니다.",
    responses={200: {"content": {"text/plain": {"schema": {"type": "string"}}}}},
)
def get_transcript(
    request: Request, job_id: UUID, format: Annotated[Literal["json", "txt"], Query()] = "json"
) -> Transcript | Response:
    result = request.app.state.results.load(str(job_id))
    if format == "txt":
        row = request.app.state.store.get_job(str(job_id))
        return Response(
            content=result.text.encode("utf-8"),
            media_type="text/plain; charset=utf-8",
            headers={
                "Content-Disposition": _transcript_content_disposition(
                    row.original_filename, str(job_id)
                )
            },
        )
    return Transcript(
        job_id=job_id,
        pipeline_mode=result.pipeline_mode,
        outcome=result.outcome,
        text=result.text,
        audio_review_mode=result.audio_review.profile.mode if result.audio_review else None,
    )


@router.get("/{job_id}/segments", summary="구간별 원문·최종문·처리 출처 조회")
def get_segments(request: Request, job_id: UUID) -> SegmentCollection:
    result = request.app.state.results.load(str(job_id))
    document = result.transcription_v2
    return SegmentCollection(
        job_id=job_id,
        pipeline_mode=result.pipeline_mode,
        segments=result.segments,
        audio_review_mode=result.audio_review.profile.mode if result.audio_review else None,
        audio_review_error=result.audio_review.error if result.audio_review else None,
        review_slots=result.audio_review.alignment.slots if result.audio_review and result.audio_review.alignment is not None else None,
        llm=result.llm,
        clova=ClovaRunView.from_run(result.clova) if result.clova else None,
        quality=result.quality,
        v2_summary=V2Summary(
            vad_region_count=len(document.vad_regions),
            word_count=sum(len(segment.words) for segment in document.segments),
        )
        if document is not None
        else None,
        warnings=result.warnings,
    )


@router.get("/{job_id}/transcription-v2", summary="v2 원본 구조의 단어·토큰·VAD 조회")
def get_v2_transcription(request: Request, job_id: UUID) -> V2Transcript:
    result = request.app.state.results.load(str(job_id))
    if result.transcription_v2 is None:
        raise ServiceError("V2_DATA_UNAVAILABLE", "이 작업에는 v2 전사 데이터가 없습니다.")
    return V2Transcript(
        job_id=job_id,
        producer=result.producer,
        transcription=result.transcription_v2,
    )


@router.get("/{job_id}/comparison", summary="작업별 예상 외부 API 비용과 문자 오류율 비교")
def get_comparison(request: Request, job_id: UUID) -> JobComparison:
    return compare(request.app.state.results, str(job_id))
