import sqlite3
from contextlib import closing
from datetime import datetime, timezone

import pytest
from sqlalchemy import event, text
from sqlmodel import Session

from stt_service.adapters.db.models import JobRow
from stt_service.adapters.db.store import SCHEMA_VERSION, Store
from stt_service.domain import models


@pytest.mark.parametrize(
    "failed_statement",
    [
        "CREATE TABLE",
        "CREATE INDEX",
        "INSERT INTO SETTINGS",
        "PRAGMA USER_VERSION=",
    ],
)
def test_initialization_failure_rolls_back_and_can_restart(config, failed_statement):
    config.prepare()
    store = Store(config.data_dir)

    def fail_after_statement(_connection, _cursor, statement, _parameters, _context, _many):
        if statement.lstrip().upper().startswith(failed_statement):
            raise OSError("synthetic initialization failure")

    event.listen(store.engine, "after_cursor_execute", fail_after_statement)
    try:
        with pytest.raises(OSError, match="synthetic initialization failure"):
            store.initialize()
    finally:
        event.remove(store.engine, "after_cursor_execute", fail_after_statement)
        store.close()
    with closing(sqlite3.connect(config.data_dir / "service.sqlite3")) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0
        assert db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == []
    reopened = Store(config.data_dir)
    try:
        reopened.initialize()
        assert reopened.settings()[0] == 1
    finally:
        reopened.close()


def test_utc_now_keeps_microseconds_even_at_whole_second(monkeypatch):
    class Clock:
        @staticmethod
        def now(tz):
            return datetime(2026, 11, 13, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(models, "datetime", Clock)
    assert models.utc_now() == "2026-11-13T00:00:00.000000Z"


def seed_version_one_rows(config):
    config.prepare()
    store = Store(config.data_dir)
    store.initialize()
    with Session(store.engine) as session:
        for job_id, timestamp in [
            ("earlier", "2026-11-13T00:00:00Z"),
            ("later", "2026-11-13T00:00:00.000001Z"),
        ]:
            session.add(
                JobRow(
                    job_id=job_id,
                    original_filename="fixture.wav",
                    size_bytes=1,
                    sha256="a" * 64,
                    created_at=timestamp,
                    started_at="2026-11-13T00:00:01Z",
                    completed_at=None,
                    settings_revision=1,
                    settings_snapshot_json='{"fixture":"preserve"}',
                )
            )
        session.commit()
        session.exec(text("PRAGMA user_version=1"))
        session.commit()
    store.close()


def test_existing_timestamps_migrate_without_losing_jobs(config):
    seed_version_one_rows(config)
    store = Store(config.data_dir)
    try:
        store.initialize()
        assert [row.job_id for row in store.list_jobs(20, 0)] == ["later", "earlier"]
        earlier = store.get_job("earlier")
        assert earlier.created_at == "2026-11-13T00:00:00.000000Z"
        assert earlier.started_at == "2026-11-13T00:00:01.000000Z"
        assert earlier.completed_at is None
        assert earlier.settings_snapshot_json == '{"fixture":"preserve"}'
        with closing(sqlite3.connect(config.data_dir / "service.sqlite3")) as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        store.initialize()
        assert len(store.list_jobs(20, 0)) == 2
    finally:
        store.close()


def test_failed_timestamp_migration_rolls_back_and_retries(config):
    seed_version_one_rows(config)
    store = Store(config.data_dir)

    def fail_on_update(_connection, _cursor, statement, _parameters, _context, _many):
        if statement.lstrip().upper().startswith("UPDATE JOBS"):
            raise OSError("synthetic migration failure")

    event.listen(store.engine, "after_cursor_execute", fail_on_update)
    try:
        with pytest.raises(OSError, match="synthetic migration failure"):
            store.initialize()
    finally:
        event.remove(store.engine, "after_cursor_execute", fail_on_update)
        store.close()
    with closing(sqlite3.connect(config.data_dir / "service.sqlite3")) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1
        assert (
            db.execute("SELECT created_at FROM jobs WHERE job_id='earlier'").fetchone()[0]
            == "2026-11-13T00:00:00Z"
        )
    reopened = Store(config.data_dir)
    try:
        reopened.initialize()
        assert [row.job_id for row in reopened.list_jobs(20, 0)] == ["later", "earlier"]
    finally:
        reopened.close()


@pytest.mark.parametrize("version", [(3, 50, 4), (3, 51, 2)])
def test_unpatched_sqlite_is_rejected_before_database_changes(config, monkeypatch, version):
    monkeypatch.setattr(sqlite3, "sqlite_version_info", version)
    monkeypatch.setattr(sqlite3, "sqlite_version", ".".join(map(str, version)))
    config.prepare()
    store = Store(config.data_dir)
    try:
        with pytest.raises(RuntimeError, match="SQLite"):
            store.initialize()
        assert not (config.data_dir / "service.sqlite3").exists()
    finally:
        store.close()


def test_unknown_unversioned_database_is_preserved(config):
    config.prepare()
    with closing(sqlite3.connect(config.data_dir / "service.sqlite3")) as db:
        db.execute("CREATE TABLE unrelated (value TEXT)")
        db.execute("INSERT INTO unrelated VALUES ('preserve')")
        db.commit()
    store = Store(config.data_dir)
    try:
        with pytest.raises(RuntimeError, match="스키마"):
            store.initialize()
    finally:
        store.close()
    with closing(sqlite3.connect(config.data_dir / "service.sqlite3")) as db:
        assert db.execute("SELECT value FROM unrelated").fetchone()[0] == "preserve"
