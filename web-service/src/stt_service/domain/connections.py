"""Public connection profiles; credential material is accepted separately and never returned."""

import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from .models import ServiceError

Provider = Literal["vertex_gemini", "clova"]


class ClovaProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    language: Literal["ko-KR", "enko", "en-US"] = "ko-KR"
    allow_audio_export: bool = Field(default=False, strict=True)
    allow_job_audio_export: bool = Field(default=False, strict=True)


class ConnectionWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0, strict=True)
    config: dict
    secret: SecretStr | None = None
    invoke_url: SecretStr | None = None
    reuse_version: str | None = Field(default=None, pattern=r"^[0-9a-f-]{36}$")


class VersionAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0, strict=True)
    confirm_invalidate_resume: bool = Field(default=False, strict=True)


class ProbeConsent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm_export: bool = Field(strict=True)
    confirm_cost: bool = Field(strict=True)


def header_secret(value):
    if not isinstance(value, str) or re.fullmatch(r"[!-~]{16,2048}", value) is None:
        raise ServiceError(
            "INVALID_REQUEST", "키는 16~2048자의 공백 없는 ASCII 문자열이어야 합니다."
        )
    return value


def clova_url(value):
    try:
        url = urlsplit(value)
        if (
            url.scheme != "https"
            or url.hostname != "clovaspeech-gw.ncloud.com"
            or url.netloc != url.hostname
            or url.query
            or url.fragment
            or not re.fullmatch(r"/external/v1/[0-9]{1,20}/[A-Za-z0-9_-]{16,256}/?", url.path)
        ):
            raise ValueError()
    except (ValueError, TypeError):
        raise ServiceError(
            "INVALID_REQUEST",
            "CLOVA Speech의 HTTPS Invoke URL을 확인해 주세요. 임의 호스트·쿼리·인식 API 접미사는 허용하지 않습니다.",
        ) from None
    return value.rstrip("/")
