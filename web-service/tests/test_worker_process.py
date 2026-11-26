import logging
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from test_worker import LongInspector

from stt_service.adapters.engines.process import ProcessGroup
from stt_service.main import create_app
from stt_service.worker import Worker, configure_logging

ROOT = Path(__file__).resolve().parents[1]


def test_worker_help_is_utf8_even_with_legacy_windows_stdio():
    environment = os.environ.copy()
    environment.update(PYTHONUTF8="0", PYTHONIOENCODING="cp949")
    result = subprocess.run(
        [sys.executable, "-m", "stt_service.worker", "--help"],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        timeout=10,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    assert result.returncode == 0
    assert "대기 작업 최대 한 건" in result.stdout.decode("utf-8")


def wait_for(predicate, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError("Process condition was not observed within timeout")


def worker_command(data_dir, *arguments):
    environment = os.environ.copy()
    environment.update(STT_DATA_DIR=str(data_dir), PYTHONUTF8="1")
    return subprocess.run(
        [sys.executable, "-m", "stt_service.worker", *arguments],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        timeout=15,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )


@contextmanager
def blocking_worker(data_dir, marker, release):
    environment = os.environ.copy()
    environment.update(STT_DATA_DIR=str(data_dir), PYTHONUTF8="1")
    with (data_dir.parent / "worker-test.log").open("ab") as log:
        process = subprocess.Popen(
            [sys.executable, str(ROOT / "tests/worker_harness.py"), str(marker), str(release)],
            cwd=ROOT,
            env=environment,
            stdout=log,
            stderr=log,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            start_new_session=os.name != "nt",
        )
        # A Windows venv executable may launch another Python process. Own the
        # complete test tree, otherwise terminate() can leave its heartbeat alive.
        group = ProcessGroup(process)
        try:
            yield process
        finally:
            group.close()
            process.wait(timeout=10)


def test_real_worker_lock_heartbeat_termination_and_recovery(config, tmp_path):
    app = create_app(config, LongInspector())
    with TestClient(app, base_url="http://127.0.0.1") as client:

        def submit():
            response = client.post(
                "/v1/jobs",
                files={"file": ("fixture.wav", b"fixture")},
                data={"duplicate_policy": "create"},
            )
            assert response.status_code == 202
            return response.headers["location"]

        completed = submit()
        with Worker(config) as first:
            first.run_once()
        completed_before = client.get(completed).json()
        interrupted = submit()
        waiting = submit()
        marker, release = tmp_path / "entered", tmp_path / "release"
        with blocking_worker(config.data_dir, marker, release) as process:
            wait_for(
                lambda: (
                    marker.exists()
                    and marker.read_text(encoding="utf-8") == interrupted.rsplit("/", 1)[1]
                )
            )
            assert process.poll() is None
            assert client.get(interrupted).json()["status"] == "running"
            assert client.get(waiting).json()["status"] == "queued"
            health = client.get("/healthz").json()
            assert health["worker_available"]
            wait_for(
                lambda: (
                    client.get("/healthz").json()["worker_last_seen_at"]
                    != health["worker_last_seen_at"]
                )
            )
            second = worker_command(config.data_dir, "--once")
            assert second.returncode == 2, second.stderr.decode(errors="replace")
            assert client.get(interrupted).json()["status"] == "running"
            with TestClient(create_app(config), base_url="http://127.0.0.1") as restarted_api:
                assert restarted_api.get(interrupted).json()["status"] == "running"
                assert restarted_api.get("/healthz").json()["worker_available"]
        # Job Object termination is asynchronous for descendant processes.
        wait_for(lambda: client.get("/healthz").json()["worker_available"] is False)
        assert client.get(interrupted).json()["status"] == "running"
        recovered = worker_command(config.data_dir, "--once")
        assert recovered.returncode == 0, recovered.stderr.decode(errors="replace")
        failed = client.get(interrupted).json()
        assert failed["outcome"] == "failure" and failed["error"]["code"] == "WORKER_INTERRUPTED"
        assert client.get(waiting).json()["outcome"] == "success"
        assert client.get(waiting + "/transcript").status_code == 200
        assert client.get(completed).json() == completed_before
        assert worker_command(config.data_dir, "--once").returncode == 0
        assert client.get(interrupted).json() == failed


def test_http_client_info_logs_never_leak_secret_urls(config, caplog):
    secret_token = "SECRET_CLOVA_INVOKE_TOKEN_0123456789"
    url = f"https://clovaspeech-gw.ncloud.com/external/v1/99999/{secret_token}/recognizer/upload"
    previous = {name: logging.getLogger(name).level for name in ("httpx", "httpcore")}
    try:
        for name in ("httpx", "httpcore"):
            logging.getLogger(name).setLevel(logging.INFO)
        configure_logging()
        assert logging.getLogger("httpx").level >= logging.WARNING
        assert logging.getLogger("httpcore").level >= logging.WARNING

        for name in ("httpx", "httpcore"):
            logging.getLogger(name).setLevel(logging.INFO)
        with TestClient(create_app(config), base_url="http://127.0.0.1"):
            assert logging.getLogger("httpx").level >= logging.WARNING
            assert logging.getLogger("httpcore").level >= logging.WARNING
            with caplog.at_level(logging.INFO):
                with httpx.Client(
                    transport=httpx.MockTransport(lambda _req: httpx.Response(200, json={}))
                ) as http:
                    http.post(url)
            assert secret_token not in caplog.text
    finally:
        for name, level in previous.items():
            logging.getLogger(name).setLevel(level)
