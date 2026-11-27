from uuid import UUID

from stt_service.adapters.db.store import Store


def job_id(number):
    return str(UUID(int=number))


def seed_jobs(store, count):
    with store.engine.begin() as db:
        for n in range(1, count + 1):
            db.exec_driver_sql(
                """INSERT INTO jobs(job_id,creator_principal,original_filename,size_bytes,sha256,
                    status,outcome,pipeline_mode,settings_revision,settings_snapshot_json,created_at,
                    workspace_reserved_bytes) VALUES(?,?,?,?,?,'completed','success','mock',1,'{}',?,0)""",
                (
                    job_id(n),
                    "local",
                    ("hidden" if n in (23, 24, 25) else "meeting") + f"-{n}.wav",
                    2,
                    "0" * 64,
                    f"2026-11-28T01:{(60 - n):02}:00Z",
                ),
            )


def ids(response):
    return [row["job_id"] for row in response["items"]]


def test_migration_order_filtered_reorder_and_conflict(client, app, config):
    store = app.state.store
    seed_jobs(store, 41)
    # Recreate the last version before the library; retain all original job data.
    with store.engine.begin() as db:
        for trigger in ("library_on_insert", "library_on_update"):
            db.exec_driver_sql(f"DROP TRIGGER {trigger}")
        for table in ("library_items", "library_folders", "library_state"):
            db.exec_driver_sql(f"DROP TABLE {table}")
        db.exec_driver_sql("PRAGMA user_version=9")
    store.initialize()
    page = client.get("/v1/library?page=2&q=meeting").json()
    order = ids(page)
    assert order[:3] == [job_id(i) for i in (21, 22, 26)]
    order[1:3] = reversed(order[1:3])
    payload = {"revision": page["revision"], "view": "all", "ids": order}
    assert client.put("/v1/library/order", json=payload).status_code == 204
    assert client.put("/v1/library/order", json=payload).status_code == 409
    full = client.get("/v1/library?page=2").json()
    assert ids(full)[:6] == [job_id(i) for i in (21, 26, 23, 24, 25, 22)]
    assert ids(client.get("/v1/library?folder=unfiled&page=2").json())[1] == job_id(22)
    assert client.get("/v1/library", params={"locate": job_id(41)}).json()["page"] == 3
    restarted = Store(config.data_dir)
    try:
        restarted.initialize()
        with restarted.engine.connect() as db:
            assert (
                db.exec_driver_sql("SELECT count(*) FROM library_items").scalar_one()
                == 41
            )
    finally:
        restarted.close()


def test_folder_move_delete_and_atomic_failure(client, app):
    seed_jobs(app.state.store, 4)

    def view(folder="all"):
        return client.get("/v1/library", params={"folder": folder}).json()

    def create(items):
        return client.post(
            "/v1/library/folders",
            json={"name": "팀 회의", "revision": view()["revision"], "ids": items},
        )

    assert create([job_id(2), job_id(99)]).status_code == 422
    assert view()["folders"] == [] and ids(view("unfiled")) == list(
        map(job_id, (4, 3, 2, 1))
    )
    folder = create(list(map(job_id, (3, 2)))).json()["id"]
    snapshot = view(folder)
    assert ids(snapshot) == list(map(job_id, (3, 2)))
    assert (
        client.post(
            "/v1/library/move",
            json={
                "target": folder,
                "ids": list(map(job_id, (2, 1))),
                "revision": snapshot["revision"],
            },
        ).status_code
        == 204
    )
    assert ids(view(folder)) == list(map(job_id, (3, 2, 1)))
    assert (
        client.delete(
            "/v1/library/folders/" + folder, params={"revision": view()["revision"]}
        ).status_code
        == 204
    )
    assert ids(view("unfiled")) == list(map(job_id, (4, 3, 2, 1)))
    assert view(folder)["folder_missing"]
