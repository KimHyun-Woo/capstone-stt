from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException

from stt_service.domain.models import ErrorInfo, ServiceError

STATUS_BY_CODE = {
    "INVALID_MULTIPART": 400,
    "UPLOAD_TOO_LARGE": 413,
    "INVALID_REQUEST": 422,
    "JOB_NOT_FOUND": 404,
    "LIBRARY_CHANGED": 409,
    "RESULT_NOT_READY": 409,
    "V2_DATA_UNAVAILABLE": 409,
    "JOB_FAILED": 409,
    "JOB_CANCELLED": 409,
    "JOB_NOT_CANCELLABLE": 409,
    "UPLOAD_TIMEOUT": 408,
    "QUEUE_FULL": 503,
    "REQUEST_LIMIT_EXCEEDED": 429,
    "STORAGE_CAPACITY_EXCEEDED": 503,
    "IDEMPOTENCY_CONFLICT": 409,
    "REQUEST_IN_PROGRESS": 409,
    "DUPLICATE_FILE": 409,
    "RESUME_NOT_AVAILABLE": 409,
    "RESUME_IN_PROGRESS": 409,
    "RESUME_PLAN_CHANGED": 409,
    "EXTERNAL_CONFIRMATION_REQUIRED": 409,
    "ADMIN_SESSION_REQUIRED": 403,
    "CONNECTION_NOT_FOUND": 404,
    "CONNECTION_IN_USE": 409,
    "CREDENTIAL_UNAVAILABLE": 503,
    "SETTINGS_CONFLICT": 409,
    "MEDIA_TOOL_UNAVAILABLE": 503,
    "ENGINE_UNAVAILABLE": 503,
    "LLM_UNAVAILABLE": 503,
    "CLOVA_UNAVAILABLE": 503,
    "EXCHANGE_RATE_UNAVAILABLE": 503,
    "STORAGE_ERROR": 500,
    "INTERNAL_ERROR": 500,
}


class ErrorResponse(BaseModel):
    error: ErrorInfo
    existing_job_id: UUID | None = None
    status_url: str | None = None


def error_response(
    code: str,
    message: str,
    retryable: bool = False,
    status_code: int | None = None,
    *,
    existing_job_id=None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code or STATUS_BY_CODE.get(code, 500),
        content=ErrorResponse(
            error=ErrorInfo(code=code, message=message, retryable=retryable),
            existing_job_id=existing_job_id,
            status_url=f"/v1/jobs/{existing_job_id}" if existing_job_id else None,
        ).model_dump(mode="json", exclude_none=True),
        headers={"Retry-After": "2"}
        if code
        in {
            "QUEUE_FULL",
            "REQUEST_LIMIT_EXCEEDED",
            "STORAGE_CAPACITY_EXCEEDED",
            "REQUEST_IN_PROGRESS",
        }
        else None,
    )


ERROR_RESPONSES = {
    status: {"model": ErrorResponse}
    for status in (400, 403, 404, 408, 409, 413, 422, 429, 500, 503)
}


def install_handlers(app: FastAPI) -> None:
    @app.exception_handler(ServiceError)
    async def service_error(_request: Request, exc: ServiceError):
        return error_response(
            exc.info.code, exc.info.message, exc.info.retryable, existing_job_id=exc.existing_job_id
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, _exc: RequestValidationError):
        return error_response("INVALID_REQUEST", "요청 값·UUID·JSON 형식을 확인해 주세요.")

    @app.exception_handler(SQLAlchemyError)
    @app.exception_handler(OSError)
    async def storage_error(_request: Request, _exc: Exception):
        return error_response("STORAGE_ERROR", "저장소 처리에 실패했습니다.")

    @app.exception_handler(HTTPException)
    async def http_error(_request: Request, exc: HTTPException):
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": "INVALID_REQUEST",
                    "message": "요청한 경로·방식을 확인해 주세요.",
                    "retryable": False,
                }
            },
        )

    @app.exception_handler(Exception)
    async def internal_error(_request: Request, _exc: Exception):
        return error_response("INTERNAL_ERROR", "서버 내부 오류가 발생했습니다.")
