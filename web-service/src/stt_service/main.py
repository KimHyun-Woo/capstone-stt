import argparse
import logging
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from asyncer import asyncify
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles

from stt_service.adapters.admission import AdmissionControl
from stt_service.adapters.db.store import Store
from stt_service.adapters.files import ManagedFiles
from stt_service.adapters.media import FFprobeInspector
from stt_service.api import connections, health, jobs, library, pages, queue, resume, settings
from stt_service.api.errors import error_response, install_handlers
from stt_service.application.connections import ProviderConnections
from stt_service.application.jobs import JobService
from stt_service.application.results import ResultService
from stt_service.application.resume import ResumeService
from stt_service.config import RuntimeConfig
from stt_service.domain.ports import MediaInspector


class RevalidatingStaticFiles(StaticFiles):
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


def silence_http_client_logs() -> None:
    # Prevent httpx/httpcore INFO logs from writing secret-bearing URLs (e.g. CLOVA Invoke URL).
    for name in ("httpx", "httpcore"):
        client_logger = logging.getLogger(name)
        if client_logger.level == logging.NOTSET or client_logger.level < logging.WARNING:
            client_logger.setLevel(logging.WARNING)


def create_app(
    config: RuntimeConfig | None = None, inspector: MediaInspector | None = None
) -> FastAPI:
    silence_http_client_logs()
    config = config or RuntimeConfig.from_env()
    store = Store(config.data_dir)
    admission = AdmissionControl(config, store)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        silence_http_client_logs()
        try:
            await asyncify(config.prepare)()
            await asyncify(store.initialize)()
            await asyncify(admission.recover)()
            yield
        finally:
            await asyncify(store.close)()

    app = FastAPI(
        title="Capstone STT 접수·조회 API",
        version="0.1.0",
        lifespan=lifespan,
        description="파일 접수·별도 워커·저장 결과·웹 UI. 기본 Mock이며 서버에서 설정한 기존 v1 또는 상주 로컬 워커를 선택할 수 있습니다.",
        openapi_tags=[
            {
                "name": "jobs",
                "description": "POST로 접수 → ID로 상태 확인 → 완료 후 전사문·구간 조회. 웹 화면도 같은 API를 사용합니다.",
            },
            {
                "name": "settings",
                "description": "설정 변경은 신규 작업부터 적용됩니다. Vertex에는 전사 텍스트를, CLOVA에는 확인한 작업의 선택 음성 구간을 전송합니다.",
            },
            {"name": "health", "description": "API와 별도 워커의 연결 상태를 구분합니다."},
        ],
    )
    app.state.config = config
    app.state.store = store
    app.state.admission = admission
    app.state.connections = ProviderConnections(config, store)
    app.state.jobs = JobService(
        config,
        store,
        inspector or FFprobeInspector(config),
        admission=admission,
        execution_resolver=app.state.connections.bind,
    )
    app.state.results = ResultService(store, ManagedFiles(config.data_dir))
    app.state.resumer = ResumeService(
        config, store, ManagedFiles(config.data_dir), connections=app.state.connections
    )
    install_handlers(app)

    @app.middleware("http")
    async def local_origin(request: Request, call_next):
        try:
            allowed_host = request.url.hostname in ("127.0.0.1", "localhost", "::1")
        except ValueError:
            allowed_host = False
        if not allowed_host:
            return error_response("INVALID_REQUEST", "허용하지 않는 Host입니다.", status_code=400)
        origin = request.headers.get("origin")
        if request.method not in ("GET", "HEAD", "OPTIONS") and origin is not None:
            if origin != str(request.base_url).rstrip("/"):
                return error_response("INVALID_REQUEST", "같은 서버 화면에서 요청해 주세요.")
        response = await call_next(request)
        return response

    @app.middleware("http")
    async def connection_no_store(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/v1/admin/connections"):
            response.headers["Cache-Control"] = "no-store"
            response.headers["Pragma"] = "no-cache"
        return response

    app.include_router(library.router)
    app.include_router(jobs.router)
    app.include_router(resume.router)
    app.include_router(connections.router)
    app.include_router(queue.router)
    app.include_router(settings.router)
    app.include_router(health.router)
    app.include_router(pages.router)
    assets = Path(__file__).parent
    app.mount("/static", RevalidatingStaticFiles(directory=assets / "static"), name="static")

    return app


app = create_app()


def run() -> None:
    parser = argparse.ArgumentParser(description="Loopback-only Capstone STT API")
    parser.add_argument("--port", type=int, default=8000)
    options = parser.parse_args()
    uvicorn.run(app, host="127.0.0.1", port=options.port)


if __name__ == "__main__":
    run()
