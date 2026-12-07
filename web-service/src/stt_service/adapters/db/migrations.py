"""Transactional schema changes. Rebuild jobs without renaming the old parent table."""

import json
import re

from sqlalchemy import insert, inspect, select
from sqlmodel import SQLModel

from stt_service.domain.models import ExecutionSettings

from .library import install_library
from .models import JobRow, QueueCounterRow, RequestKeyRow, ResumeRequestRow, SettingsRow


def rebuild_jobs(connection):
    sql = connection.exec_driver_sql(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='jobs'"
    ).scalar_one()
    replacements = (
        (
            "status IN ('queued','running','completed')",
            "status IN ('queued','running','completed','cancelled')",
        ),
        (
            "status IN ('queued','running') AND outcome IS NULL",
            "status IN ('queued','running','cancelled') AND outcome IS NULL",
        ),
    )
    for old, new in replacements:
        if old not in sql and new not in sql:
            raise RuntimeError("지원하지 않는 jobs 상태 제약입니다. 기존 데이터는 유지됩니다.")
        sql = sql.replace(old, new)
    sql, count = re.subn(
        r'^CREATE TABLE\s+(?:"jobs"|jobs)\s*\(', "CREATE TABLE jobs_v7 (", sql, count=1, flags=re.I
    )
    if count != 1:
        raise RuntimeError("지원하지 않는 jobs 정의입니다.")
    quote = connection.dialect.identifier_preparer.quote
    objects = connection.exec_driver_sql(
        "SELECT type, name, sql FROM sqlite_master WHERE type IN ('view','trigger') AND sql IS NOT NULL ORDER BY rowid"
    ).all()
    indexes = connection.exec_driver_sql(
        "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name='jobs' AND sql IS NOT NULL"
    ).all()
    for kind, name, _ in reversed(objects):
        connection.exec_driver_sql(f"DROP {kind.upper()} {quote(name)}")
    names = ",".join(quote(column["name"]) for column in inspect(connection).get_columns("jobs"))
    connection.exec_driver_sql(sql)
    connection.exec_driver_sql(f"INSERT INTO jobs_v7 ({names}) SELECT {names} FROM jobs")
    connection.exec_driver_sql("DROP TABLE jobs")
    connection.exec_driver_sql("ALTER TABLE jobs_v7 RENAME TO jobs")
    system_indexes = {index.name for index in JobRow.__table__.indexes}
    for name, definition in indexes:
        if name not in system_indexes:
            connection.exec_driver_sql(definition)
    return objects


def initialize_tables(connection, version, normalize_timestamps):
    objects = []
    if version:
        if version == 1:
            normalize_timestamps(connection)
        columns = {column["name"] for column in inspect(connection).get_columns("jobs")}
        for name, kind in (
            ("metrics_json", "TEXT"),
            ("cost_json", "TEXT"),
            ("worker_id", "TEXT"),
            ("timings_json", "TEXT"),
            ("warnings_json", "TEXT"),
            ("parent_job_id", "TEXT REFERENCES jobs(job_id)"),
            ("root_job_id", "TEXT REFERENCES jobs(job_id)"),
            ("resume_plan_json", "TEXT"),
            ("queue_sequence", "INTEGER"),
            ("workspace_reserved_bytes", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if name not in columns:
                connection.exec_driver_sql(f"ALTER TABLE jobs ADD COLUMN {name} {kind}")
        file_columns = {column["name"] for column in inspect(connection).get_columns("job_files")}
        if "source_job_id" not in file_columns:
            connection.exec_driver_sql(
                "ALTER TABLE job_files ADD COLUMN source_job_id TEXT REFERENCES jobs(job_id)"
            )
        if version < 7:
            objects = rebuild_jobs(connection)
        inspector = inspect(connection)
        if inspector.has_table("intake_reservations") and "replaying" not in {
            column["name"] for column in inspector.get_columns("intake_reservations")
        }:
            connection.exec_driver_sql(
                "ALTER TABLE intake_reservations ADD COLUMN replaying BOOLEAN NOT NULL DEFAULT 0"
            )
    SQLModel.metadata.create_all(connection)
    for index in JobRow.__table__.indexes:
        index.create(connection, checkfirst=True)
    if connection.execute(select(SettingsRow.id).where(SettingsRow.id == 1)).first() is None:
        connection.execute(
            insert(SettingsRow).values(
                id=1, revision=1, settings_json=ExecutionSettings().model_dump_json()
            )
        )
    sequence = connection.exec_driver_sql(
        "SELECT COALESCE(MAX(queue_sequence),0)+1 FROM jobs"
    ).scalar_one()
    # Existing queued records retain their previous relative order.
    for (job_id,) in connection.exec_driver_sql(
        "SELECT job_id FROM jobs WHERE status='queued' AND queue_sequence IS NULL ORDER BY created_at,job_id"
    ).all():
        connection.exec_driver_sql(
            "UPDATE jobs SET queue_sequence=? WHERE job_id=?", (sequence, job_id)
        )
        sequence += 1
    current = connection.execute(
        select(QueueCounterRow.next_sequence).where(QueueCounterRow.id == 1)
    ).scalar_one_or_none()
    if current is None:
        connection.execute(insert(QueueCounterRow).values(id=1, next_sequence=sequence))
    elif current < sequence:
        connection.exec_driver_sql(
            "UPDATE queue_counter SET next_sequence=? WHERE id=1", (sequence,)
        )
    for _kind, _name, definition in objects:
        connection.exec_driver_sql(definition)
    if version < 8:
        # Keep v6/v7 resume keys valid in the common, creation-route-scoped registry.
        for old in connection.execute(select(ResumeRequestRow)).mappings():
            scope = f"/v1/jobs/{old['parent_job_id']}/resume"
            present = connection.execute(
                select(RequestKeyRow.job_id).where(
                    RequestKeyRow.creator_principal == old["creator_principal"],
                    RequestKeyRow.scope == scope,
                    RequestKeyRow.request_key == old["request_key"],
                )
            ).first()
            if present is None:
                job = connection.execute(
                    select(JobRow.job_id, JobRow.pipeline_mode).where(
                        JobRow.job_id == old["job_id"]
                    )
                ).first()
                if job is None:
                    raise RuntimeError("재개 요청의 작업 연결을 확인할 수 없습니다.")
                body = dict(
                    job_id=job.job_id,
                    status="queued",
                    outcome=None,
                    pipeline_mode=job.pipeline_mode,
                    status_url=f"/v1/jobs/{job.job_id}",
                    error=None,
                )
                connection.execute(
                    insert(RequestKeyRow).values(
                        creator_principal=old["creator_principal"],
                        scope=scope,
                        request_key=old["request_key"],
                        fingerprint=old["fingerprint"],
                        job_id=job.job_id,
                        response_status=202,
                        response_json=json.dumps(body, ensure_ascii=False),
                    )
                )
    if version < 10:
        install_library(connection)
    if connection.exec_driver_sql("PRAGMA foreign_key_check").all():
        raise RuntimeError("DB 전환의 외래 키 검사에 실패했습니다. 기존 데이터는 유지됩니다.")
