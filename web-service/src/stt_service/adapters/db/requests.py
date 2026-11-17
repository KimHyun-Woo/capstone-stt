"""Request records are read/committed in the same transaction as admission or jobs."""

import json

from sqlmodel import select

from stt_service.domain.intake import UploadReceipt, accepted_body
from stt_service.domain.models import ServiceError

from .models import JobRow, RequestKeyRow


def request_for_lease(session, identifier):
    return session.exec(
        select(RequestKeyRow).where(RequestKeyRow.reservation_id == identifier)
    ).one_or_none()


def replay(session, request, fingerprint):
    if request is None or request.job_id is None:
        raise ServiceError("STORAGE_ERROR", "완료된 접수 요청을 확인할 수 없습니다.")
    if request.fingerprint != fingerprint:
        raise ServiceError("IDEMPOTENCY_CONFLICT", "같은 요청 키의 파일 또는 제출 옵션이 다릅니다.")
    job = session.get(JobRow, request.job_id)
    if job is None or job.creator_principal != request.creator_principal:
        raise ServiceError("STORAGE_ERROR", "접수 요청과 작업 연결을 확인할 수 없습니다.")
    return UploadReceipt(
        job, request.response_status, json.loads(request.response_json), replayed=True
    )


def finish(session, request, job, fingerprint, *, resumed=False):
    body = accepted_body(job)
    if resumed:
        body.update(status="queued", outcome=None, error=None)
    request.fingerprint = fingerprint
    request.job_id = job.job_id
    request.response_status = 202 if resumed or job.outcome != "failure" else 201
    request.response_json = json.dumps(body, ensure_ascii=False)
    session.add(request)
