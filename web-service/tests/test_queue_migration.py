"""True v6 constraints/columns, table rebuild rollback and existing resume compatibility."""

import re
import sqlite3
from contextlib import closing
from uuid import uuid4

import pytest
from sqlalchemy import event
from test_intake import submit
from test_resume import FailedPublish, enqueue, service
from test_worker import LongInspector

from stt_service.adapters.db.store import SCHEMA_VERSION, Store
from stt_service.domain.resume import state_revision
from stt_service.worker import Worker, WorkerStorageError


def downgrade_fixture(data_dir):
    """Test-only reconstruction of pre-admission jobs, preserving every v6 FK."""
    with closing(sqlite3.connect(data_dir / "service.sqlite3")) as db:
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("BEGIN IMMEDIATE")
        sql = db.execute("SELECT sql FROM sqlite_master WHERE name='jobs'").fetchone()[0]
        inner = sql[sql.index("(") + 1 : sql.rindex(")")]
        parts = [
            part
            for part in re.split(r",\s*\n", inner)
            if not part.strip().startswith(("queue_sequence ", "workspace_reserved_bytes "))
        ]
        definition = (
            ",\n".join(parts)
            .replace("'completed','cancelled'", "'completed'")
            .replace("'running','cancelled'", "'running'")
        )
        db.execute("CREATE TABLE jobs_v6 (" + definition + ")")
        names = ",".join(
            row[1]
            for row in db.execute("PRAGMA table_info(jobs)")
            if row[1] not in {"queue_sequence", "workspace_reserved_bytes"}
        )
        db.execute(f"INSERT INTO jobs_v6 ({names}) SELECT {names} FROM jobs")
        db.execute("DROP TABLE jobs")
        db.execute("ALTER TABLE jobs_v6 RENAME TO jobs")
        db.execute("CREATE INDEX ix_jobs_queue ON jobs(status,created_at,job_id)")
        db.execute("DROP TABLE intake_reservations")
        db.execute("DROP TABLE queue_counter")
        db.execute("ALTER TABLE jobs ADD COLUMN custom_note TEXT NOT NULL DEFAULT 'preserved'")
        db.execute("CREATE INDEX custom_note_index ON jobs(custom_note)")
        db.execute("CREATE VIEW custom_jobs AS SELECT job_id,custom_note FROM jobs")
        db.execute("CREATE TABLE custom_audit (job_id TEXT)")
        db.execute(
            "CREATE TRIGGER custom_job_update AFTER UPDATE ON jobs BEGIN INSERT INTO custom_audit VALUES (NEW.job_id); END"
        )
        db.execute("PRAGMA user_version=6")
        db.commit()
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def structure(data_dir):
    with closing(sqlite3.connect(data_dir / "service.sqlite3")) as db:
        return db.execute("SELECT type,name,sql FROM sqlite_master ORDER BY type,name").fetchall()


@pytest.mark.parametrize(
    "failed", [None, "DROP TABLE jobs", "ALTER TABLE jobs_v7 RENAME", "PRAGMA user_version="]
)
def test_v6_queue_transition_preserves_results_relations_and_rolls_back(client, config, failed):
    success_path = submit(client).headers["location"]
    with Worker(config, inspector=LongInspector()) as worker:
        worker.run_once()
    txt = client.get(success_path + "/transcript?format=txt").content
    parent = submit(client).json()["job_id"]
    with Worker(config, inspector=LongInspector(), files=FailedPublish(config.data_dir)) as worker:
        with pytest.raises(WorkerStorageError):
            worker.run_once()
    resumer = service(config)
    child = enqueue(resumer, parent)
    before_load = resumer.load(child).plan.model_dump()
    later = submit(client).json()["job_id"]
    older = submit(client).json()["job_id"]
    resumer.store.close()
    # Existing FIFO is the legacy (created_at, job_id) order, including the child.
    with closing(sqlite3.connect(config.data_dir / "service.sqlite3")) as db:
        expected = [
            row[0]
            for row in db.execute(
                "SELECT job_id FROM jobs WHERE status='queued' ORDER BY created_at,job_id"
            )
        ]
    downgrade_fixture(config.data_dir)
    original_structure = structure(config.data_dir)
    store = Store(config.data_dir)

    def fail_after(_c, _cursor, statement, _parameters, _context, _many):
        if failed and statement.startswith(failed):
            raise OSError("synthetic rebuild failure")

    if failed:
        event.listen(store.engine, "after_cursor_execute", fail_after)
        try:
            with pytest.raises(OSError, match="synthetic rebuild failure"):
                store.initialize()
        finally:
            event.remove(store.engine, "after_cursor_execute", fail_after)
        assert structure(config.data_dir) == original_structure
        with store.engine.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
            assert connection.exec_driver_sql("PRAGMA user_version").scalar_one() == 6
        with closing(sqlite3.connect(config.data_dir / "service.sqlite3")) as db:
            assert (
                db.execute(
                    "SELECT resume_plan_json FROM jobs WHERE job_id=?", (child.job_id,)
                ).fetchone()[0]
                == child.resume_plan_json
            )
    store.initialize()
    store.initialize()  # idempotent counter initialization
    assert list(store.queue_positions()) == expected
    with closing(sqlite3.connect(config.data_dir / "service.sqlite3")) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT * FROM custom_audit").fetchall() == []
        assert {row[1] for row in db.execute("SELECT * FROM custom_jobs")} == {"preserved"}
        assert db.execute(
            "SELECT name FROM sqlite_master WHERE name='custom_note_index'"
        ).fetchone()
        assert [row[2] for row in db.execute("PRAGMA index_info(ix_jobs_queue)")] == [
            "status",
            "queue_sequence",
        ]
    assert client.get(success_path + "/transcript?format=txt").content == txt
    after = service(config)
    assert after.load(store.get_job(child.job_id)).plan.model_dump() == before_load
    assert store.file(child.job_id, "input").source_job_id == parent
    assert store.checkpoints(parent)
    # Cancel is now accepted by the real old CHECK replacement, retained input survives.
    cancelled = store.cancel(older)
    assert cancelled.status == "cancelled" and cancelled.outcome is None
    assert store.get_job(later).status == "queued"
    # User trigger was restored but wasn't fired by metadata backfill.
    with closing(sqlite3.connect(config.data_dir / "service.sqlite3")) as db:
        assert db.execute("SELECT * FROM custom_audit").fetchall() == [(older,)]
        db.execute("PRAGMA foreign_keys=ON")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("DELETE FROM jobs WHERE job_id=?", (parent,))
    fresh = submit(client).json()["job_id"]
    assert store.get_job(fresh).queue_sequence > store.get_job(older).queue_sequence
    assert store.claim("owner").job_id == expected[0]
    after.store.close()
    store.close()


def test_queue_metadata_does_not_invalidate_v6_state_hash(client, app):
    identifier = submit(client).json()["job_id"]
    row = app.state.store.get_job(identifier)
    state = {"chain": [row], "checkpoints": [], "lineage": [row]}
    before = state_revision(state)
    row.queue_sequence += 100
    row.workspace_reserved_bytes += 12345
    assert state_revision(state) == before
    row.sha256 = uuid4().hex * 2
    assert state_revision(state) != before
