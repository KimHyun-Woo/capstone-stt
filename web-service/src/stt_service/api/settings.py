from fastapi import APIRouter, Request

from stt_service.domain.models import ServiceError, SettingsPatch

from .errors import ERROR_RESPONSES
from .schemas import Settings

router = APIRouter(prefix="/v1/admin/settings", tags=["settings"], responses=ERROR_RESPONSES)


@router.get("", summary="서버 전역 설정·지원 제공사·업로드 제한 조회")
def get_settings(request: Request) -> Settings:
    revision, settings = request.app.state.store.settings()
    return Settings.build(revision, settings, request.app.state.connections.current_config())


@router.patch(
    "",
    summary="새 작업의 실행 설정 변경",
    description="GET의 revision을 expected_revision에 넣고 변경할 필드만 제출합니다. 충돌 시 409이며 최신 설정을 다시 확인해야 합니다. 이미 접수한 작업에는 적용되지 않습니다. budget_ratio는 0~1의 클라우드 STT 비용 비율입니다.",
)
def patch_settings(request: Request, patch: SettingsPatch) -> Settings:
    config = request.app.state.connections.current_config()
    if patch.local_stt_provider in {"v1", "v2"} and (
        config.local_engine is None or patch.local_stt_provider != config.local_engine.provider
    ):
        raise ServiceError("ENGINE_UNAVAILABLE", "서버에 로컬 전사 실행체를 먼저 설정해 주세요.")
    if patch.llm_provider not in {None, "none"} and patch.llm_provider not in config.llm_profiles:
        raise ServiceError(
            "LLM_UNAVAILABLE", "서버에 선택한 LLM 실행 설정과 전송 허용 여부를 먼저 확인해 주세요."
        )
    revision, settings = request.app.state.store.patch_settings(
        patch, execution_validator=request.app.state.connections.validate_selection
    )
    return Settings.build(revision, settings, request.app.state.connections.current_config())
