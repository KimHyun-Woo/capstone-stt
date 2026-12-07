"""Versioned provider connections shared by the API and worker. Public output is allowlisted."""

import json
from dataclasses import replace
from uuid import uuid4

import httpx
from sqlmodel import Session, select, text

from stt_service.adapters.adc_binding import BoundAdcHeaders, capture_adc
from stt_service.adapters.db.models import (
    ConnectionHeadRow,
    ConnectionProbeRow,
    ConnectionVersionRow,
    JobRow,
    SettingsRow,
)
from stt_service.adapters.engines.clova import ClovaClient
from stt_service.adapters.engines.vertex import VertexRiskAssessor
from stt_service.adapters.provider_probe import probe
from stt_service.adapters.secrets import WindowsSecrets
from stt_service.domain.audio_review import AudioReviewProfile
from stt_service.domain.connections import ClovaProfile, clova_url, header_secret
from stt_service.domain.intake import validate_key
from stt_service.domain.llm import VertexRiskConfig
from stt_service.domain.local_engine import engine_provider
from stt_service.domain.models import ExecutionSettings, ServiceError, utc_now


class ProviderConnections:
    def __init__(self, config, store, *, protector=None, transport=None):
        self.config, self.store = config, store
        self.protector = protector or WindowsSecrets()
        self.transport = transport

    @staticmethod
    def version(session, provider, identifier):
        row = session.get(ConnectionVersionRow, identifier)
        if row is None or row.provider != provider:
            raise ServiceError("CONNECTION_NOT_FOUND", "연결 버전을 찾을 수 없습니다.")
        if row.revoked:
            raise ServiceError(
                "CREDENTIAL_UNAVAILABLE",
                "이 연결 버전은 폐기됐습니다. 다른 키로 자동 전환하지 않습니다.",
            )
        return row

    def credentials(self, row):
        try:
            return json.loads(self.protector.open(row.secret_blob))
        except Exception:
            raise ServiceError(
                "CREDENTIAL_UNAVAILABLE",
                "현재 Windows 계정에서 이 버전의 인증을 확인할 수 없습니다.",
            ) from None

    def _profile(self, row):
        return (
            VertexRiskConfig if row.provider == "vertex_gemini" else ClovaProfile
        ).model_validate_json(row.config_json)

    def _ready(self, row):
        profile, secret = self._profile(row), self.credentials(row)
        if row.provider == "vertex_gemini" and profile.auth_mode == "adc":
            BoundAdcHeaders(secret.get("binding")).check()
        else:
            header_secret(secret.get("key"))
        if row.provider == "clova":
            clova_url(secret.get("invoke_url"))
        return profile, secret

    def resolve_vertex(self, identifier):
        with Session(self.store.engine) as session:
            row = self.version(session, "vertex_gemini", identifier)
            profile, secret = self._ready(row)
        headers = (
            BoundAdcHeaders(secret.get("binding"))
            if profile.auth_mode == "adc"
            else lambda _url, _project: {"x-goog-api-key": secret["key"]}
        )
        return profile, headers

    def assessor(self, identifier):
        profile, headers = self.resolve_vertex(identifier)
        return VertexRiskAssessor(profile, transport=self.transport, headers_factory=headers)

    def clova_client(self, identifier):
        with Session(self.store.engine) as session:
            row = self.version(session, "clova", identifier)
            profile, secret = self._ready(row)
            if not profile.allow_job_audio_export:
                raise ServiceError(
                    "CLOVA_UNAVAILABLE", "작업 음성 전송이 허용된 CLOVA 버전이 필요합니다."
                )
        return ClovaClient(
            secret["invoke_url"], secret["key"], language=profile.language, transport=self.transport
        )

    def _active_clova(self, session):
        head = session.get(ConnectionHeadRow, "clova")
        if engine_provider(self.config.local_engine) not in {"resident", "v2"} or not (
            head and head.active_version
        ):
            return None
        row = self.version(session, "clova", head.active_version)
        return row if self._profile(row).allow_job_audio_export else None

    def _config(self, session):
        head = session.get(ConnectionHeadRow, "vertex_gemini")
        profile = self.config.vertex_llm
        if head is not None and head.managed:
            profile = (
                self._profile(self.version(session, "vertex_gemini", head.active_version))
                if head.active_version
                else None
            )
        live = None
        if (
            head
            and head.managed
            and head.active_version
            and profile.allow_job_audio_export
            and engine_provider(self.config.local_engine) == "v2"
        ):
            live = AudioReviewProfile(
                connection_revision=head.active_version,
                mode="vertex_audio",
                model=profile.model,
                location=profile.location,
                billing_policy="vertex-audio-tokens",
                max_external_requests=profile.audio_max_requests_per_job,
                max_hedge_calls=profile.audio_max_hedge_calls,
            )
        return replace(
            self.config,
            live_audio_profile=live,
            vertex_llm=profile,
            clova_job_ready=self._active_clova(session) is not None,
        )

    def current_config(self):
        with Session(self.store.engine) as session:
            return self._config(session)

    def validate_selection(self, session, execution):
        if (
            execution.audio_review_provider == "vertex_gemini_live"
            and not self._config(session).live_audio_profile
        ):
            raise ServiceError(
                "ENGINE_UNAVAILABLE", "작업 음성 전송을 허용한 Vertex 연결 버전을 적용해 주세요."
            )
        if (
            execution.audio_review_provider == "vertex_gemini"
            and self.config.audio_reviewer is None
        ):
            raise ServiceError(
                "ENGINE_UNAVAILABLE", "Gemini 음성 검수 실행체가 준비되지 않았습니다."
            )
        if execution.pipeline_mode == "local" and execution.local_stt_provider != engine_provider(
            self.config.local_engine
        ):
            raise ServiceError(
                "ENGINE_UNAVAILABLE", "선택한 로컬 STT 통신 방식의 설정이 필요합니다."
            )
        if (
            execution.llm_provider != "none"
            and execution.llm_provider not in self._config(session).llm_profiles
        ):
            raise ServiceError(
                "LLM_UNAVAILABLE", "연결 적용 상태가 변경됐습니다. 전사 설정을 다시 확인해 주세요."
            )
        if execution.cloud_stt_provider == "clova" and self._active_clova(session) is None:
            raise ServiceError(
                "CLOVA_UNAVAILABLE", "작업 음성 전송을 허용한 CLOVA 연결을 적용해 주세요."
            )

    def bind(self, session, execution):
        self.validate_selection(session, execution)
        if execution.cloud_stt_provider == "clova":
            row = self._active_clova(session)
            execution = execution.model_copy(update={"clova_connection_version": row.version_id})
        if execution.audio_review_provider == "vertex_gemini_live":
            profile = self._config(session).live_audio_profile
            return execution.model_copy(
                update={
                    "vertex_connection_version": profile.connection_revision,
                    "audio_review_profile": profile,
                }
            )
        if execution.llm_provider != "vertex_gemini":
            return execution.model_copy(update={"vertex_connection_version": None})
        head = session.get(ConnectionHeadRow, "vertex_gemini")
        if head is None or not head.managed:
            return execution
        if not head.active_version:
            raise ServiceError(
                "LLM_UNAVAILABLE",
                "Vertex 연결의 신규 작업 적용이 중지됐습니다. LLM 모드를 변경해 주세요.",
            )
        row = self.version(session, "vertex_gemini", head.active_version)
        profile = self._profile(row)
        if not profile.allow_text_export:
            raise ServiceError(
                "LLM_UNAVAILABLE", "이 Vertex 연결은 텍스트 전송을 허용하지 않습니다."
            )
        return execution.model_copy(
            update={
                "vertex_connection_version": row.version_id,
                "llm_profile_revision": profile.fingerprint,
            }
        )

    def list(self):
        with Session(self.store.engine) as session:
            result = []
            for provider in ("vertex_gemini", "clova"):
                head = session.get(ConnectionHeadRow, provider)
                versions = session.exec(
                    select(ConnectionVersionRow)
                    .where(ConnectionVersionRow.provider == provider)
                    .order_by(ConnectionVersionRow.created_at.desc())
                ).all()
                probes = session.exec(
                    select(ConnectionProbeRow)
                    .where(ConnectionProbeRow.provider == provider)
                    .order_by(ConnectionProbeRow.created_at.desc())
                    .limit(20)
                ).all()
                result.append(
                    dict(
                        provider=provider,
                        revision=head.revision if head else 0,
                        active_version=head.active_version if head else None,
                        draft_version=head.draft_version if head else None,
                        legacy_configured=(head is None or not head.managed)
                        and provider == "vertex_gemini"
                        and self.config.vertex_llm is not None,
                        pipeline_ready=(
                            self.config.local_engine is not None
                            if provider == "vertex_gemini"
                            else self._active_clova(session) is not None
                        ),
                        versions=[
                            dict(
                                version_id=row.version_id,
                                config=self._profile(row).model_dump(mode="json"),
                                credential_configured=row.secret_blob is not None,
                                created_at=row.created_at,
                                checked_at=row.checked_at,
                                check_state=row.check_state,
                                revoked=row.revoked,
                            )
                            for row in versions
                        ],
                        probes=[self.probe_status(row) for row in probes],
                    )
                )
        return {"connections": result, "secret_storage_available": self.protector.available}

    @staticmethod
    def head(session, provider, expected):
        head = session.get(ConnectionHeadRow, provider) or ConnectionHeadRow(provider=provider)
        if head.revision != expected:
            raise ServiceError("SETTINGS_CONFLICT", "연결 설정이 변경됐습니다. 다시 불러와 주세요.")
        return head

    def save(self, provider, request):
        try:
            profile = (
                VertexRiskConfig if provider == "vertex_gemini" else ClovaProfile
            ).model_validate(request.config)
        except ValueError:
            raise ServiceError(
                "INVALID_REQUEST", "제공사별 설정 형식·필수 항목을 확인해 주세요."
            ) from None
        with Session(self.store.engine) as session:
            session.exec(text("BEGIN IMMEDIATE"))
            head = self.head(session, provider, request.expected_revision)
            secret = (
                self.credentials(self.version(session, provider, request.reuse_version))
                if request.reuse_version
                else {}
            )
            if provider == "vertex_gemini" and profile.auth_mode == "adc":
                if request.secret or request.invoke_url:
                    raise ServiceError(
                        "INVALID_REQUEST", "ADC 모드에는 키나 인증 JSON을 입력하지 않습니다."
                    )
                secret = {
                    "binding": secret.get("binding") if request.reuse_version else capture_adc()
                }
            else:
                if request.secret:
                    secret["key"] = request.secret.get_secret_value()
                header_secret(secret.get("key"))
                if provider == "clova":
                    if request.invoke_url:
                        secret["invoke_url"] = request.invoke_url.get_secret_value()
                    secret["invoke_url"] = clova_url(secret.get("invoke_url"))
                elif request.invoke_url:
                    raise ServiceError("INVALID_REQUEST", "Vertex endpoint는 서버에서 생성합니다.")
                secret.pop("binding", None)
            sealed = self.protector.seal(json.dumps(secret).encode())
            identifier = str(uuid4())
            session.add(
                ConnectionVersionRow(
                    version_id=identifier,
                    provider=provider,
                    config_json=profile.model_dump_json(),
                    secret_blob=sealed,
                    created_at=utc_now(),
                )
            )
            head.draft_version = identifier
            head.revision += 1
            session.add(head)
            session.commit()
        return self.list()

    def check(self, provider, identifier):
        with Session(self.store.engine) as session:
            row = self.version(session, provider, identifier)
            try:
                self._ready(row)
                state, code = "local_ready", None
            except ServiceError as exc:
                state, code = "error", exc.info.code
            row.checked_at, row.check_state = utc_now(), state
            session.add(row)
            session.commit()
        return {"state": state, "code": code, "model_called": False, "permissions_verified": False}

    def action(self, provider, identifier, request, action):
        with Session(self.store.engine) as session:
            session.exec(text("BEGIN IMMEDIATE"))
            head = self.head(session, provider, request.expected_revision)
            row = self.version(session, provider, identifier) if identifier else None
            if action == "publish":
                self._ready(row)
                head.active_version, head.managed = identifier, True
            elif action == "disable":
                head.active_version, head.managed = None, True
            else:
                if not request.confirm_invalidate_resume:
                    raise ServiceError(
                        "INVALID_REQUEST", "과거 재개가 불가능해질 수 있음을 확인해 주세요."
                    )
                active = session.exec(
                    select(JobRow).where(JobRow.status.in_(["queued", "running"]))
                ).all()
                if any(
                    json.loads(job.settings_snapshot_json).get(
                        "vertex_connection_version"
                        if provider == "vertex_gemini"
                        else "clova_connection_version"
                    )
                    == identifier
                    for job in active
                ):
                    raise ServiceError(
                        "CONNECTION_IN_USE", "대기·실행 작업이 이 인증 버전을 참조하고 있습니다."
                    )
                row.revoked, row.secret_blob = True, None
                session.add(row)
                if head.active_version == identifier:
                    head.active_version, head.managed = None, True
            vertex_disabled = (
                provider == "vertex_gemini"
                and head.managed
                and (
                    head.active_version is None
                    or not self._profile(
                        self.version(session, provider, head.active_version)
                    ).allow_text_export
                )
            )
            if vertex_disabled:
                setting = session.get(SettingsRow, 1)
                values = ExecutionSettings.model_validate_json(setting.settings_json).model_dump()
                if values["llm_provider"] == "vertex_gemini":
                    values.update(
                        llm_provider="none",
                        llm_profile_revision=None,
                        vertex_connection_version=None,
                        billing_policy_version="clova-estimated-15s-v1"
                        if values["cloud_stt_provider"] == "clova"
                        else "no-external-v1"
                        if values["pipeline_mode"] == "local"
                        else "mock-15s-v1",
                    )
                    setting.settings_json = ExecutionSettings.model_validate(
                        values
                    ).model_dump_json()
                    setting.revision += 1
                    session.add(setting)
            if provider == "vertex_gemini" and (
                not head.active_version
                or not self._profile(
                    self.version(session, provider, head.active_version)
                ).allow_job_audio_export
            ):
                setting = session.get(SettingsRow, 1)
                values = ExecutionSettings.model_validate_json(setting.settings_json).model_dump()
                if values["audio_review_provider"] == "vertex_gemini_live":
                    values.update(
                        audio_review_provider="none", billing_policy_version="no-external-v1"
                    )
                    setting.settings_json = ExecutionSettings.model_validate(
                        values
                    ).model_dump_json()
                    setting.revision += 1
                    session.add(setting)
            if provider == "clova" and self._active_clova(session) is None:
                setting = session.get(SettingsRow, 1)
                values = ExecutionSettings.model_validate_json(setting.settings_json).model_dump()
                if values["cloud_stt_provider"] == "clova":
                    values.update(
                        cloud_stt_provider="none",
                        clova_connection_version=None,
                        clova_audio_confirmed=False,
                        billing_policy_version="vertex-llm-v1"
                        if values["llm_provider"] == "vertex_gemini"
                        else "no-external-v1",
                    )
                    setting.settings_json = ExecutionSettings.model_validate(
                        values
                    ).model_dump_json()
                    setting.revision += 1
                    session.add(setting)
            head.revision += 1
            session.add(head)
            session.commit()
        return self.list()

    @staticmethod
    def probe_status(row):
        return dict(
            request_key=row.request_key,
            version_id=row.version_id,
            state=row.state,
            created_at=row.created_at,
            completed_at=row.completed_at,
            report=json.loads(row.report_json) if row.report_json else None,
        )

    def probe(self, provider, identifier, key, consent):
        validate_key(key)
        if not consent.confirm_export or not consent.confirm_cost:
            raise ServiceError(
                "EXTERNAL_CONFIRMATION_REQUIRED",
                "합성 데이터 전송과 과금 가능성을 모두 확인해 주세요.",
            )
        with Session(self.store.engine) as session:
            session.exec(text("BEGIN IMMEDIATE"))
            previous = session.get(ConnectionProbeRow, (provider, key))
            if previous:
                if previous.version_id != identifier:
                    raise ServiceError(
                        "IDEMPOTENCY_CONFLICT", "같은 시험 요청 키의 연결 버전이 다릅니다."
                    )
                return self.probe_status(previous)
            version = self.version(session, provider, identifier)
            profile, secret = self._ready(version)
            if not (
                profile.allow_text_export
                if provider == "vertex_gemini"
                else profile.allow_audio_export
            ):
                raise ServiceError(
                    "EXTERNAL_CONFIRMATION_REQUIRED",
                    "이 연결 버전의 외부 전송 허용을 먼저 설정해 주세요.",
                )
            headers = self.resolve_vertex(identifier)[1] if provider == "vertex_gemini" else None
            row = ConnectionProbeRow(
                provider=provider, request_key=key, version_id=identifier, created_at=utc_now()
            )
            session.add(row)
            session.commit()
        try:
            report = probe(
                provider, profile, secret, headers_factory=headers, transport=self.transport
            )
        except httpx.RequestError:
            report = {"state": "unknown", "code": "PROVIDER_RESPONSE_UNKNOWN"}
        except Exception:
            report = {"state": "failed", "code": "PROVIDER_REQUEST_FAILED"}
        with Session(self.store.engine) as session:
            row = session.get(ConnectionProbeRow, (provider, key))
            row.state, row.report_json, row.completed_at = (
                report["state"],
                json.dumps(report),
                utc_now(),
            )
            session.add(row)
            session.commit()
            return self.probe_status(row)
