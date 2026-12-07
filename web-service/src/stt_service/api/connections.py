"""Loopback admin session + CSRF, bounded write-only credential input."""

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID

from asyncer import asyncify
from fastapi import APIRouter, Depends, Request, Response
from pydantic import ValidationError
from sqlmodel import Session, select, text

from stt_service.adapters.db.models import AdminSessionRow
from stt_service.domain.connections import ConnectionWrite, ProbeConsent, Provider, VersionAction
from stt_service.domain.models import ServiceError, utc_timestamp

from .errors import ERROR_RESPONSES

router = APIRouter(prefix="/v1/admin/connections", tags=["connections"], responses=ERROR_RESPONSES)
COOKIE = "stt_connection_admin"


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def admin(request: Request):
    cookie, csrf = request.cookies.get(COOKIE, ""), request.headers.get("x-stt-csrf", "")
    with Session(request.app.state.store.engine) as session:
        row = session.get(AdminSessionRow, digest(cookie))
        if (
            row is None
            or row.expires_at <= utc_timestamp(datetime.now(timezone.utc))
            or not secrets.compare_digest(row.csrf_hash, digest(csrf))
        ):
            raise ServiceError(
                "ADMIN_SESSION_REQUIRED",
                "관리 세션이 만료됐습니다. 연결 설정을 다시 불러와 주세요.",
            )
    if request.method not in {"GET", "HEAD"} and request.headers.get("origin") != str(
        request.base_url
    ).rstrip("/"):
        raise ServiceError("ADMIN_SESSION_REQUIRED", "같은 서버의 관리 화면에서 요청해 주세요.")


Admin = Annotated[None, Depends(admin)]


async def body(request, model):
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 32768:
            raise ServiceError("UPLOAD_TOO_LARGE", "연결 설정 요청은 32 KiB 이하여야 합니다.")
        data.extend(chunk)
    try:
        return model.model_validate_json(data)
    except (ValidationError, ValueError):
        raise ServiceError(
            "INVALID_REQUEST",
            "연결 설정의 형식·필수값을 확인해 주세요. 비밀값은 오류에 표시하지 않습니다.",
        ) from None


@router.get("/session", summary="로컬 연결 관리 세션 시작")
def session_token(request: Request, response: Response):
    if request.headers.get("sec-fetch-site") == "cross-site" or request.headers.get(
        "origin", str(request.base_url).rstrip("/")
    ) != str(request.base_url).rstrip("/"):
        raise ServiceError("ADMIN_SESSION_REQUIRED", "같은 서버의 관리 화면에서 시작해 주세요.")
    cookie, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    now = utc_timestamp(datetime.now(timezone.utc))
    with Session(request.app.state.store.engine) as session:
        session.exec(text("BEGIN IMMEDIATE"))
        for row in session.exec(
            select(AdminSessionRow).where(AdminSessionRow.expires_at < now)
        ).all():
            session.delete(row)
        session.add(
            AdminSessionRow(
                session_hash=digest(cookie),
                csrf_hash=digest(csrf),
                expires_at=utc_timestamp(datetime.now(timezone.utc) + timedelta(hours=1)),
            )
        )
        session.commit()
    response.set_cookie(
        COOKIE, cookie, httponly=True, samesite="strict", max_age=3600, path="/v1/admin/connections"
    )
    return {"csrf_token": csrf, "expires_in_seconds": 3600}


@router.get("", summary="비밀값 없는 연결 버전·상태 조회")
def list_connections(request: Request, _admin: Admin):
    return request.app.state.connections.list()


def schema(model):
    return {
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": model.model_json_schema()}},
        }
    }


@router.post(
    "/{provider}", openapi_extra=schema(ConnectionWrite), summary="새 연결 버전 등록·키 교체"
)
async def save(request: Request, provider: Provider, _admin: Admin):
    value = await body(request, ConnectionWrite)
    return await asyncify(request.app.state.connections.save)(provider, value)


@router.post(
    "/{provider}/disable", openapi_extra=schema(VersionAction), summary="신규 작업의 연결 적용 중지"
)
async def disable(request: Request, provider: Provider, _admin: Admin):
    value = await body(request, VersionAction)
    return await asyncify(request.app.state.connections.action)(provider, None, value, "disable")


@router.post("/{provider}/{version_id}/check", summary="로컬 설정·인증 출처 검사; 외부 호출 없음")
def check(request: Request, provider: Provider, version_id: UUID, _admin: Admin):
    return request.app.state.connections.check(provider, str(version_id))


@router.post(
    "/{provider}/{version_id}/probe",
    openapi_extra=schema(ProbeConsent),
    summary="명시적 동의 후 합성 데이터로 1회 실제 시험",
)
async def test_connection(request: Request, provider: Provider, version_id: UUID, _admin: Admin):
    value = await body(request, ProbeConsent)
    keys = request.headers.getlist("idempotency-key")
    if len(keys) != 1:
        raise ServiceError("INVALID_REQUEST", "연결 시험의 Idempotency-Key가 하나 필요합니다.")
    return await asyncify(request.app.state.connections.probe)(
        provider, str(version_id), keys[0], value
    )


@router.post(
    "/{provider}/{version_id}/{action}",
    openapi_extra=schema(VersionAction),
    summary="연결 버전 신규 적용 또는 인증 버전 폐기",
)
async def action(
    request: Request,
    provider: Provider,
    version_id: UUID,
    action: Literal["publish", "revoke"],
    _admin: Admin,
):
    value = await body(request, VersionAction)
    return await asyncify(request.app.state.connections.action)(
        provider, str(version_id), value, action
    )
