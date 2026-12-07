from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(directory=Path(__file__).parents[1] / "templates")


def mode_context(request: Request) -> dict:
    # Job pages get their own persisted mode from the job API, not global settings.
    mode = request.app.state.store.settings()[1].pipeline_mode
    return {"current_mode": mode}


@router.get("/", response_class=HTMLResponse)
def index(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "page": "jobs",
            "active_nav": "jobs",
            "page_title": "전사 작업",
            **mode_context(request),
        },
    )


@router.get("/jobs/{job_id}", response_class=HTMLResponse)
def job(request: Request, job_id: str):
    try:
        normalized = str(UUID(job_id))
    except ValueError:
        return templates.TemplateResponse(
            request=request,
            name="not_found.html",
            status_code=404,
            context={
                "page": "not-found",
                "active_nav": "jobs",
                "page_title": "작업 없음",
                **mode_context(request),
            },
        )
    return templates.TemplateResponse(
        request=request,
        name="job.html",
        context={
            "page": "job",
            "active_nav": "jobs",
            "page_title": "전사 결과",
            "job_id": normalized,
            "current_mode": None,
        },
    )


@router.get("/library", response_class=HTMLResponse)
def library(request: Request):
    return templates.TemplateResponse(
        request=request, name="library.html",
        context={"page": "library", "active_nav": "library", "page_title": "전사 보관함",
                 **mode_context(request)},
    )


@router.get("/settings", response_class=HTMLResponse)
def settings(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="settings.html",
        context={
            "page": "settings",
            "active_nav": "settings",
            "page_title": "서버 설정",
            **mode_context(request),
        },
    )
