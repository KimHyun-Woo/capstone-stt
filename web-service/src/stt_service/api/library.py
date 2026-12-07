from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field, field_validator

from stt_service.adapters.db import library

router = APIRouter(prefix="/v1/library", tags=["library"])
View = Literal["all", "unfiled"] | UUID
Result = Literal["success", "partial_success", "failure"]


class Folder(BaseModel):
    id: UUID
    name: str


class Menu(BaseModel):
    revision: int
    folders: list[Folder]


class Item(BaseModel):
    job_id: UUID
    folder: UUID | None
    original_filename: str
    outcome: Result
    created_at: str
    duration_ms: int | None


class Listing(Menu):
    folder: View
    folder_missing: bool
    page: int
    pages: int
    total: int
    items: list[Item]


class Edit(BaseModel):
    revision: int = Field(ge=0)


class Selection(Edit):
    ids: list[UUID] = Field(max_length=20)

    @field_validator("ids")
    @classmethod
    def unique_ids(cls, ids):
        if len(ids) != len(set(ids)):
            raise ValueError("같은 작업이 중복되었습니다.")
        return ids


class Create(Selection):
    name: str = Field(min_length=1, max_length=80)
    ids: list[UUID] = Field(default_factory=list, max_length=20)


class Move(Selection):
    target: Literal["unfiled"] | UUID
    ids: list[UUID] = Field(min_length=1, max_length=20)


class Order(Edit):
    view: Literal["folders", "all", "unfiled"] | UUID
    ids: list[UUID] = Field(min_length=2, max_length=1000)


@router.get("/folders")
def menu(request: Request) -> Menu:
    return Menu(**library.folder_menu(request.app.state.store.engine))


@router.get("")
def listing(
    request: Request,
    folder: View = "all",
    q: Annotated[str, Query(max_length=255)] = "",
    status: Result | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    locate: UUID | None = None,
) -> Listing:
    return Listing(
        **library.listing(
            request.app.state.store.engine,
            str(folder),
            q.strip(),
            status,
            page,
            str(locate) if locate else None,
        )
    )


@router.post("/folders", status_code=201)
def create(request: Request, body: Create) -> Folder:
    with library.transaction(request.app.state.store.engine, body.revision) as (run, _):
        target = library.create_folder(run, body.name)
        library.move(run, list(map(str, body.ids)), target)
    return Folder(id=target, name=body.name.strip())


@router.post("/move", status_code=204)
def move(request: Request, body: Move):
    target = None if body.target == "unfiled" else str(body.target)
    with library.transaction(request.app.state.store.engine, body.revision) as (run, _):
        if target:
            library.require_folder(run, target)
        library.move(run, list(map(str, body.ids)), target)


@router.put("/order", status_code=204)
def order(request: Request, body: Order):
    if body.view != "folders" and len(body.ids) > library.PAGE_SIZE:
        library.invalid("현재 페이지의 작업만 정렬할 수 있습니다.")
    with library.transaction(request.app.state.store.engine, body.revision) as (run, _):
        library.reorder(run, str(body.view), list(map(str, body.ids)))


@router.delete("/folders/{folder}", status_code=204)
def delete(request: Request, folder: UUID, revision: Annotated[int, Query(ge=0)]):
    with library.transaction(request.app.state.store.engine, revision) as (run, _):
        library.remove_folder(run, str(folder))
