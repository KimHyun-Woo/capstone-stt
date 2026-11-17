"""Pin a local ADC source without copying its credentials into the application DB."""

import hashlib
import json
import os
from pathlib import Path

import google.auth
import requests
from google.auth.transport.requests import Request

from stt_service.domain.models import ServiceError


def read_identity(path):
    try:
        target = Path(path)
        if target.stat().st_size > 65536:
            raise ValueError()
        value = json.loads(target.read_bytes())
        kind = value.get("type")
        required = (
            ("client_id", "client_secret", "refresh_token")
            if kind == "authorized_user"
            else ("client_email", "private_key", "token_uri")
        )
        if kind not in {"authorized_user", "service_account"} or not all(
            isinstance(value.get(name), str) and value[name] for name in required
        ):
            raise ValueError()
        if (
            value.get("token_uri", "https://oauth2.googleapis.com/token")
            != "https://oauth2.googleapis.com/token"
            or value.get("universe_domain", "googleapis.com") != "googleapis.com"
        ):
            raise ValueError()
        identity = {
            name: item
            for name, item in value.items()
            if name not in {"token", "access_token", "expiry", "expiration_time"}
        }
        digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        return value, digest
    except (OSError, ValueError, TypeError, AttributeError):
        raise ServiceError(
            "CREDENTIAL_UNAVAILABLE",
            "서버 ADC 파일이 없거나 지원하지 않는 형식입니다. 서버 계정의 ADC를 준비한 뒤 새 연결 버전으로 등록해 주세요.",
        ) from None


def capture_adc():
    path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if not path:
        path = str(
            Path(os.environ.get("APPDATA", str(Path.home() / ".config")))
            / "gcloud"
            / "application_default_credentials.json"
        )
    try:
        _, digest = read_identity(path)
    except ServiceError:
        return None
    return {"path": str(Path(path).resolve()), "identity": digest}


class BoundAdcHeaders:
    def __init__(self, binding):
        self.binding = binding
        self.credentials = None

    def check(self):
        if not self.binding:
            raise ServiceError(
                "CREDENTIAL_UNAVAILABLE",
                "이 버전에는 서버 ADC가 연결되지 않았습니다. ADC 준비 후 새 버전으로 등록해 주세요.",
            )
        value, digest = read_identity(self.binding["path"])
        if digest != self.binding["identity"]:
            raise ServiceError(
                "CREDENTIAL_UNAVAILABLE",
                "등록 후 서버 ADC 출처·계정·인증 정보가 바뀌었습니다. 기존 작업에 새 인증을 자동 적용하지 않습니다.",
            )
        return value

    def __call__(self, url, project_id):
        value = self.check()
        if self.credentials is None:
            # Derive tokens from the pinned grant; never inherit a file's cached access token.
            value = {
                key: item
                for key, item in value.items()
                if key not in {"token", "access_token", "expiry", "expiration_time"}
            }
            self.credentials, _ = google.auth.load_credentials_from_dict(
                value,
                scopes=["https://www.googleapis.com/auth/cloud-platform"],
                quota_project_id=project_id,
            )

        class Session(requests.Session):
            def request(self, *args, **kwargs):
                kwargs.update(allow_redirects=False, timeout=15)
                return super().request(*args, **kwargs)

        with Session() as session:
            session.trust_env = False
            headers = {}
            self.credentials.before_request(Request(session=session), "POST", url, headers)
        return headers
