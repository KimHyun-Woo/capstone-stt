from fastapi import APIRouter, Request

from stt_service.application.comparison import (
    ExchangeRateQuote,
    ServerPricing,
    ServerPricingState,
    delete_server_pricing,
    fetch_usd_krw_rate,
    get_server_pricing_state,
    save_server_pricing,
)
from stt_service.domain.local_engine import engine_provider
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
    if patch.local_stt_provider not in {None, "mock", engine_provider(config.local_engine)}:
        raise ServiceError("ENGINE_UNAVAILABLE", "서버에 로컬 전사 실행체를 먼저 설정해 주세요.")
    if patch.llm_provider not in {None, "none"} and patch.llm_provider not in config.llm_profiles:
        raise ServiceError(
            "LLM_UNAVAILABLE", "서버에 선택한 LLM 실행 설정과 전송 허용 여부를 먼저 확인해 주세요."
        )
    revision, settings = request.app.state.store.patch_settings(
        patch, execution_validator=request.app.state.connections.validate_selection
    )
    return Settings.build(revision, settings, request.app.state.connections.current_config())


@router.get("/pricing", summary="비용 비교용 서버 기본 단가 조회")
def get_pricing(request: Request) -> ServerPricingState:
    return get_server_pricing_state(request.app.state.config.data_dir)


@router.put(
    "/pricing",
    summary="비용 비교용 서버 기본 단가 저장",
    description="완료 작업의 비용·품질 비교에서 작업별 comparison-pricing.json이 없을 때 사용할 CLOVA·Vertex 추정 단가를 저장합니다.",
)
def put_pricing(request: Request, pricing: ServerPricing) -> ServerPricingState:
    return save_server_pricing(request.app.state.config.data_dir, pricing)


@router.delete("/pricing", summary="비용 비교용 서버 기본 단가 초기화")
def delete_pricing(request: Request) -> ServerPricingState:
    return delete_server_pricing(request.app.state.config.data_dir)


@router.get(
    "/pricing/exchange-rate",
    summary="USD→KRW 참고 환율 1회 조회",
    description="사용자가 명시적으로 요청할 때만 공개 ECB 기준 환율(Frankfurter)을 1회 조회합니다. 자동 호출하지 않으며 실패 시 수동 입력을 사용합니다.",
)
def get_pricing_exchange_rate() -> ExchangeRateQuote:
    return fetch_usd_krw_rate()
