"""Persistent folder membership and independent ordering of completed jobs."""

from contextlib import contextmanager
from uuid import uuid4

from stt_service.domain.models import ServiceError

PAGE_SIZE = 20


def install_library(conn):
    run = conn.exec_driver_sql
    run(
        "CREATE TABLE IF NOT EXISTS library_state (id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL)"
    )
    run("INSERT OR IGNORE INTO library_state VALUES(1,0)")
    run(
        "CREATE TABLE IF NOT EXISTS library_folders (id TEXT PRIMARY KEY, name TEXT NOT NULL, position INTEGER NOT NULL)"
    )
    run("""CREATE TABLE IF NOT EXISTS library_items (
        job_id TEXT PRIMARY KEY REFERENCES jobs(job_id) ON DELETE CASCADE,
        folder TEXT REFERENCES library_folders(id), all_pos INTEGER NOT NULL, folder_pos INTEGER NOT NULL)""")
    run("CREATE INDEX IF NOT EXISTS library_all_order ON library_items(all_pos)")
    run(
        "CREATE INDEX IF NOT EXISTS library_folder_order ON library_items(folder,folder_pos)"
    )
    run("""INSERT OR IGNORE INTO library_items(job_id,all_pos,folder_pos)
        SELECT job_id, pos, pos FROM (
          SELECT job_id, row_number() OVER(ORDER BY created_at DESC,job_id DESC) AS pos
          FROM jobs WHERE status='completed')""")
    for event, name in [("INSERT", "insert"), ("UPDATE OF status", "update")]:
        run(f"""CREATE TRIGGER IF NOT EXISTS library_on_{name} AFTER {event} ON jobs
            WHEN NEW.status='completed' AND NOT EXISTS(
                SELECT 1 FROM library_items WHERE job_id=NEW.job_id)
            BEGIN
              INSERT INTO library_items(job_id,all_pos,folder_pos) VALUES(NEW.job_id,
                (SELECT coalesce(min(all_pos),0)-1 FROM library_items),
                (SELECT coalesce(min(folder_pos),0)-1 FROM library_items WHERE folder IS NULL));
              UPDATE library_state SET revision=revision+1 WHERE id=1;
            END""")


def invalid(message):
    raise ServiceError("INVALID_REQUEST", message)


@contextmanager
def transaction(engine, version=None):
    with engine.begin() as conn:
        run = conn.exec_driver_sql
        run("BEGIN" if version is None else "BEGIN IMMEDIATE")
        current = run("SELECT revision FROM library_state WHERE id=1").scalar_one()
        if version is not None and current != version:
            raise ServiceError(
                "LIBRARY_CHANGED",
                "다른 작업이 목록을 변경했습니다. 최신 목록에서 다시 시도해 주세요.",
            )
        yield run, current
        if version is not None:
            run("UPDATE library_state SET revision=revision+1 WHERE id=1")


def folders(run):
    return [
        dict(r)
        for r in run("SELECT id,name FROM library_folders ORDER BY position").mappings()
    ]


def folder_menu(engine):
    with transaction(engine) as (run, revision):
        return {"revision": revision, "folders": folders(run)}


def listing(engine, folder, q, outcome, page, locate):
    with transaction(engine) as (run, revision):
        menu = folders(run)
        missing = folder not in {"all", "unfiled", *(row["id"] for row in menu)}
        if missing:
            folder = "all"
        conditions, params = [], []
        if folder != "all":
            conditions.append("i.folder IS ?")
            params.append(None if folder == "unfiled" else folder)
        if q:
            conditions.append("instr(lower(j.original_filename),lower(?))>0")
            params.append(q)
        if outcome:
            conditions.append("j.outcome=?")
            params.append(outcome)
        order = "all_pos" if folder == "all" else "folder_pos"
        source = " FROM library_items i JOIN jobs j ON j.job_id=i.job_id"
        if conditions:
            source += " WHERE " + " AND ".join(conditions)
        total = run("SELECT count(*)" + source, tuple(params)).scalar_one()
        pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        if locate and not missing:
            pos = run(
                f"SELECT pos FROM (SELECT i.job_id,row_number() OVER(ORDER BY {order}) AS pos"
                + source
                + ") WHERE job_id=?",
                (*params, locate),
            ).scalar_one_or_none()
            if pos:
                page = (pos - 1) // PAGE_SIZE + 1
        page = min(page, pages)
        items = run(
            "SELECT i.job_id,i.folder,j.original_filename,j.outcome,j.duration_ms,j.created_at"
            + source
            + f" ORDER BY {order} LIMIT ? OFFSET ?",
            (*params, PAGE_SIZE, (page - 1) * PAGE_SIZE),
        ).mappings()
        return {
            "folder": folder,
            "folder_missing": missing,
            "folders": menu,
            "revision": revision,
            "page": page,
            "pages": pages,
            "total": total,
            "items": list(items),
        }


def require_folder(run, folder):
    if not run("SELECT 1 FROM library_folders WHERE id=?", (folder,)).first():
        invalid("대상 폴더를 찾을 수 없습니다.")


def move(run, ids, target):
    end = run(
        "SELECT coalesce(max(folder_pos),0) FROM library_items WHERE folder IS ?",
        (target,),
    ).scalar_one()
    for job_id in ids:
        row = run("SELECT folder FROM library_items WHERE job_id=?", (job_id,)).first()
        if row is None:
            invalid("완료 작업을 찾을 수 없습니다.")
        if row[0] != target:
            end += 1
            run(
                "UPDATE library_items SET folder=?,folder_pos=? WHERE job_id=?",
                (target, end, job_id),
            )


def create_folder(run, name):
    name = name.strip()
    if not name:
        invalid("폴더 이름을 입력해 주세요.")
    folder = str(uuid4())
    run(
        "INSERT INTO library_folders SELECT ?,?,coalesce(max(position),0)+1 FROM library_folders",
        (folder, name),
    )
    return folder


def reorder(run, view, ids):
    if view == "folders":
        table, key, pos = "library_folders", "id", "position"
    else:
        table, key = "library_items", "job_id"
        pos = "all_pos" if view == "all" else "folder_pos"
    placeholders = ",".join("?" for _ in ids)
    where = f"{key} IN ({placeholders})"
    args = list(ids)
    if view not in ("all", "folders"):
        where += " AND folder IS ?"
        args.append(None if view == "unfiled" else view)
    slots = (
        run(f"SELECT {pos} FROM {table} WHERE {where} ORDER BY {pos}", tuple(args))
        .scalars()
        .all()
    )
    if len(slots) != len(ids):
        invalid("목록에 없는 항목이 포함되어 있습니다.")
    run(f"UPDATE {table} SET {pos}=? WHERE {key}=?", list(zip(slots, ids, strict=True)))


def remove_folder(run, folder):
    require_folder(run, folder)
    ids = (
        run(
            "SELECT job_id FROM library_items WHERE folder=? ORDER BY folder_pos",
            (folder,),
        )
        .scalars()
        .all()
    )
    move(run, ids, None)
    run("DELETE FROM library_folders WHERE id=?", (folder,))
