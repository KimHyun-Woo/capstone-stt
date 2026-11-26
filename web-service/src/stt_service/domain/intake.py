"""Stable submission identity, distinct from effective execution settings."""

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from .models import ErrorInfo, ExecutionSettings, ServiceError

UPLOAD_SCOPE = "/v1/jobs"


def validate_key(key):
    if key is not None and (
        not isinstance(key, str) or re.fullmatch(r"[!-~]{16,128}", key) is None
    ):
        raise ServiceError(
            "INVALID_REQUEST", "요청 키는 16~128자의 공백 없는 ASCII 문자열이어야 합니다."
        )
    return key


def request_fingerprint(
    sha256, size_bytes, input_format, duplicate_policy, *, confirm_clova_audio=False
):
    consent = {"confirm_clova_audio": True} if confirm_clova_audio else {}
    return hashlib.sha256(
        json.dumps(
            {
                "sha256": sha256,
                "size_bytes": size_bytes,
                "input_format": input_format,
                "duplicate_policy": duplicate_policy,
                **consent,
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()


def effective_settings(raw):
    try:
        return ExecutionSettings.model_validate_json(raw).model_dump(mode="json")
    except ValueError as exc:
        raise ServiceError("STORAGE_ERROR", "기존 작업의 실행 설정을 확인할 수 없습니다.") from exc


def accepted_body(job):
    body = {
        "job_id": job.job_id,
        "status": job.status,
        "outcome": job.outcome,
        "pipeline_mode": job.pipeline_mode,
        "status_url": f"/v1/jobs/{job.job_id}",
        "error": ErrorInfo.model_validate_json(job.error_json).model_dump()
        if job.error_json
        else None,
    }
    if job.parent_job_id:
        body.update(
            parent_job_id=job.parent_job_id, root_job_id=job.root_job_id or job.parent_job_id
        )
    return body


@dataclass(frozen=True)
class UploadReceipt:
    job: Any
    status_code: int
    body: dict
    replayed: bool = False

    @classmethod
    def created(cls, job):
        return cls(job, 201 if job.outcome == "failure" else 202, accepted_body(job))
